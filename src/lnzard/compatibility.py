"""Timestamp-preserving, read-only-original media preparation for FCP7.

The original source records/IDs stay in the plan for SMART REUSE. Both renderers
resolve the same verified compatibility_media record. Cuts remain on a 30fps
seconds-based grid; this never reinterprets the original frame count as 30fps.
"""
import copy
from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess
import shutil
import uuid

from .ingest import digest
from .video import probe_media


def _verify(item):
    path = Path(item['path'])
    stat = path.stat()
    if path.is_symlink() or (stat.st_size, stat.st_mtime_ns) != (item['size_bytes'], item['mtime_ns']):
        raise ValueError(f"素材が変更されています: {path}")
    sha = digest(path)
    if item.get('sha256') and sha != item['sha256']:
        raise ValueError(f"素材のSHA256が一致しません: {path}")
    after = path.stat()
    if (stat.st_size, stat.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError(f"ハッシュ確認中に素材が変更されました: {path}")
    return sha


def effective_source(source):
    media = source.get('compatibility_media')
    if media is None:
        return source
    original_sha = _verify(source)
    if media.get('original_sha256') != original_sha or media.get('time_mapping') != 'container_origin_seconds_30fps_v1':
        raise ValueError('互換メディアと原本の対応情報が不正です')
    _verify(media)
    return {**source, **media}


def _needs_conversion(source):
    from .premiere_xml import _inspect
    try:
        info = _inspect(source)
    except ValueError as exc:
        if 'FPS' in str(exc):
            return True
        raise
    video_start = Fraction(str((info['video'] or {}).get('start_time', 0)))
    metadata = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=start_time', '-of', 'json', source['path']], capture_output=True, text=True, check=True, timeout=60).stdout)
    origin = Fraction(str(metadata.get('format', {}).get('start_time', '0')))
    return abs(info['audio_offset']) > Fraction(1, 1000) or bool(info['video'] and abs(video_start - origin) > Fraction(1, 1000))


def _convert(source, directory, ensure_space):
    from .audio import save_report
    from .premiere_xml import _inspect
    from .render import _run, inspect_output
    sha = _verify(source)
    name = sha + ('.mov' if source['video'] else '.wav')
    bundle = directory / sha
    target, receipt = bundle / name, bundle / 'media.json'
    if bundle.is_symlink() or receipt.is_symlink():
        raise ValueError('互換メディア領域にリンクは使用できません')
    if receipt.exists():
        data = json.loads(receipt.read_text(encoding='utf-8'))
        if Path(data['path']) != target:
            raise ValueError('互換メディアの保存先が一致しません')
        effective_source({**source, 'compatibility_media': data})
        _inspect(data)
        return data
    if target.exists() or target.is_symlink():
        raise ValueError(f'未確認の互換メディアは上書きしません: {target}')
    metadata = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', source['path']], capture_output=True, text=True, check=True, timeout=60).stdout)
    audio = next((s for s in metadata['streams'] if s['codec_type'] == 'audio'), None)
    channels = int(audio['channels']) if audio else 0
    if channels > 2:
        raise ValueError('互換変換はモノラル・ステレオ音声のみ対応しています')
    origin = Fraction(str(metadata.get('format', {}).get('start_time', '0')))
    frames = source['frames']
    # Full source conversion is bounded on disk, not loaded into memory. VBV is
    # capped; reserve extra working space before beginning any FFmpeg operation.
    ensure_space(int(source['duration_seconds'] * (8_000_000 + channels * 96000)) + source['size_bytes'])
    stage = directory / ('attempt-' + uuid.uuid4().hex)
    stage.mkdir()
    output = stage / name
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-copyts', '-i', source['path']]
    if source['video']:
        args += ['-map', '0:v:0', '-vf', f'setpts=PTS-({float(origin):.12f})/TB,fps=fps=30:start_time=0:round=near,setsar=1',
                 '-fps_mode', 'cfr', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-maxrate', '30M', '-bufsize', '60M', '-pix_fmt', 'yuv420p', '-threads', '2', '-filter_threads', '1', '-video_track_timescale', '30000']
    if audio:
        args += ['-map', '0:a:0', '-af', f'asetpts=PTS-({float(origin):.12f})/TB,aresample=48000:async=1:first_pts=0,apad,atrim=end_sample={frames * 1600}', '-c:a', 'pcm_s16le', '-ar', '48000']
    else:
        args += ['-an']
    # A duration bound is used with finite filters; validate the actual frame and
    # sample counts before publishing. No -r input reinterpretation is used.
    args += ['-t', f'{frames / 30:.12f}', str(output)]
    _run(args, timeout=24 * 3600)
    details = inspect_output(output)
    video = next((s for s in details['streams'] if s['codec_type'] == 'video'), None)
    sound = next((s for s in details['streams'] if s['codec_type'] == 'audio'), None)
    if source['video'] and (video is None or video['avg_frame_rate'] != '30/1' or int(video['nb_read_frames']) != frames):
        raise ValueError('互換メディアの30fps・フレーム数が元の時間軸と一致しません')
    if bool(sound) != bool(audio) or (sound and (abs(float(sound.get('start_time', 0))) > .001 or abs(float(sound['duration']) - frames / 30) > 1 / 48000 + 1e-6)):
        raise ValueError('互換メディアの音声時刻・長さが一致しません')
    _verify(source)
    if digest(Path(source['path'])) != sha:
        raise ValueError('変換中に原本が変更されました')
    with output.open('rb') as handle:
        os.fsync(handle.fileno())
    data = {**probe_media(output), 'sha256': digest(output), 'original_sha256': sha,
            'time_mapping': 'container_origin_seconds_30fps_v1', 'original_start_time': str(origin)}
    _inspect(data)
    # Atomic no-clobber publication; a receipt describes only verified media.
    data['path'] = str(target)
    save_report(data, stage / 'media.json')
    if bundle.exists() or bundle.is_symlink():
        raise FileExistsError('既存の互換メディアは上書きしません')
    os.rename(stage, bundle)
    return data


def prepare_plan(plan, directory, *, ensure_space=None):
    """Return a new shared plan; do not rewrite the caller's plan or originals."""
    from .edit_plan import validate_plan
    validate_plan(plan)
    result = copy.deepcopy(plan)
    directory = Path(directory).expanduser().absolute()
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError('互換メディア保存先にリンクは使用できません')
    if ensure_space is None:
        def ensure_space(extra):
            if shutil.disk_usage(directory).free < extra + 5 * 1024 ** 3:
                raise OSError('互換変換のディスク容量不足（5GiBの予約容量を含む）')
    cache, decisions = {}, {}
    for source in result['sources'] + ([result['audio']] if result.get('audio') else []):
        if source.get('compatibility_media'):
            effective_source(source)
            continue
        key = source['path']
        if key not in decisions:
            decisions[key] = _needs_conversion(source)
        if not decisions[key]:
            continue
        if key not in cache:
            cache[key] = _convert(source, directory, ensure_space)
        source['compatibility_media'] = cache[key]
    if result != plan:
        result.setdefault('warnings', []).append('非標準FPS/VFR/音声開始差を30fps互換メディアへ正規化。原本と30fps秒基準のカット位置は保持。MP4/XMLは同じ互換素材を参照します。')
    validate_plan(result)
    return result
