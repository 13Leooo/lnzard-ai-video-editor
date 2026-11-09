import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from lnzard.audio import save_report
from lnzard.compatibility import prepare_plan
from lnzard.dashboard import create_app
from lnzard.ingest import digest
from lnzard.multicam import synchronize, build_multicam_plan, _estimate, SR
from lnzard.pipeline import Pipeline
from lnzard.pipeline_config import PipelineConfig
from lnzard.premiere_xml import build_xml, validate_xml
from lnzard.render import render_plan, inspect_output
from lnzard.reuse_history import list_usage


def ff(*args):
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *map(str, args)], check=True)


@pytest.fixture(scope='module')
def clips(tmp_path_factory):
    root = tmp_path_factory.mktemp('multicam')
    sr = 8000
    rng = np.random.default_rng(2026)
    # Nonperiodic synthetic performance, no downloaded copyrighted audio.
    noise = rng.normal(0, .12, 32 * sr)
    noise[12 * sr:12 * sr + 800] += .4 * np.sin(np.arange(800) * 2 * np.pi * 700 / sr)
    sf.write(root / 'master.wav', noise, sr)
    result = []
    for i, (offset, duration) in enumerate([(0, 28), (2, 25), (4, 9)]):
        audio = root / f'camera{i}.wav'
        sf.write(audio, noise[offset * sr:(offset + duration) * sr] * (1 - i * .15), sr)
        path = root / f'camera{i}.mp4'
        ff('-f', 'lavfi', '-i', f'color=c={"red" if i == 0 else "blue" if i == 1 else "green"}:s=64x36:r=30:d={duration}',
           '-i', audio, '-vf', f"drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='between(t,{12 - offset},{12.1 - offset})'", '-c:v', 'mpeg4', '-c:a', 'aac', '-threads', '2', path)
        result.append(path)
    silent = root / 'silent.mp4'
    ff('-i', result[2], '-c:v', 'copy', '-an', silent)
    mismatch = root / 'mismatch.mp4'
    sf.write(root / 'unrelated.wav', rng.normal(0, .1, 20 * sr), sr)
    ff('-f', 'lavfi', '-i', 'color=yellow:s=64x36:r=30:d=20', '-i', root / 'unrelated.wav', '-c:v', 'mpeg4', '-c:a', 'aac', mismatch)
    return result, silent, mismatch, root / 'master.wav'


def test_three_camera_offsets_confidence_common_region_and_lengths(clips):
    sync = synchronize(clips[0])
    assert [c['offset_frames'] for c in sync['cameras']] == [0, 60, 120]
    assert sync['common_in_frame'] == 120
    assert sync['common_out_frame'] == 390
    assert all(c['confidence'] > .8 for c in sync['cameras'][1:])
    assert sync['cameras'][2]['duration_seconds'] == 9


def test_missing_audio_manual_offsets_and_mismatch(clips):
    paths = [*clips[0][:2], clips[1]]
    with pytest.raises(ValueError, match='音声'):
        synchronize(paths)
    report = synchronize(paths, [0, None, 4])
    assert report['cameras'][2]['offset_frames'] == 120
    assert report['cameras'][2]['method'] == 'manual'
    with pytest.raises(ValueError, match='信頼度|曖昧'):
        synchronize([*clips[0][:2], clips[2]])
    with pytest.raises(ValueError, match='同じ動画'):
        synchronize([clips[0][0]] * 3)


def test_periodic_silence_and_drift_rejected():
    sine = np.sin(np.arange(20 * SR) * 2 * np.pi * 40 / SR).astype('float32')
    with pytest.raises(ValueError, match='曖昧'):
        _estimate(sine, sine)
    with pytest.raises(ValueError, match='信頼度'):
        _estimate(np.zeros(20 * SR), np.zeros(20 * SR))
    rng = np.random.default_rng(40)
    wave = rng.normal(size=30 * SR).astype('float32')
    drifting = wave.copy()
    drifting[15 * SR:] = np.roll(drifting[15 * SR:], 100)
    with pytest.raises(ValueError, match='ドリフト'):
        _estimate(wave, drifting)


def test_plan_switches_available_angles_beats_and_external_master(clips, tmp_path):
    sync = synchronize(clips[0], [0, 2, 4])
    plan = build_multicam_plan(sync, seconds=15, master=0)
    assert plan['audio']['source_in_frame'] == 120
    assert len({s['source_id'] for s in plan['segments']}) == 3
    for cut in plan['segments']:
        camera = next(c for c in sync['cameras'] if c['id'] == cut['source_id'])
        assert cut['source_in_frame'] + camera['offset_frames'] == 120 + cut['timeline_in_frame']
        assert cut['source_out_frame'] <= camera['frames']
        assert cut['timeline_out_frame'] - cut['timeline_in_frame'] >= 30
    assert not any(c['source_id'] == 'camera-3' and c['timeline_out_frame'] > 270 for c in plan['segments'])
    with pytest.raises(ValueError, match='開始秒'):
        build_multicam_plan(sync, seconds=15, external=clips[3])
    external = build_multicam_plan(sync, seconds=15, external=clips[3], external_start_seconds=4)
    assert external['audio']['path'] == str(clips[3])
    assert external['audio']['source_in_frame'] == 120
    with pytest.raises(ValueError, match='マスター音声'):
        build_multicam_plan(sync, seconds=30)
    analysis = {'schema_version': 'lnzard.audio.v1', 'status': 'ok', 'source': str(clips[0][0]),
                'beats_seconds': [t / 2 for t in range(50)], 'buildups': [], 'drops': [], 'bpm': 120}
    save_report(analysis, tmp_path / 'analysis.json')
    beat_plan = build_multicam_plan(sync, seconds=15, analysis_file=tmp_path / 'analysis.json')
    assert all(c['timeline_out_frame'] % 15 == 0 for c in beat_plan['segments'])


def test_real_multicam_mp4_xml_audio_and_vfr(clips, tmp_path):
    import opentimelineio as otio
    vfr = tmp_path / 'vfr.mp4'
    ff('-i', clips[0][1], '-vf', 'select=if(lt(t\\,10)\\,1\\,not(mod(n\\,2)))', '-fps_mode', 'vfr', '-c:v', 'mpeg4', '-c:a', 'copy', vfr)
    before = [digest(p) for p in clips[0]]
    report = synchronize([clips[0][0], vfr, clips[0][2]], [0, 2, 4])
    plan = build_multicam_plan(report, seconds=15)
    prepared = prepare_plan(plan, tmp_path / 'media')
    assert 'compatibility_media' in prepared['sources'][1]
    output = tmp_path / 'final.mp4'
    render_plan(prepared, output, record_history=False)
    info = inspect_output(output)
    video = next(s for s in info['streams'] if s['codec_type'] == 'video')
    assert int(video['nb_read_frames']) == 450
    document = build_xml(prepared)
    root = validate_xml(document, prepared)
    assert root.findtext('sequence/media/audio/track/clipitem/in') == '120'
    assert root.findtext('sequence/media/audio/track/clipitem/out') == '570'
    timeline = otio.adapters.read_from_string(document.decode(), adapter_name='fcp_xml')
    assert timeline.duration().rescaled_to(30).value == 450
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-map', '0:a:0', '-ac', '1', '-ar', '8000', '-f', 'f32le', '-'], capture_output=True, check=True).stdout
    actual = np.frombuffer(raw, dtype='<f4')[:15 * 8000]
    # Compare to exactly the master recording interval 4..19 seconds. A camera
    # switch must not reset, concatenate or substitute another camera's audio.
    # Decode from the beginning and slice samples: input-side AAC seeking has
    # decoder preroll/edit-list behavior and must not define our reference clock.
    master = decode_pcm(clips[0][0], 8000)
    expected = master[4 * 8000:19 * 8000]
    original, sample_rate = sf.read(clips[3], dtype='float32')
    assert sample_rate == 8000
    original = original[4 * sample_rate:19 * sample_rate]
    for start in [0, 3, 6, 9, 12]:
        a, b = actual[start * 8000:(start + 2) * 8000], expected[start * 8000:(start + 2) * 8000]
        correlation = np.corrcoef(a, b)[0, 1]
        assert correlation > .9, f'window={start}s master_in=120 frames correlation={correlation}'
        # Independent pre-encoding PCM also rules out two equally shifted AAC decodes.
        assert np.corrcoef(a, original[start * 8000:(start + 2) * 8000])[0, 1] > .9
    brightness = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-map', '0:v:0', '-vf', 'scale=1:1,format=gray', '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
    # The same global event at 12s appears at output 8s regardless of the
    # camera active at the cut; its master pulse must remain there as well.
    assert abs(np.argmax(np.frombuffer(brightness, dtype=np.uint8)) / 30 - 8) <= 1 / 30
    pulse_rms = np.sqrt(np.mean(actual[8 * 8000:8 * 8000 + 800] ** 2))
    background_rms = np.sqrt(np.mean(actual[:8000] ** 2))
    assert pulse_rms > 1.8 * background_rms
    assert [digest(p) for p in clips[0]] == before


def test_ui_job_sync_review_approval_and_recovery(clips, tmp_path, monkeypatch):
    drive = tmp_path / 'Drive'
    for name in ['INBOX', 'MUSIC', 'OUTPUT', 'FAILED']:
        (drive / name).mkdir(parents=True)
    config = PipelineConfig(drive, tmp_path / 'local', seconds=15, min_free_gb=0)
    app = create_app(config, start_worker=False)
    engine = app.state.pipeline
    engine.acquire()
    try:
        sources = []
        for path in clips[0]:
            local = config.vault / path.name
            shutil.copyfile(path, local)
            sources.append(engine.store.enqueue(digest(local), path, local)['id'])
        with TestClient(app, base_url='http://127.0.0.1') as client:
            headers = {'X-LNzard-Token': client.get('/api/session').json()['csrf_token']}
            assert len(client.get('/api/materials').json()) == 3
            assert client.post('/api/jobs/multicam', json={'source_ids': sources}).status_code == 403
            response = client.post('/api/jobs/multicam', headers=headers, json={'source_ids': sources, 'offsets': [0, 2, 4]})
            assert response.status_code == 200, response.text
            key = response.json()['id']
            # Source jobs remain untouched; only claim the selected group here.
            group = engine.store.get(key)
            engine.process(group)
            assert engine.store.get(key)['status'] == 'awaiting_sync'
            assert client.get('/api/jobs/' + key).json()['sync']['common_in_frame'] == 120
            assert list_usage(config.history_db) == []
            engine.store.recover()
            assert engine.store.get(key)['status'] == 'awaiting_sync'
            assert client.post('/api/jobs/' + key + '/start-multicam', headers=headers).status_code == 200
            group = engine.store.get(key)
            engine.process(group)
            done = engine.store.get(key)
            assert done['status'] == 'completed', done['error']
            folder = Path(done['output_path'])
            assert (folder / 'sync.json').is_file()
            assert (folder / 'timeline.xml').is_file()
            assert client.get('/api/jobs/' + key + '/preview', headers={'Range': 'bytes=0-127'}).status_code == 206
            assert client.post('/api/jobs/' + key + '/reedit', headers=headers).status_code == 409
            assert len(list_usage(config.history_db)) > 0
            assert all(engine.store.get(i)['status'] == 'waiting' for i in sources)
    finally:
        engine.close()


def test_negative_offsets_and_nonreference_master(clips):
    sync = synchronize([clips[0][1], clips[0][0], clips[0][2]])
    assert [c['offset_frames'] for c in sync['cameras']] == [0, -60, 60]
    plan = build_multicam_plan(sync, seconds=15, master=1)
    assert plan['audio']['source_in_frame'] == 120
    root = validate_xml(build_xml(plan), plan)
    assert root.findtext('sequence/media/audio/track/clipitem/in') == '120'


def test_group_registration_is_atomic_and_invalid_manual_is_not_queued(clips, tmp_path):
    drive = tmp_path / 'Drive'
    for name in ['INBOX', 'MUSIC', 'OUTPUT', 'FAILED']:
        (drive / name).mkdir(parents=True)
    config = PipelineConfig(drive, tmp_path / 'local', seconds=15, min_free_gb=0)
    engine = Pipeline(config)
    keys = []
    for path in clips[0]:
        local = config.vault / path.name
        shutil.copyfile(path, local)
        keys.append(engine.store.enqueue(digest(local), path, local)['id'])
    count = len(engine.store.list())
    for values in [[1, 2, 4], [0, float('nan'), 4], [0, 2]]:
        with pytest.raises(ValueError):
            engine.store.multicam(keys, offsets=values)
        assert len(engine.store.list()) == count
    with pytest.raises(ValueError, match='開始秒'):
        engine.store.multicam(keys, bgm='master.wav')
    job = engine.store.multicam(keys, offsets=[0, 2, 4])
    # Group settings and waiting status are published in the same INSERT.
    assert engine.store.get(job['id'])['settings']['multicam']['source_ids'] == keys
    with pytest.raises(ValueError, match='確認待ち'):
        engine.store.approve_multicam(job['id'])


def test_dark_angle_is_not_forced_by_fairness(clips):
    sync = synchronize(clips[0], [0, 2, 4])
    def features(camera):
        dark = camera['id'] == 'camera-1'
        return {'scene_starts': [0], 'warnings': [], 'samples': [
            {'frame': i, 'score': 0 if dark else .6, 'brightness': .01 if dark else .5} for i in range(0, camera['frames'], 15)]}
    plan = build_multicam_plan(sync, seconds=15, visual_analyzer=features)
    assert all(c['source_id'] != 'camera-1' for c in plan['segments'])
    assert plan['audio']['path'] == str(clips[0][0])


@pytest.mark.parametrize('bad', ['silent', 'mismatch'])
def test_sync_failure_is_saved_without_outputs_or_history(clips, tmp_path, bad):
    drive = tmp_path / 'Drive'
    for name in ['INBOX', 'MUSIC', 'OUTPUT', 'FAILED']:
        (drive / name).mkdir(parents=True)
    engine = Pipeline(PipelineConfig(drive, tmp_path / 'local', seconds=15, min_free_gb=0))
    engine.acquire()
    try:
        paths = [*clips[0][:2], clips[1] if bad == 'silent' else clips[2]]
        keys = []
        for path in paths:
            local = engine.config.vault / path.name
            shutil.copyfile(path, local)
            keys.append(engine.store.enqueue(digest(local), path, local)['id'])
        job = engine.store.multicam(keys)
        engine.process(job)
        result = engine.store.get(job['id'])
        assert result['status'] == 'failed'
        assert '音声' in result['error'] if bad == 'silent' else '信頼度' in result['error']
        assert not list(engine.jobdir(job['id']).glob('*.mp4'))
        assert list_usage(engine.config.history_db) == []
        assert list(engine.config.failed.glob('*.json'))
        assert all(p.is_file() for p in paths)
    finally:
        engine.close()


def test_partial_midsection_match_does_not_confirm_whole_recording():
    rng = np.random.default_rng(123)
    reference = rng.normal(size=30 * SR).astype('float32')
    other = reference.copy()
    other[:9 * SR] = rng.normal(size=9 * SR)
    other[-9 * SR:] = rng.normal(size=9 * SR)
    with pytest.raises(ValueError, match='前後'):
        _estimate(reference, other)


def decode_pcm(path, sample_rate=48000):
    result = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-map', '0:a:0', '-ac', '1',
                             '-ar', str(sample_rate), '-f', 'f32le', '-'], capture_output=True, check=True)
    return np.frombuffer(result.stdout, dtype='<f4')


@pytest.mark.parametrize('master,external_start', [(1, None), (0, 131 / 30)])
def test_render_nonreference_and_external_master_exact_start(clips, tmp_path, master, external_start):
    # CAM2 begins at global 2s: its master interval must start at local 2s.
    # The external case starts between AAC packet boundaries and at a noninteger
    # 8kHz sample: the comparison clock is the renderer's exact 48kHz grid.
    sync = synchronize(clips[0], [0, 2, 4])
    external = clips[3] if external_start is not None else None
    plan = build_multicam_plan(sync, seconds=15, master=master, external=external,
                               external_start_seconds=external_start)
    before = {p: digest(p) for p in [*clips[0], clips[3]]}
    output = tmp_path / 'master.mp4'
    render_plan(plan, output, record_history=False)
    actual = decode_pcm(output)
    audio = plan['audio']
    expected = decode_pcm(audio['path'])
    start = audio['source_in_frame'] * 1600
    expected = expected[start:start + 15 * 48000]
    assert audio['source_in_frame'] == (60 if external is None else 131)
    assert len(expected) == 15 * 48000
    assert len(actual) >= len(expected)
    for second in [0, 3, 6, 9, 12]:
        window = slice(second * 48000, (second + 2) * 48000)
        correlation = np.corrcoef(actual[window], expected[window])[0, 1]
        assert correlation > .9, f'master={master} frame={audio["source_in_frame"]} window={second}s correlation={correlation}'
    assert {p: digest(p) for p in before} == before
