import copy
import json
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from lnzard.audio import save_report
from lnzard.compatibility import effective_source, prepare_plan
from lnzard.edit_plan import validate_plan
from lnzard.ingest import digest
from lnzard.premiere_xml import build_xml, validate_xml
from lnzard.render import render_plan, inspect_output
from lnzard.reuse_history import identify_source, list_usage, record_completed_usage
from lnzard.video import probe_media


def run(*args):
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *map(str, args)], check=True)


@pytest.fixture(scope='module')
def media(tmp_path_factory):
    root = tmp_path_factory.mktemp('compatibility')
    result = {}
    for kind, rate in [('nonstandard', '2610000/89897'), ('ntsc', '30000/1001'), ('cfr', '30'), ('vfr', '60'), ('offset', '30')]:
        path = root / (kind + '.mp4')
        args = ['-f', 'lavfi', '-i', f'testsrc2=s=64x36:r={rate}:d=20']
        if kind == 'offset':
            args += ['-itsoffset', '0.2']
        args += ['-f', 'lavfi', '-i', 'aevalsrc=if(between(t\\,12\\,12.04)\\,0.8*sin(2*PI*1000*t)\\,0):s=48000:d=20']
        filters = "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,12,12.12)'"
        if kind == 'vfr':
            filters += ',' + 'select=if(lt(t\\,10)\\,not(mod(n\\,2))\\,not(mod(n\\,3)))'
            args += ['-fps_mode', 'vfr']
        args += ['-vf', filters]
        args += ['-map', '0:v:0', '-map', '1:a:0', '-c:v', 'libx264', '-threads', '2', '-pix_fmt', 'yuv420p', '-c:a', 'aac']
        if kind == 'nonstandard':
            args += ['-video_track_timescale', '2610000']
        run(*args, path)
        result[kind] = path
    return result


def plan_for(path, audio=True):
    info = probe_media(path)
    source = {'id': 'video-0', **info, 'sha256': digest(path)}
    plan = {'schema_version': 'lnzard.edit.v1', 'timebase': {'numerator': 1, 'denominator': 30},
            'output': {'width': 1080, 'height': 1920, 'fps': 30, 'codec': 'h264', 'crop': 'center_fill', 'duration_frames': 450},
            'sources': [source], 'audio': {**info, 'mode': 'continuous_music', 'timeline_in_frame': 0, 'source_in_frame': 0, 'duration_frames': 450, 'rights': {'license': 'generated'}} if audio else None,
            'segments': [{'source_id': 'video-0', 'source_in_frame': start, 'source_out_frame': start + 150, 'timeline_in_frame': i * 150, 'timeline_out_frame': (i + 1) * 150, 'speed': 1} for i, start in enumerate([150, 0, 300])], 'warnings': []}
    validate_plan(plan)
    return plan


def pcm(path):
    data = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:a:0', '-ac', '1', '-ar', '48000', '-f', 'f32le', '-'], capture_output=True, check=True).stdout
    return np.frombuffer(data, dtype='<f4')


@pytest.mark.parametrize('kind,converted', [('nonstandard', True), ('vfr', True), ('ntsc', False), ('cfr', False), ('offset', True)])
def test_rate_detection_shared_xml_clock_and_audio_sync(media, tmp_path, kind, converted):
    original = plan_for(media[kind])
    snapshot = copy.deepcopy(original)
    before = digest(media[kind])
    prepared = prepare_plan(original, tmp_path / 'media')
    assert original == snapshot
    assert digest(media[kind]) == before
    assert prepared['segments'] == original['segments']
    assert prepared['sources'][0]['sha256'] == before
    assert identify_source(prepared['sources'][0])['sha256'] == before
    actual = effective_source(prepared['sources'][0])
    assert ('compatibility_media' in prepared['sources'][0]) == converted
    if converted:
        assert actual['path'] != str(media[kind])
        assert actual['source_fps'] == '30/1'
        assert actual['frames'] == original['sources'][0]['frames']
        # A flash at source time 12s must remain there, not be sped up by
        # reinterpreting frame numbers at 30fps (29.03fps would shift it).
        brightness = subprocess.run(['ffmpeg', '-v', 'error', '-i', actual['path'], '-map', '0:v:0', '-vf', 'scale=1:1,format=gray', '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
        flash = np.argmax(np.frombuffer(brightness, dtype=np.uint8)) / 30
        assert 11.99 <= flash <= 12.14
        a = effective_source(prepared['audio'])
        samples = pcm(a['path'])
        peak = np.argmax(np.abs(samples)) / 48000
        expected = 12 + original['audio']['audio_offset_seconds']
        assert expected - .002 < peak < expected + .045
        assert abs(len(samples) / 48000 - actual['frames'] / 30) < 1 / 48000
    document = build_xml(prepared)
    root = validate_xml(document, prepared)
    assert root.findtext('sequence/duration') == '450'
    assert root.findtext('.//file/pathurl') == Path(actual['path']).as_uri()
    assert [c.findtext('in') for c in root.findall('sequence/media/video/track/clipitem')] == ['150', '0', '300']
    # A retry reuses the verified asset, not another generation.
    again = prepare_plan(original, tmp_path / 'media')
    assert again == prepared


def test_real_render_and_xml_use_same_media_and_original_history(media, tmp_path):
    plan = prepare_plan(plan_for(media['vfr']), tmp_path / 'media')
    before = digest(media['vfr'])
    output = tmp_path / 'final.mp4'
    render_plan(plan, output, record_history=False)
    metadata = inspect_output(output)
    video = next(s for s in metadata['streams'] if s['codec_type'] == 'video')
    assert video['avg_frame_rate'] == '30/1' and int(video['nb_read_frames']) == 450
    assert 11.998 < np.argmax(np.abs(pcm(output))) / 48000 < 12.045
    validate_xml(build_xml(plan), plan)
    db = tmp_path / 'history.sqlite3'
    record_completed_usage(plan, output, db)
    record_completed_usage(plan, output, db)
    rows = list_usage(db)
    assert len(rows) == 3
    assert {r['material_sha256'] for r in rows} == {before}
    assert digest(media['vfr']) == before


def test_corrupt_compatibility_refused_and_original_protected(media, tmp_path):
    plan = prepare_plan(plan_for(media['nonstandard'], audio=False), tmp_path / 'media')
    path = Path(effective_source(plan['sources'][0])['path'])
    path.write_bytes(b'broken')
    with pytest.raises(ValueError, match='変更|SHA256'):
        build_xml(plan)
    with pytest.raises(ValueError, match='変更|SHA256'):
        render_plan(plan, tmp_path / 'bad.mp4', record_history=False)
    assert digest(media['nonstandard']) == plan['sources'][0]['sha256']


def test_conversion_failure_space_and_atomic_retry(media, tmp_path, monkeypatch):
    original = plan_for(media['nonstandard'])
    def full(extra):
        raise OSError('disk full')
    with pytest.raises(OSError, match='disk full'):
        prepare_plan(original, tmp_path / 'media', ensure_space=full)
    from lnzard import render
    real_run = render._run
    def broken(args, **kwargs):
        Path(args[-1]).write_bytes(b'partial')
        raise ValueError('FFmpeg failed')
    monkeypatch.setattr(render, '_run', broken)
    with pytest.raises(ValueError, match='FFmpeg failed'):
        prepare_plan(original, tmp_path / 'media')
    assert not list((tmp_path / 'media').glob('*/media.json'))
    monkeypatch.setattr(render, '_run', real_run)
    prepared = prepare_plan(original, tmp_path / 'media')
    assert effective_source(prepared['sources'][0])['source_fps'] == '30/1'


def test_failed_legacy_job_safe_retry_keeps_cuts_old_files_and_history(media, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from lnzard import pipeline as module
    from lnzard.dashboard import create_app
    from lnzard.pipeline import Pipeline
    from lnzard.pipeline_config import PipelineConfig
    drive = tmp_path / 'Drive'
    for name in ['INBOX', 'MUSIC', 'OUTPUT', 'FAILED']:
        (drive / name).mkdir(parents=True)
    config = PipelineConfig(drive, tmp_path / 'local', min_free_gb=0, seconds=15)
    engine = Pipeline(config)
    engine.acquire()
    try:
        local = config.vault / 'original.mp4'
        shutil.copyfile(media['nonstandard'], local)
        sha = digest(local)
        job = engine.store.enqueue(sha, local, local)
        folder = engine.jobdir(job['id'])
        plan = plan_for(local)
        save_report(plan, folder / 'edit_plan.json')
        save_report({'status': 'ok', 'source': str(local)}, folder / 'audio-analysis.json')
        # Reproduce an old successful MP4 followed by rejected FCP7 export.
        render_plan(plan, folder / 'final.mp4', record_history=False)
        old_plan, old_mp4 = digest(folder / 'edit_plan.json'), digest(folder / 'final.mp4')
        save_report({'plan_sha256': old_plan, 'mp4_sha256': old_mp4}, folder / 'render-receipt.json')
        with pytest.raises(ValueError, match='FCP7'):
            build_xml(plan)
        engine.fail(job['id'], 'xml', 'FCP7で扱えない素材FPSです')
        assert list_usage(config.history_db) == []
        real_export = module.export_xml
        def failure(*args, **kwargs):
            raise ValueError('injected XML failure after compatible render')
        monkeypatch.setattr(module, 'export_xml', failure)
        engine.store.retry(job['id'])
        engine.process(engine.store.claim())
        assert engine.store.get(job['id'])['status'] == 'failed'
        assert list_usage(config.history_db) == []
        revised = folder / 'compatibility-v1'
        assert (revised / 'final.mp4').is_file()
        monkeypatch.setattr(module, 'export_xml', real_export)
        def forbidden(*args, **kwargs):
            pytest.fail('Retry must reuse compatible MP4')
        monkeypatch.setattr(module, 'render_plan', forbidden)
        engine.store.retry(job['id'])
        engine.process(engine.store.claim())
        done = engine.store.get(job['id'])
        assert done['status'] == 'completed', done['error']
        final_plan = json.loads((Path(done['output_path']) / 'edit_plan.json').read_text())
        assert final_plan['segments'] == plan['segments']
        assert digest(folder / 'edit_plan.json') == old_plan
        assert digest(folder / 'final.mp4') == old_mp4
        assert digest(local) == sha
        rows = list_usage(config.history_db)
        assert len(rows) == 3 and {r['material_sha256'] for r in rows} == {sha}
        with TestClient(create_app(config, start_worker=False), base_url='http://127.0.0.1') as client:
            response = client.get(f"/api/jobs/{job['id']}/preview", headers={'Range': 'bytes=0-127'})
            assert response.status_code == 206
    finally:
        engine.close()


def test_integer_average_does_not_hide_variable_frame_timestamps(tmp_path):
    import opentimelineio as otio
    path = tmp_path / 'integer-average-vfr.mp4'
    # Alternate 1/60 and 3/60 second frame durations, exactly 600 frames / 20s.
    # The average is exactly 30/1, so a metadata-only FPS check would miss VFR.
    run('-f', 'lavfi', '-i', 'testsrc2=s=64x36:r=30:d=20',
        '-vf', 'settb=1/60000,setpts=(floor(N/2)*4+mod(N\\,2))*1000',
        '-fps_mode', 'vfr', '-enc_time_base', '1:60000', '-c:v', 'libx264', '-bf', '0', '-threads', '2',
        '-video_track_timescale', '60000', '-bsf:v', 'setts=duration=if(mod(N\\,2)\\,3000\\,1000)', path)
    plan = plan_for(path, audio=False)
    assert plan['sources'][0]['source_fps'] == '30/1'
    with pytest.raises(ValueError, match='可変FPS'):
        build_xml(plan)
    prepared = prepare_plan(plan, tmp_path / 'media')
    assert 'compatibility_media' in prepared['sources'][0]
    document = build_xml(prepared)
    timeline = otio.adapters.read_from_string(document.decode(), adapter_name='fcp_xml')
    video = next(track for track in timeline.tracks if track.kind == otio.schema.TrackKind.Video)
    assert timeline.duration().rescaled_to(30).value == 450
    for clip, cut in zip(video, plan['segments']):
        assert video.range_of_child(clip).start_time.rescaled_to(30).value == cut['timeline_in_frame']
        assert clip.source_range.start_time.rescaled_to(30).value == cut['source_in_frame']
