"""Read-only reference analysis. No remote acquisition and no editor database writes."""
import hashlib
import json
import math
from pathlib import Path
import statistics
import subprocess
import tempfile

from .audio import analyze_audio
from .video import analyze_video, probe_media

VERSION = 'lnzard.viral.v1'


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def metadata_checked(metadata):
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError('投稿情報はJSONオブジェクトにしてください')
    metadata = dict(metadata or {})
    for name in ('views', 'likes', 'comments', 'shares', 'followers'):
        value = metadata.get(name)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f'{name}は非負整数またはnullにしてください')
    if len(json.dumps(metadata, ensure_ascii=False, allow_nan=False)) > 65536:
        raise ValueError('メタデータが大きすぎます')
    return metadata


def text_checked(items, duration):
    if items is None:
        return None
    if not isinstance(items, list) or len(items) > 1000:
        raise ValueError('text_annotationsは1000件以内の配列にしてください')
    for item in items:
        if not isinstance(item, dict) or 'start_seconds' not in item or 'end_seconds' not in item:
            raise ValueError('各文字注釈にstart_seconds/end_secondsが必要です')
        start, end = item['start_seconds'], item['end_seconds']
        if not all(type(v) in (int, float) and math.isfinite(v) for v in (start, end)) or not 0 <= start < end <= duration:
            raise ValueError('テキスト表示時刻が不正です')
        box = item.get('box')
        if box is not None:
            if not isinstance(box, list) or len(box) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in box):
                raise ValueError('boxは正規化した[x,y,width,height]です')
            x, y, w, h = box
            if not (0 <= x < 1 and 0 <= y < 1 and 0 < w <= 1-x and 0 < h <= 1-y):
                raise ValueError('テキスト領域が画面外です')
    return items


def analyze_reference(filename, *, metadata=None, text_annotations=None):
    metadata = metadata_checked(metadata)
    path = Path(filename).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError('ローカル動画ファイルが必要です')
    before = digest(path)
    if path.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mpeg", ".mpg", ".ts", ".mts", ".m2ts", ".3gp"}:
        raise ValueError("ローカル動画コンテナを指定してください。プレイリスト・URL入力は非対応です")
    media = probe_media(path, local_only=True)
    if not media['video'] or not 0.2 <= media['duration_seconds'] <= 600:
        raise ValueError('参考動画は0.2〜600秒の映像にしてください')
    annotations = text_checked(text_annotations, media['duration_seconds'])
    visual = analyze_video(media)
    if media['audio'] and media['audio_offset_seconds'] < media['duration_seconds']:
        # Reuse the existing music engine even for locally supplied containers it
        # does not accept directly. Bounded mono PCM scratch, never source writes.
        with tempfile.TemporaryDirectory(prefix='lnzard-viral-') as tmp:
            wav = Path(tmp) / 'audio.wav'
            with tempfile.TemporaryFile() as errors:
                result = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-protocol_whitelist', 'file,pipe', '-i', str(path), '-map', '0:a:0', '-vn', '-t', str(media['duration_seconds'] - media['audio_offset_seconds']), '-ac', '1', '-ar', '22050', '-c:a', 'pcm_s16le', str(wav)], stdout=subprocess.DEVNULL, stderr=errors, timeout=900)
                if result.returncode:
                    errors.seek(0)
                    raise ValueError('音声抽出失敗: ' + errors.read(4096).decode(errors='replace'))
            audio = analyze_audio(wav)
            offset = media['audio_offset_seconds']
            for key in ('beats_seconds', 'onsets_seconds'):
                audio[key] = [v + offset for v in audio.get(key, [])]
            for key in ('energy', 'highlights', 'buildups', 'drops'):
                for row in audio.get(key, []):
                    for field in ('start_seconds', 'end_seconds', 'time_seconds'):
                        if field in row:
                            row[field] += offset
            audio['source'] = str(path)
            audio.setdefault('analysis', {})['audio_offset_seconds'] = offset
    else:
        audio = {'status': 'no_audio', 'source': str(path), 'bpm': None, 'beats_seconds': [], 'energy': [], 'highlights': [], 'drops': [], 'buildups': []}
    if digest(path) != before:
        raise ValueError('解析中に元動画が変更されました。完了後に再実行してください')
    duration = media['duration_seconds']
    cuts = sorted({f / 30 for f in visual['scene_starts'] if 0 < f / 30 < duration})
    boundaries = [0, *cuts, duration]
    intervals = [b-a for a,b in zip(boundaries, boundaries[1:])]
    beats = audio.get('beats_seconds', [])
    match = sum(min((abs(c-b) for b in beats), default=math.inf) <= .1 for c in cuts)
    notes = list(visual['warnings']) + list(audio.get('warnings', []))
    notes += ['カット検出と0.5秒間隔の映像特徴は推定。VFR・短いフラッシュは誤差や見落としがあります。', '人気の原因や将来の投稿成績は判定しません。']
    report = {'schema_version': VERSION, 'reference_id': before, 'source': media,
            'metadata': metadata, 'video': {'aspect_ratio': media['width']/media['height'], 'cuts_seconds': cuts,
            'cut_intervals_seconds': intervals, 'average_cut_seconds': statistics.mean(intervals),
            'min_cut_seconds': min(intervals), 'max_cut_seconds': max(intervals),
            'cuts_per_second': len(cuts)/duration, 'opening_cuts_seconds': [c for c in cuts if c <= 3]},
            'visual': {'samples': visual['samples'], 'zoom': {'status': 'unknown', 'reason': 'カメラ移動とズームを区別する検出器は未実装'},
            'flash_candidates_seconds': [r['frame']/30 for r in visual['samples'] if r['lighting_change'] > .25],
            'abrupt_change_candidates_seconds': [r['frame']/30 for r in visual['samples'] if r['motion'] > .2]},
            'audio': audio, 'music_cut_relation': {'tolerance_seconds': .1, 'matched_cuts': match,
            'beat_match_ratio': match/len(cuts) if cuts and beats else None},
            'text': {'method': 'manual' if annotations is not None else 'unknown', 'annotations': annotations,
            'events_per_second': len(annotations)/duration if annotations is not None else None,
            'in_opening': any(a['start_seconds'] < 3 for a in annotations) if annotations is not None else None},
            'confidence': {'level': 'low' if notes or audio.get('status') != 'ok' else 'medium',
            'scope': '編集特徴の推定。投稿成果との因果関係は評価対象外'},
            'observations': {'detected_cut_count': len(cuts)}, 'hypotheses': [], 'warnings': notes}
    report['recommended_settings'] = make_style([report])
    return report


def compare_reports(reports):
    if not reports:
        raise ValueError('1件以上の解析結果が必要です')
    unique = {r['reference_id']: r for r in reports}
    rows = []
    for r in unique.values():
        m = r['metadata']
        views = m.get('views')
        rows.append({'reference_id': r['reference_id'], 'duration_seconds': r['source']['duration_seconds'],
                     'opening_cuts': len(r['video']['opening_cuts_seconds']), 'average_cut_seconds': r['video']['average_cut_seconds'],
                     'cuts_per_second': r['video']['cuts_per_second'], 'beat_match_ratio': r['music_cut_relation']['beat_match_ratio'],
                     'drop_candidates': len(r['audio'].get('drops', [])) if r['audio']['status'] == 'ok' else None,
                     'text_events_per_second': r['text']['events_per_second'], 'views': views,
                     'like_rate': m.get('likes') / views if views and m.get('likes') is not None else None,
                     'context': {k: m.get(k) for k in ('posted_at', 'followers', 'genre', 'region', 'platform')}})
    return {'schema_version': 'lnzard.viral-comparison.v1', 'rows': rows, 'sample_count': len(rows),
            'confidence': 'low', 'caveats': ['少数・非無作為標本。日時・フォロワー数・ジャンル・地域が異なるため成果の単純比較や因果推論はできません。欠測値はnullです。']}


def make_style(reports):
    comparison = compare_reports(reports)
    rows = comparison['rows']
    duration = statistics.median(r['duration_seconds'] for r in rows)
    interval = statistics.median(r['average_cut_seconds'] for r in rows)
    style = {'schema_version': 'lnzard.editing-style.v1', 'analysis_version': VERSION,
             'reference_ids': [r['reference_id'] for r in rows], 'confidence': 'low',
             'supported': {'seconds': min((15,30,45,60,75,90), key=lambda n: abs(n-duration)),
                           'cut_interval_seconds': max(.5, min(4., interval))},
             'future_only': {'hook_within_seconds': 3, 'beat_match_ratios': [r['beat_match_ratio'] for r in rows],
                             'text_events_per_second': [r['text_events_per_second'] for r in rows],
                             'drop_candidates': [r['drop_candidates'] for r in rows], 'camera_switch_frequency': None},
             'limitations': comparison['caveats']}
    style['style_id'] = hashlib.sha256(json.dumps(style, sort_keys=True).encode()).hexdigest()
    return style


def validate_style(style):
    if not isinstance(style, dict):
        raise ValueError('編集スタイルはJSONオブジェクトにしてください')
    if style.get('schema_version') != 'lnzard.editing-style.v1':
        raise ValueError('未対応の編集スタイルです')
    fields = style.get('supported')
    if not isinstance(fields, dict) or not {'seconds', 'cut_interval_seconds'} <= fields.keys():
        raise ValueError('編集スタイルに尺とカット間隔が必要です')
    interval = fields['cut_interval_seconds']
    if type(fields['seconds']) is not int or fields['seconds'] not in (15,30,45,60,75,90) or type(interval) not in (int,float) or not math.isfinite(interval) or not .5 <= interval <= 4:
        raise ValueError('編集スタイルの値が不正です')
    return fields
