"""Deterministic hard-cut planning; no media mutations and no generated imagery."""
import bisect
import json
import math
from pathlib import Path

from .video import FPS, analyze_video, probe_media
from .reuse_history import MODES as REUSE_MODES, default_history_path, history_snapshot, identify_source, overlap_ratio

MODES = (15, 30, 45, 60, 75, 90)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def load_music_analysis(filename, music):
    warnings = []
    empty = {"beats_seconds": [], "buildups": [], "drops": [], "bpm": None}
    if filename is None:
        return empty, ["音楽解析JSON未指定。2秒間隔のカットへフォールバック"]
    try:
        data = json.loads(Path(filename).read_text(encoding="utf-8"))
        if data.get("schema_version") != "lnzard.audio.v1" or data.get("status") != "ok":
            raise ValueError("Phase 2の正常な解析結果ではありません")
        if not music or Path(data["source"]).expanduser().resolve() != Path(music["path"]):
            raise ValueError("解析JSONの音源と使用音源が一致しません")
        beats = data["beats_seconds"]
        end = music["audio_offset_seconds"] + music["audio_duration_seconds"]
        if not isinstance(beats, list) or any(not _number(t) or t < 0 or t > end + .1 for t in beats) or beats != sorted(set(beats)):
            raise ValueError("ビート時刻が不正です")
        for item in data.get("buildups", []):
            if not all(_number(item.get(k)) for k in ("start_seconds", "end_seconds")) or not 0 <= item["start_seconds"] < item["end_seconds"] <= end + .1:
                raise ValueError("ビルドアップ区間が不正です")
        for item in data.get("drops", []):
            if not _number(item.get("time_seconds")) or not 0 <= item["time_seconds"] <= end + .1:
                raise ValueError("ドロップ時刻が不正です")
        if data.get("bpm") is not None and (not _number(data["bpm"]) or not 20 <= data["bpm"] <= 400):
            raise ValueError("BPMが不正です")
        if len(beats) < 2:
            warnings.append("有効なビートが不足。2秒間隔を併用")
        return data, warnings
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return empty, [f"音楽解析読込失敗。定間隔カットへフォールバック: {exc}"]


def build_plan(sources, analysis_file=None, *, music_source=None, seconds=30, allow_silent=False, rights=None, reuse_mode="prefer_unused", history_db=None, editing_style=None, fixed_template=None, usage_snapshot=None, output_seconds=None):
    style_fields = None
    if fixed_template is not None:
        from .templates import validate_template
        validate_template(fixed_template)
        if editing_style is not None:
            raise ValueError("固定テンプレートと参考動画スタイルは同時指定できません")
        seconds = fixed_template["seconds"]
    if editing_style is not None:
        from .viral import validate_style
        style_fields = validate_style(editing_style)
        seconds = style_fields["seconds"]
    if output_seconds is not None:
        seconds = output_seconds
    if reuse_mode not in REUSE_MODES:
        raise ValueError("未対応のSMART REUSEモードです")
    history_db = Path(history_db).expanduser().resolve() if history_db is not None else default_history_path()
    if seconds not in MODES:
        raise ValueError(f"編集時間は{MODES}から選んでください")
    if not sources:
        raise ValueError("動画素材が必要です")
    media = [probe_media(p) for p in sources]
    if len({m["path"] for m in media}) != len(media):
        raise ValueError("同じ動画素材を重複指定できません")
    if any(not m["video"] or m["frames"] <= 0 for m in media):
        raise ValueError("すべての素材に有効な映像が必要です")
    for item in media:
        item["sha256"] = identify_source(item)["sha256"]
    if len({m["sha256"] for m in media}) != len(media):
        raise ValueError("別名でも同じ内容の動画は重複指定できません")
    past = history_snapshot(history_db) if reuse_mode != "ignore_history" else {}
    if usage_snapshot is not None:
        past = usage_snapshot
    total = seconds * FPS
    if sum(m["frames"] for m in media) < total:
        raise ValueError("素材不足です。指定時間以上の映像を用意してください（自動ループはしません）")
    music = probe_media(music_source or sources[0])
    warnings = []
    if not music["audio"]:
        if not allow_silent:
            raise ValueError("音声がありません。別音源を指定するか--allow-silentを明示してください")
        music = None
        warnings.append("明示指定により無音動画を生成します")
    elif music["audio_offset_seconds"] + music["audio_duration_seconds"] + .05 < seconds:
        raise ValueError("音源が指定時間より短いため編集できません")
    data, notes = load_music_analysis(analysis_file, music)
    warnings.extend(notes)
    visuals = []
    for item in media:
        try:
            visual = analyze_video(item)
        except Exception as exc:
            visual = {"scene_starts": [0], "samples": [{"frame": 0, "score": 0, "motion": 0, "lighting_change": 0, "quality": 0}], "warnings": [f"映像解析失敗。先頭からの通常カットを使用: {type(exc).__name__}: {exc}"]}
        visuals.append(visual)
        warnings.extend(visual["warnings"])
    available = []
    for item, visual in zip(media, visuals):
        boundaries = sorted({0, item["frames"], *[f for f in visual["scene_starts"] if 0 < f < item["frames"]]})
        available.append(list(zip(boundaries, boundaries[1:])))
    template_layout = None
    if fixed_template is not None:
        from .templates import layout
        template_layout, notes = layout(fixed_template, data, total)
        warnings.extend(notes)
        if any(c["camera"] is not None for c in fixed_template["cuts"]):
            warnings.append("1本編集では保存したカメラ順は使わず、同じカット構成を1本の素材に適用します")
        # A fixed cut may span a detected scene. Keep the original material
        # capacity and no-overlap constraints without changing the cut rhythm.
        available = [[(0, item["frames"])] for item in media]
    if reuse_mode == 'unused_only':
        from .reuse_history import unused_ranges
        available = [[part for lo,hi in ranges for part in unused_ranges(lo,hi,past.get(item['sha256'], []))] for item,ranges in zip(media,available)]
        if sum(hi-lo for ranges in available for lo,hi in ranges) < total:
            raise ValueError('未使用の素材区間が不足しています。使用済み区間の重複は許可しません。別の素材を選んでください')
    beats = sorted(set(round(t * FPS) for t in data["beats_seconds"] if 0 < t < seconds))
    # A reliable musical grid is preferred; sparse/missing grids get explicit fallback.
    segments, cursor, previous_source, previous_scene = [], 0, None, None
    while cursor < total:
        buildup = any(x["start_seconds"] <= cursor / FPS < x["end_seconds"] for x in data.get("buildups", []))
        desired = 1 * FPS if buildup else 2 * FPS
        # Typical four-beat cuts, two-beat cuts in build-ups, bounded for extreme tempos.
        bpm = data.get("bpm")
        if bpm:
            desired = round(min(4, max(.5, (2 if buildup else 4) * 60 / bpm)) * FPS)
        if style_fields is not None:
            desired = max(FPS // 2, round(style_fields["cut_interval_seconds"] * FPS * (.5 if buildup else 1)))
        ideal = min(total, cursor + desired)
        nearby = [b for b in beats if cursor + 8 <= b <= min(total, cursor + desired + FPS)]
        end = min(nearby, key=lambda b: abs(b - ideal)) if nearby and ideal < total else ideal
        template_cut = None
        if template_layout is not None:
            template_cut = template_layout[len(segments)]
            end = template_cut["out"]
        length = end - cursor
        capacity = max(hi - lo for ranges in available for lo, hi in ranges)
        if length > capacity and template_layout is not None:
            raise ValueError("固定テンプレートのカットを配置する未使用の連続区間が不足しています。重複は許可しません")
        if length > capacity:
            possible = [b for b in beats if cursor < b <= cursor + capacity]
            end = max(possible) if possible else min(total, cursor + capacity)
            length = end - cursor
        drop = any(cursor <= round(x["time_seconds"] * FPS) < end or abs(cursor - round(x["time_seconds"] * FPS)) <= 3 for x in data.get("drops", []))
        candidates = []
        for i, (ranges, visual) in enumerate(zip(available, visuals)):
            for j, (lo, hi) in enumerate(ranges):
                if hi - lo < length:
                    continue
                neutral = {"frame": lo, "score": 0, "motion": 0, "lighting_change": 0}
                history_anchors = []
                if reuse_mode != "ignore_history":
                    for used_in, used_out in past.get(media[i]["sha256"], []):
                        for anchor in (used_out, used_in - length):
                            if lo <= anchor <= hi - length:
                                nearest = min(visual["samples"], key=lambda sample: abs(sample["frame"] - anchor))
                                history_anchors.append({**(nearest if abs(nearest["frame"] - anchor) <= FPS else neutral), "frame": anchor})
                for sample in [neutral, *visual["samples"], *history_anchors]:
                    if not lo <= sample["frame"] < hi:
                        continue
                    # Place the strongest visual event near the clip start (the opening hook).
                    start = lo if template_layout is not None else max(lo, min(hi - length, sample["frame"]))
                    scene = bisect.bisect_right(visual["scene_starts"], start) - 1
                    score = sample["score"]
                    if drop:
                        score += 2 * sample["motion"] + 2 * sample["lighting_change"]
                    if i == previous_source and scene == previous_scene:
                        score -= .25
                    score -= REUSE_MODES[reuse_mode] * overlap_ratio(start, start + length, past.get(media[i]["sha256"], []))
                    candidates.append((score, -i, -start, i, j, start, scene))
        if not candidates:
            raise ValueError("利用可能な素材区間が不足しています")
        _, _, _, i, j, start, scene = max(candidates)
        lo, hi = available[i].pop(j)
        if lo < start:
            available[i].append((lo, start))
        if start + length < hi:
            available[i].append((start + length, hi))
        segments.append({"timeline_in_frame": cursor, "timeline_out_frame": end,
                         "source_id": f"video-{i}", "source_in_frame": start,
                         "source_out_frame": start + length, "speed": 1,
                         "reason": "opening_highlight" if not cursor else "drop" if drop else "buildup" if buildup else "beat_cut" if end in beats else "fallback_cut",
                         "history_overlap_ratio": round(overlap_ratio(start, start + length, past.get(media[i]["sha256"], [])), 6) if reuse_mode != "ignore_history" else None,
                         "source_scene_index": scene, "beat_aligned_out": end in beats})
        if template_cut is not None:
            segments[-1]["section"] = template_cut["section"]
        cursor, previous_source, previous_scene = end, i, scene
    unsynced = sum(not s["beat_aligned_out"] for s in segments[:-1])
    if unsynced:
        warnings.append(f"ビート不足または残素材区間が短いため、{unsynced}か所の内部カットはビート非同期です")
    plan = {"smart_reuse": {"mode": reuse_mode, "history_db": str(history_db), "penalty_strength": REUSE_MODES[reuse_mode]}, "schema_version": "lnzard.edit.v1", "timebase": {"numerator": 1, "denominator": FPS},
            "output": {"width": 1080, "height": 1920, "fps": FPS, "codec": "h264", "duration_frames": total, "crop": "center_fill"},
            "sources": [{"id": f"video-{i}", **m, "visual": visuals[i]} for i, m in enumerate(media)],
            "audio": None if music is None else {**music, "timeline_in_frame": 0, "duration_frames": total, "source_in_frame": 0, "mode": "continuous_music", "rights": rights or {"owner": None, "license": None, "permission_note": None}},
            "music_analysis": {"path": str(Path(analysis_file).resolve()) if analysis_file else None, "bpm": data.get("bpm"), "beat_frames": beats},
            "segments": segments, "warnings": warnings + ["中央クロップです。人物追跡は行いません。音声は指定音源の先頭から連続使用し、並べ替えた映像との口元・手元の一致は保証しません。"]}
    if fixed_template is not None:
        plan["fixed_template"] = fixed_template
    validate_plan(plan)
    if editing_style is not None:
        plan["editing_style"] = {"style_id": editing_style.get("style_id"), "reference_ids": editing_style.get("reference_ids", []), "applied": dict(style_fields)}
    return plan


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError("編集計画はJSONオブジェクトにしてください")
    if plan.get("schema_version") != "lnzard.edit.v1" or plan.get("timebase") != {"numerator": 1, "denominator": FPS}:
        raise ValueError("未対応の編集計画形式です")
    output = plan["output"]
    if any(output[k] != v for k, v in {"width": 1080, "height": 1920, "fps": FPS, "codec": "h264", "crop": "center_fill"}.items()):
        raise ValueError("未対応の出力設定です")
    sources = {s["id"]: s for s in plan["sources"]}
    occupied = {key: [] for key in sources}
    cursor = 0
    for segment in plan["segments"]:
        a, b, x, y = [segment[k] for k in ("timeline_in_frame", "timeline_out_frame", "source_in_frame", "source_out_frame")]
        if any(type(v) is not int for v in (a, b, x, y)) or a != cursor or b <= a or y - x != b - a or x < 0 or segment["speed"] != 1:
            raise ValueError("不正なフレーム区間です")
        key = segment["source_id"]
        if key not in sources or y > sources[key]["frames"]:
            raise ValueError("素材範囲外です")
        if any(x < end and y > start for start, end in occupied[key]):
            raise ValueError("同じ映像区間が重複使用されています")
        occupied[key].append((x, y))
        cursor = b
    if cursor != output["duration_frames"] or cursor not in [n * FPS for n in MODES]:
        raise ValueError("出力尺が不正です")
    audio = plan.get("audio")
    if audio and (audio["mode"] != "continuous_music" or audio["timeline_in_frame"] != 0 or (type(audio["source_in_frame"]) is not int or audio["source_in_frame"] < 0) or audio["duration_frames"] != cursor):
        raise ValueError("未対応の音声タイムラインです")
