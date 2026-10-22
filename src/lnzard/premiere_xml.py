"""FCP7 xmeml v5 export from the unchanged Phase 3 frame plan.

Clip clocks are 30 fps (the plan's clock); file clocks describe native CFR media.
No edit decisions, audio choices or generated media are introduced here.
"""
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import xml.etree.ElementTree as ET

from .compatibility import effective_source
from .edit_plan import validate_plan
from .render import _verify_source

RATE = Fraction(30)


def _add(parent, tag, value=None, **attributes):
    element = ET.SubElement(parent, tag, attributes)
    if value is not None:
        element.text = str(value)
    return element


def _rate(parent, rate=RATE):
    node = _add(parent, "rate")
    nominal = round(rate)
    ntsc = rate == Fraction(nominal * 1000, 1001)
    if rate != nominal and not ntsc:
        raise ValueError(f"FCP7で扱えない素材FPSです: {rate}")
    _add(node, "timebase", nominal)
    _add(node, "ntsc", "TRUE" if ntsc else "FALSE")


def _timecode(parent, rate=RATE):
    node = _add(parent, "timecode")
    _rate(node, rate)
    _add(node, "string", "00:00:00:00")
    _add(node, "frame", 0)
    _add(node, "displayformat", "NDF")


def _inspect(source):
    raw_path = source["path"]
    if not isinstance(raw_path, str) or not Path(raw_path).is_absolute() or "://" in raw_path:
        raise ValueError("素材にはローカルの絶対パスが必要です（クラウドURLは使えません）")
    path = Path(raw_path).resolve(strict=True)
    if not path.is_file():
        raise ValueError(f"素材は通常ファイルで指定してください: {path}")
    _verify_source(source)
    run = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], capture_output=True, text=True, check=True, timeout=60)
    metadata = json.loads(run.stdout)
    video = next((s for s in metadata["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in metadata["streams"] if s["codec_type"] == "audio"), None)
    rate = RATE
    if video:
        rate = Fraction(video["avg_frame_rate"])
        if rate <= 0:
            raise ValueError("素材FPSが不正です")
        _rate(ET.Element("check"), rate)
        rotation = float(video.get("tags", {}).get("rotate", 0))
        rotation = next((float(d["rotation"]) for d in video.get("side_data_list", []) if "rotation" in d), rotation)
        if rotation % 360:
            raise ValueError("回転メタデータ付き素材のXML変換は未対応です。明示的に正規化した素材で再計画してください")
        if video.get("sample_aspect_ratio", "1:1") not in ("1:1", "N/A", "0:1"):
            raise ValueError("非正方形ピクセル素材は未対応です")
        # Scan timestamps, not just avg_frame_rate: VFR may have an integer average.
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=best_effort_timestamp_time", "-of", "csv=p=0", str(path)], stdout=subprocess.PIPE, stderr=errors, text=True)
            previous = None
            count = 0
            try:
                for line in process.stdout:
                    text = line.strip().split(",")[0]
                    if not text:
                        continue
                    timestamp = Fraction(text)
                    if previous is not None and abs((timestamp - previous) - 1 / rate) > Fraction(1, 2000):
                        raise ValueError("可変FPS・不連続タイムスタンプ素材のXML変換は未対応です。CFR素材で再計画してください")
                    previous = timestamp
                    count += 1
                if process.wait(timeout=60) != 0 or not count:
                    raise ValueError("素材のフレーム時刻を確認できません")
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                process.stdout.close()
    start = Fraction(str(metadata.get("format", {}).get("start_time", "0")))
    offset = Fraction(0)
    if audio:
        offset = Fraction(str(audio.get("start_time", str(start)))) - start
        # AAC timestamp rounding under 1 ms is tolerated; larger offsets need a
        # verified importer-specific mapping, not a guessed source trim.
    duration = Fraction(str((video or audio or {}).get("duration", metadata.get("format", {}).get("duration", 0))))
    if duration <= 0:
        raise ValueError("素材の長さが不正です")
    return {"path": path, "video": video, "audio": audio, "rate": rate, "duration": duration, "audio_offset": offset}


def _sample_video(parent, width, height, rate):
    sample = _add(parent, "samplecharacteristics")
    _rate(sample, rate)
    for tag, value in (("width", width), ("height", height), ("anamorphic", "FALSE"),
                       ("pixelaspectratio", "square"), ("fielddominance", "none")):
        _add(sample, tag, value)


def _motion(clip, width, height):
    effect = _add(_add(clip, "filter"), "effect")
    for tag, value in (("name", "Basic Motion"), ("effectid", "basic"), ("effectcategory", "motion"),
                       ("effecttype", "motion"), ("mediatype", "video")):
        _add(effect, tag, value)
    for key, name, value in (("scale", "Scale", max(Fraction(1080, width), Fraction(1920, height)) * 100),
                             ("rotation", "Rotation", Fraction(0))):
        parameter = _add(effect, "parameter")
        _add(parameter, "parameterid", key)
        _add(parameter, "name", name)
        _add(parameter, "value", f"{float(value):.9f}")
    parameter = _add(effect, "parameter")
    _add(parameter, "parameterid", "center")
    _add(parameter, "name", "Center")
    center = _add(parameter, "value")
    _add(center, "horiz", 0)
    _add(center, "vert", 0)


def _clip(track, identifier, name, start, end, source_in, source_out, file_id, media_type, channel=1):
    clip = _add(track, "clipitem", id=identifier)
    for tag, value in (("name", name), ("enabled", "TRUE"), ("duration", source_out - source_in)):
        _add(clip, tag, value)
    _rate(clip)  # Exact plan clock; native fps is on the referenced file, not reinterpreted.
    for tag, value in (("start", start), ("end", end), ("in", source_in), ("out", source_out)):
        _add(clip, tag, value)
    file = _add(clip, "file", id=file_id)
    source_track = _add(clip, "sourcetrack")
    _add(source_track, "mediatype", media_type)
    _add(source_track, "trackindex", channel)
    return clip, file


def _fill_file(file, info):
    _add(file, "name", info["path"].name)
    _add(file, "pathurl", info["path"].as_uri())
    _rate(file, info["rate"])
    _add(file, "duration", math.floor(info["duration"] * info["rate"]))
    _timecode(file, info["rate"])
    media = _add(file, "media")
    if info["video"]:
        video = info["video"]
        _sample_video(_add(media, "video"), video["width"], video["height"], info["rate"])
    if info["audio"]:
        audio = _add(media, "audio")
        sample = _add(audio, "samplecharacteristics")
        _add(sample, "depth", 16)
        _add(sample, "samplerate", info["audio"]["sample_rate"])
        _add(audio, "channelcount", info["audio"]["channels"])


def build_xml(plan, name="L-Nzard DJ Edit"):
    validate_plan(plan)
    sources = plan["sources"]
    if len({s["id"] for s in sources}) != len(sources):
        raise ValueError("素材IDが重複しています")
    info = {}
    for source in sources + ([plan["audio"]] if plan.get("audio") else []):
        key = str(Path(source["path"]).resolve()) if "://" not in source["path"] else source["path"]
        if key not in info:
            info[key] = _inspect(effective_source(source))
        else:
            _verify_source(source)
    refs = {path: f"file-{i}" for i, path in enumerate(info)}
    written = set()
    def attach(file, source):
        path = str(Path(source["path"]).resolve())
        if path not in written:
            _fill_file(file, info[path])
            written.add(path)
    root = ET.Element("xmeml", version="5")
    sequence = _add(root, "sequence", id="lnzard-sequence")
    _add(sequence, "name", name)
    _add(sequence, "duration", plan["output"]["duration_frames"])
    _rate(sequence)
    _timecode(sequence)
    media = _add(sequence, "media")
    video = _add(media, "video")
    _sample_video(_add(video, "format"), 1080, 1920, RATE)
    track = _add(video, "track")
    by_id = {s["id"]: s for s in sources}
    for i, cut in enumerate(plan["segments"]):
        source = by_id[cut["source_id"]]
        path = str(Path(source["path"]).resolve())
        details = info[path]
        if not details["video"]:
            raise ValueError("動画トラックの素材に映像がありません")
        if Fraction(cut["source_out_frame"], 30) > details["duration"] + Fraction(1, 1000):
            raise ValueError("実素材の長さよりソースOUTが大きいためXMLを作成できません")
        clip, file = _clip(track, f"video-clip-{i}", details["path"].name,
                           cut["timeline_in_frame"], cut["timeline_out_frame"], cut["source_in_frame"], cut["source_out_frame"], refs[path], "video")
        attach(file, source)
        _motion(clip, details["video"]["width"], details["video"]["height"])
    audio_media = _add(media, "audio")
    audio = plan.get("audio")
    if audio:
        path = str(Path(audio["path"]).resolve())
        details = info[path]
        if abs(details["audio_offset"]) > Fraction(1, 1000):
            raise ValueError("音声開始オフセットがある素材のXML同期は未対応です。正規化した音源で再計画してください")
        if not details["audio"]:
            raise ValueError("指定音源に音声ストリームがありません")
        if Fraction(audio["source_in_frame"] + audio["duration_frames"], 30) > details["duration"] + Fraction(1, 20):
            raise ValueError("実音源がタイムラインより短いためXMLを作成できません")
        role = "embedded_source_audio" if path in {str(Path(s["path"]).resolve()) for s in sources} else "external_bgm"
        channels = int(details["audio"]["channels"])
        if channels not in (1, 2):
            raise ValueError("XMLの音声出力はモノラル・ステレオのみ対応しています")
        for channel in range(1, channels + 1):
            audio_track = _add(audio_media, "track")
            _add(audio_track, "outputchannelindex", channel)
            clip, file = _clip(audio_track, f"audio-clip-{channel}", f"{role}: {details['path'].name}", 0, audio["duration_frames"], audio["source_in_frame"], audio["source_in_frame"] + audio["duration_frames"], refs[path], "audio", channel)
            attach(file, audio)
            logging = _add(clip, "logginginfo")
            _add(logging, "lognote", json.dumps({"role": role, "mode": audio["mode"], "rights": audio.get("rights", {})}, ensure_ascii=False, allow_nan=False))
            for linked_channel in range(1, channels + 1):
                link = _add(clip, "link")
                for tag, value in (("linkclipref", f"audio-clip-{linked_channel}"), ("mediatype", "audio"),
                                   ("trackindex", linked_channel), ("clipindex", 1), ("groupindex", 1)):
                    _add(link, tag, value)
    _add(_add(sequence, "logginginfo"), "lognote", "lnzard.edit.v1; integer 30fps clip clock; native file fps; center-fill via Basic Motion; Premiere import UNVERIFIED")
    ET.indent(root, space="  ")
    document = b'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="utf-8") + b"\n"
    validate_xml(document, plan)
    for source in sources + ([plan["audio"]] if plan.get("audio") else []):
        _verify_source(source)
        effective_source(source)
    return document


def validate_xml(document, plan):
    """Syntax + plan consistency, not a Premiere certification or DTD validator."""
    validate_plan(plan)
    root = ET.fromstring(document)
    if root.tag != "xmeml" or root.get("version") != "5":
        raise ValueError("FCP7 xmeml version 5ではありません")
    sequence = root.find("sequence")
    def text(node, path):
        value = node.findtext(path) if node is not None else None
        if value is None:
            raise ValueError(f"XMLの必須項目がありません: {path}")
        return value
    if int(text(sequence, "duration")) != plan["output"]["duration_frames"] or text(sequence, "rate/timebase") != "30" or text(sequence, "rate/ntsc") != "FALSE":
        raise ValueError("シーケンスの尺・FPSが計画と一致しません")
    sample = sequence.find("media/video/format/samplecharacteristics")
    if text(sample, "width") != "1080" or text(sample, "height") != "1920":
        raise ValueError("縦シーケンスの寸法が一致しません")
    clip_ids = [c.get("id") for c in root.iter("clipitem")]
    if None in clip_ids or len(clip_ids) != len(set(clip_ids)):
        raise ValueError("XMLのクリップIDが不正・重複しています")
    definitions = {}
    for file in root.iter("file"):
        if file.find("pathurl") is not None:
            if file.get("id") in definitions:
                raise ValueError("XML素材定義IDが重複しています")
            definitions[file.get("id")] = file
    def check_clip(clip, bounds, path):
        actual = tuple(int(text(clip, key)) for key in ("start", "end", "in", "out"))
        if actual != bounds or text(clip, "rate/timebase") != "30" or text(clip, "rate/ntsc") != "FALSE":
            raise ValueError("XMLのカット位置が編集計画と一致しません")
        file_ref = clip.find("file")
        file = definitions.get(file_ref.get("id")) if file_ref is not None else None
        if file is None or text(file, "pathurl") != Path(path).resolve().as_uri():
            raise ValueError("XMLの素材参照パスが編集計画と一致しません")
    clips = sequence.findall("media/video/track/clipitem")
    if len(clips) != len(plan["segments"]):
        raise ValueError("XMLの映像カット数が一致しません")
    # Resolve/hash each media once, not once per cut in a long DJ timeline.
    sources = {s["id"]: effective_source(s) for s in plan["sources"]}
    for clip, cut in zip(clips, plan["segments"]):
        check_clip(clip, tuple(cut[k] for k in ("timeline_in_frame", "timeline_out_frame", "source_in_frame", "source_out_frame")), sources[cut["source_id"]]["path"])
        effect = clip.find("filter/effect")
        item = sources[cut["source_id"]]
        width, height = item["width"], item["height"]
        expected_scale = max(Fraction(1080, width), Fraction(1920, height)) * 100
        scale = float(text(effect, "parameter[parameterid='scale']/value"))
        if text(effect, "effectid") != "basic" or not math.isfinite(scale) or abs(scale - float(expected_scale)) > 1e-6:
            raise ValueError("XMLの中央クロップ倍率が編集計画と一致しません")
        if any(text(effect, f"parameter[parameterid='center']/value/{axis}") != "0" for axis in ("horiz", "vert")) or float(text(effect, "parameter[parameterid='rotation']/value")) != 0:
            raise ValueError("XMLの中央配置が編集計画と一致しません")
    audio_clips = sequence.findall("media/audio/track/clipitem")
    if bool(audio_clips) != bool(plan.get("audio")):
        raise ValueError("XMLの音声有無が編集計画と一致しません")
    if audio_clips:
        audio_file = definitions[audio_clips[0].find("file").get("id")]
        expected_channels = int(text(audio_file, "media/audio/channelcount"))
        if expected_channels not in (1, 2) or len(audio_clips) != expected_channels:
            raise ValueError("XMLの音声チャンネル数とトラック数が一致しません")
    resolved_audio = effective_source(plan["audio"]) if audio_clips else None
    for channel, clip in enumerate(audio_clips, 1):
        if text(clip, "sourcetrack/mediatype") != "audio" or text(clip, "sourcetrack/trackindex") != str(channel):
            raise ValueError("XMLの音声チャンネル参照が不正です")
        audio = plan["audio"]
        check_clip(clip, (0, audio["duration_frames"], audio["source_in_frame"], audio["source_in_frame"] + audio["duration_frames"]), resolved_audio["path"])
    return root


def export_xml(plan, filename, *, name="L-Nzard DJ Edit"):
    destination = Path(filename).expanduser().absolute()
    if destination.suffix.lower() != ".xml":
        raise ValueError("XML出力には.xml拡張子を指定してください")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"既存ファイルは上書きしません: {destination}")
    document = build_xml(plan, name)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".lnzard-xml-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(document)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return document
