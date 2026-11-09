"""Conservative audio synchronization and frame-based multicamera planning."""
import json
import math
from pathlib import Path
import subprocess
import tempfile

import numpy as np
from scipy.signal import correlate, correlation_lags

from .edit_plan import MODES, load_music_analysis, validate_plan
from .reuse_history import identify_source, history_snapshot, overlap_ratio, MODES as REUSE_MODES
from .video import probe_media, analyze_video

SR = 2000
MAX_SECONDS = 600


def _audio(media, directory):
    if not media['audio']:
        raise ValueError(f"同期用音声がありません。手動オフセットを指定してください: {media['path']}")
    path = Path(directory) / 'sync.f32'
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-i', media['path'], '-map', '0:a:0', '-vn',
                    '-t', str(MAX_SECONDS), '-ac', '1', '-ar', str(SR), '-f', 'f32le', str(path)], check=True, timeout=1800)
    data = np.fromfile(path, dtype='<f4')
    path.unlink()  # Only this successfully extracted, job-owned synchronization scratch.
    scale = float(np.std(data, dtype=np.float64))
    if len(data) < 5 * SR or not np.isfinite(data).all() or not math.isfinite(scale) or scale < 1e-5:
        raise ValueError('同期用音声が短すぎるか無音です。手動オフセットを指定してください')
    return ((data.astype(np.float64) - np.mean(data, dtype=np.float64)) / scale).astype(np.float32)


def _estimate(reference, other):
    """Normalized overlap correlation; periodic/weak/short matches are refused."""
    n, m = len(reference), len(other)
    lags = correlation_lags(n, m)
    starts_a, starts_b = np.maximum(lags, 0), np.maximum(-lags, 0)
    length = np.minimum(n - starts_a, m - starts_b)
    sums_a = np.r_[0., np.cumsum(reference, dtype=np.float64)]
    sums_b = np.r_[0., np.cumsum(other, dtype=np.float64)]
    energy_a = np.r_[0., np.cumsum(reference.astype(np.float64) ** 2)]
    energy_b = np.r_[0., np.cumsum(other.astype(np.float64) ** 2)]
    sa = sums_a[starts_a + length] - sums_a[starts_a]
    sb = sums_b[starts_b + length] - sums_b[starts_b]
    va = energy_a[starts_a + length] - energy_a[starts_a] - sa * sa / length
    vb = energy_b[starts_b + length] - energy_b[starts_b] - sb * sb / length
    scores = (correlate(reference, other, method='fft') - sa * sb / length) / np.sqrt(np.maximum(va * vb, 1e-20))
    scores = np.clip(scores, -1, 1)
    scores[length < max(5 * SR, min(n, m) // 4)] = -1
    best = int(np.argmax(scores))
    score, lag = float(scores[best]), int(lags[best])
    competitors = scores[np.abs(lags - lag) > SR // 4]
    second = float(np.max(competitors)) if len(competitors) else -1
    if not math.isfinite(score) or score < .35 or score - second < .08:
        raise ValueError(f'同期の信頼度不足/周期的で曖昧です（相関={score:.3f}, 他候補={second:.3f}）。手動オフセットを指定してください')
    a, b, count = int(starts_a[best]), int(starts_b[best]), int(length[best])
    window = min(10 * SR, count // 3)
    residuals = []
    for pos in [0, count - window]:
        aa, bb = reference[a + pos:a + pos + window], other[b + pos:b + pos + window]
        local_lags = correlation_lags(len(aa), len(bb))
        values = correlate(aa, bb, method='fft')
        values[np.abs(local_lags) > SR // 10] = -np.inf
        peak = int(np.argmax(values))
        norm = float(np.linalg.norm(aa.astype(np.float64)) * np.linalg.norm(bb.astype(np.float64)))
        if norm < 1e-12 or not math.isfinite(float(values[peak])) or float(values[peak]) / norm < .3:
            raise ValueError('前後の音声区間で同期を確認できません。手動オフセットを指定してください')
        residuals.append(int(local_lags[peak]) / SR)
    if abs(residuals[1] - residuals[0]) > 1 / 30:
        raise ValueError('録音時計のドリフトを検出しました。一定オフセットでは安全に同期できません')
    return lag / SR, score, second, residuals


def synchronize(paths, manual_offsets=None, *, work_dir=None):
    if not 3 <= len(paths) <= 16:
        raise ValueError('カメラは3〜16台指定してください')
    media = [probe_media(p) for p in paths]
    for item in media:
        if not item['video']:
            raise ValueError('すべてのカメラに映像が必要です')
        item['sha256'] = identify_source(item)['sha256']
    if len({s['sha256'] for s in media}) != len(media):
        raise ValueError('同じ動画を複数カメラとして登録できません')
    manual = manual_offsets or [None] * len(paths)
    if len(manual) != len(paths) or manual[0] not in (None, 0):
        raise ValueError('手動オフセットはカメラ数と一致させ、CAM1は0秒にしてください')
    if any(x is not None and (isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or abs(x) > 86400) for x in manual):
        raise ValueError('手動オフセットは有限の秒数で指定してください')
    cameras = []
    with tempfile.TemporaryDirectory(prefix='lnzard-sync-', dir=work_dir) as directory:
        reference = _audio(media[0], directory) if any(x is None for x in manual[1:]) else None
        for index, item in enumerate(media):
            confidence, competitor, residuals = None, None, []
            method = 'reference' if index == 0 else 'manual'
            offset = 0. if index == 0 else manual[index]
            if offset is None:
                try:
                    wave = _audio(item, directory)
                    lag, confidence, competitor, residuals = _estimate(reference, wave)
                except ValueError as exc:
                    raise ValueError(f"CAM{index + 1} ({Path(item['path']).name}) の同期失敗: {exc}") from exc
                offset = lag + media[0]['audio_offset_seconds'] - item['audio_offset_seconds']
                method = 'audio_correlation'
            frame = round(offset * 30)
            cameras.append({'id': f'camera-{index + 1}', **item, 'offset_seconds': offset, 'offset_frames': frame,
                            'quantization_error_ms': (frame / 30 - offset) * 1000, 'method': method,
                            'confidence': confidence, 'competing_score': competitor, 'drift_residual_seconds': residuals})
    common_in = max(c['offset_frames'] for c in cameras)
    common_out = min(c['offset_frames'] + c['frames'] for c in cameras)
    if common_out <= common_in:
        raise ValueError('全カメラに共通する録画区間がありません')
    return {'schema_version': 'lnzard.multicam.sync.v1', 'reference_camera': 'camera-1', 'timebase_fps': 30,
            'cameras': cameras, 'common_in_frame': common_in, 'common_out_frame': common_out,
            'analysis_limit_seconds': MAX_SECONDS,
            'warnings': ['同期は推定値です。先頭600秒の音声を使用し、一定オフセットのみ対応します。時計ドリフト・反復音楽・反響で失敗する場合は実機で確認してください。']}


def build_multicam_plan(sync, *, seconds=30, master=0, external=None, external_start_seconds=None,
                        analysis_file=None, history_db=None, reuse_mode='prefer_unused', rights=None, visual_analyzer=None, fixed_template=None, usage_snapshot=None, output_seconds=None):
    if fixed_template is not None:
        from .templates import validate_template
        seconds = validate_template(fixed_template)['seconds']
    if output_seconds is not None:
        seconds = output_seconds
    if seconds not in MODES or reuse_mode not in REUSE_MODES:
        raise ValueError('編集尺またはSMART REUSEモードが不正です')
    cameras = sync['cameras']
    if not 0 <= master < len(cameras):
        raise ValueError('マスターカメラが不正です')
    for c in cameras:
        identify_source(c)
    start = max(0, sync['common_in_frame'])
    initial_start = start
    past = history_snapshot(history_db) if history_db and reuse_mode != 'ignore_history' else {}
    if usage_snapshot is not None:
        past = usage_snapshot
    total = seconds * 30
    music = probe_media(external or cameras[master]['path'])
    if not music['audio']:
        raise ValueError('マスター音源に音声がありません')
    if reuse_mode == 'unused_only':
        from .reuse_history import project_history, unused_ranges
        past = project_history(past, [sync])
        occupied = [(max(0,lo+c['offset_frames']), hi+c['offset_frames']) for c in cameras
                    for lo,hi in past.get(c['sha256'], []) if hi+c['offset_frames']>0]
        audio_end = math.floor((music['audio_offset_seconds'] + music['audio_duration_seconds']) * 30)
        if external:
            if external_start_seconds is None or not math.isfinite(external_start_seconds) or external_start_seconds < 0:
                raise ValueError('外部マスター音源の開始秒が必要です')
            audio_end += initial_start - round(external_start_seconds*30)
        else:
            audio_end += cameras[master]['offset_frames']
        end_limit = min(max(c['offset_frames']+c['frames'] for c in cameras), audio_end)
        choices = [(lo,hi) for lo,hi in unused_ranges(start,end_limit,occupied) if hi-lo >= total]
        if not choices:
            raise ValueError('同期した3カメラに未使用の連続時間帯が不足しています。別アングルでも同じ時間帯は再利用できません')
        start = choices[0][0]
    if external:
        if external_start_seconds is None or not math.isfinite(external_start_seconds) or external_start_seconds < 0:
            raise ValueError('外部マスター音源は、編集先頭に対応する音源の開始秒を明示してください')
        audio_in = round(external_start_seconds * 30) + start - initial_start
    else:
        audio_in = start - cameras[master]['offset_frames']
    if audio_in < 0 or (audio_in + total) / 30 > music['audio_offset_seconds'] + music['audio_duration_seconds'] + .001:
        raise ValueError('マスター音声が指定尺の最後まで存在しません')
    audio = {**music, 'mode': 'continuous_music', 'timeline_in_frame': 0, 'source_in_frame': audio_in,
             'duration_frames': total, 'rights': rights or {}}
    analysis, warnings = load_music_analysis(analysis_file, music)
    beats = sorted({round(t * 30) - audio_in for t in analysis['beats_seconds'] if 0 < round(t * 30) - audio_in < total})
    # Future highlight detectors can supply the same frame/sample interface.
    provider = visual_analyzer or analyze_video
    visuals = [provider(c) for c in cameras]
    template_layout = None
    if fixed_template is not None:
        from .templates import layout
        template_layout, notes = layout(fixed_template, analysis, total, audio_in)
        warnings.extend(notes)
    segments, cursor, previous = [], 0, None
    while cursor < total:
        desired = min(total, cursor + 90)
        nearby = [b for b in beats if cursor + 45 <= b <= min(total, cursor + 150)]
        end = min(nearby, key=lambda b: abs(b - desired)) if nearby and desired < total else desired
        # Do not create a final fragment shorter than one second.
        if total - end < 30:
            end = total
        template_cut = None
        if template_layout is not None:
            template_cut = template_layout[len(segments)]
            end = template_cut["out"]
        candidates = []
        for i, c in enumerate(cameras):
            lo = start + cursor - c['offset_frames']
            hi = start + end - c['offset_frames']
            if lo < 0 or hi > c['frames']:
                continue
            samples = [s for s in visuals[i]['samples'] if lo <= s['frame'] < hi]
            quality = sum(s.get('score', 0) for s in samples) / max(1, len(samples))
            dark = sum(s.get('brightness', .5) < .08 for s in samples) / max(1, len(samples))
            penalty = REUSE_MODES[reuse_mode] * overlap_ratio(lo, hi, past.get(c['sha256'], []))
            # Light usage balancing allows all good angles to participate; image
            # quality can still override fairness when an angle is poor.
            penalty += .04 * sum(s['timeline_out_frame'] - s['timeline_in_frame'] for s in segments if s['source_id'] == c['id']) / 90
            candidates.append((quality - .7 * dark - penalty - (.25 if i == previous else 0), -i, i, lo, hi))
        if not candidates:
            raise ValueError('映像不足です。指定時刻を最後までカバーするカメラがありません。短い尺を選んでください')
        preferred = [c for c in candidates if template_cut is not None and c[2] == template_cut["camera"]]
        if template_cut is not None and template_cut["camera"] is not None and not preferred:
            warnings.append("保存したカメラの区間が不足したため利用可能なカメラで置き換えました")
        _, _, i, lo, hi = max(preferred or candidates)
        segments.append({'source_id': cameras[i]['id'], 'timeline_in_frame': cursor, 'timeline_out_frame': end,
                         'source_in_frame': lo, 'source_out_frame': hi, 'speed': 1})
        if template_cut is not None:
            segments[-1]["section"] = template_cut["section"]
        previous, cursor = i, end
    result = {'schema_version': 'lnzard.edit.v1', 'timebase': {'numerator': 1, 'denominator': 30},
              'output': {'width': 1080, 'height': 1920, 'fps': 30, 'codec': 'h264', 'crop': 'center_fill', 'duration_frames': total},
              'sources': [{**c, 'visual': v} for c, v in zip(cameras, visuals)], 'audio': audio, 'segments': segments,
              'smart_reuse': {'mode': reuse_mode, 'history_db': str(history_db) if history_db else None},
              'music_analysis': {'bpm': analysis.get('bpm'), 'beat_frames': beats},
              'multicam': {'sync': sync, 'start_frame': start, 'master_camera': None if external else cameras[master]['id']},
              'warnings': sync['warnings'] + warnings + [w for v in visuals for w in v['warnings']]}
    if fixed_template is not None:
        result["fixed_template"] = fixed_template
    validate_plan(result)
    return result
