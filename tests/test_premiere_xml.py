import copy
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import opentimelineio as otio
import pytest

from lnzard.edit_plan import validate_plan
from lnzard.premiere_xml import build_xml, export_xml, validate_xml
from lnzard.video import probe_media


@pytest.fixture(scope="module")
def assets(tmp_path_factory):
    root = tmp_path_factory.mktemp("xml assets 日本語")
    videos = []
    for fps in (24, 60):
        path = root / f"DJ & camera {fps}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=blue:s=160x90:r={fps}:d=92", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=92", "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-q:v", "5", "-c:a", "aac", "-threads", "2", str(path)], check=True)
        videos.append(path)
    for extension in ("wav", "mp3"):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=92", "-ac", "2", str(root / f"BGM 日本語.{extension}")], check=True)
    return root, videos


def plan_for(videos, seconds=15, music="embedded"):
    sources = [{"id": f"video-{i}", **probe_media(path)} for i, path in enumerate(videos)]
    total = seconds * 30
    segments = []
    cursor = 0
    # Uneven cut boundaries exercise exact 30-fps time, not seconds rounding.
    sizes = [31, 62, 89, 43, 97]
    while cursor < total:
        length = min(sizes[len(segments) % len(sizes)], total - cursor)
        index = len(segments) % len(sources)
        segments.append({"timeline_in_frame": cursor, "timeline_out_frame": cursor + length,
                         "source_id": sources[index]["id"], "source_in_frame": cursor,
                         "source_out_frame": cursor + length, "speed": 1})
        cursor += length
    audio = None
    if music is not None:
        audio = {**probe_media(videos[0] if music == "embedded" else music), "timeline_in_frame": 0,
                 "source_in_frame": 0, "duration_frames": total, "mode": "continuous_music",
                 "rights": {"owner": "Test Author", "license": "generated test audio", "permission_note": "no downloaded music"}}
    plan = {"schema_version": "lnzard.edit.v1", "timebase": {"numerator": 1, "denominator": 30},
            "output": {"width": 1080, "height": 1920, "fps": 30, "codec": "h264", "crop": "center_fill", "duration_frames": total},
            "sources": sources, "audio": audio, "segments": segments}
    validate_plan(plan)
    return plan


def read_independently(document):
    return otio.adapters.read_from_string(document.decode("utf-8"), adapter_name="fcp_xml")


@pytest.mark.parametrize("seconds", [15, 30, 60, 90])
def test_single_video_all_durations_and_independent_reader(assets, seconds):
    plan = plan_for(assets[1][:1], seconds)
    root = validate_xml(build_xml(plan), plan)
    assert root.findtext("sequence/duration") == str(seconds * 30)
    timeline = read_independently(build_xml(plan))
    video = next(t for t in timeline.tracks if t.kind == otio.schema.TrackKind.Video)
    assert len(video) == len(plan["segments"])
    for clip, cut in zip(video, plan["segments"]):
        position = video.range_of_child(clip)
        assert position.start_time.rescaled_to(30).value == cut["timeline_in_frame"]
        assert position.end_time_exclusive().rescaled_to(30).value == cut["timeline_out_frame"]
        assert clip.source_range.start_time.rescaled_to(30).value == cut["source_in_frame"]
        assert clip.source_range.end_time_exclusive().rescaled_to(30).value == cut["source_out_frame"]
    assert timeline.duration().rescaled_to(30).value == seconds * 30


def test_multiple_video_native_fps_paths_crop_and_audio_role(assets):
    plan = plan_for(assets[1])
    document = build_xml(plan)
    root = ET.fromstring(document)
    definitions = root.findall(".//file/pathurl/..")
    assert {int(f.findtext("rate/timebase")) for f in definitions} == {24, 60}
    assert {f.findtext("pathurl") for f in definitions} == {p.as_uri() for p in assets[1]}
    assert b"%20" in document and b"%26" in document
    clips = root.findall("sequence/media/video/track/clipitem")
    assert len(clips) > 2
    assert float(clips[0].findtext("filter/effect/parameter[parameterid='scale']/value")) == pytest.approx(1920 / 90 * 100)
    assert clips[0].findtext("filter/effect/parameter[parameterid='center']/value/horiz") == "0"
    audio = root.findall("sequence/media/audio/track/clipitem")
    assert len(audio) == 1
    note = json.loads(audio[0].findtext("logginginfo/lognote"))
    assert note["role"] == "embedded_source_audio"
    assert note["rights"] == plan["audio"]["rights"]
    timeline = read_independently(document)
    tracks = [t for t in timeline.tracks if t.kind == otio.schema.TrackKind.Video]
    assert len(tracks[0]) == len(plan["segments"])


@pytest.mark.parametrize("extension", ["wav", "mp3"])
def test_external_stereo_bgm(assets, extension):
    path = assets[0] / f"BGM 日本語.{extension}"
    plan = plan_for(assets[1], music=path)
    root = validate_xml(build_xml(plan), plan)
    clips = root.findall("sequence/media/audio/track/clipitem")
    assert len(clips) == 2
    for channel, clip in enumerate(clips, 1):
        assert clip.findtext("sourcetrack/trackindex") == str(channel)
        assert json.loads(clip.findtext("logginginfo/lognote"))["role"] == "external_bgm"
        assert [clip.findtext(p) for p in ("start", "end", "in", "out")] == ["0", "450", "0", "450"]
    timeline = read_independently(build_xml(plan))
    assert len([t for t in timeline.tracks if t.kind == otio.schema.TrackKind.Audio]) == 2


def test_silent_timeline_and_originals_unchanged(assets):
    from lnzard.ingest import digest
    before = [digest(p) for p in assets[1]]
    plan = plan_for(assets[1], music=None)
    root = validate_xml(build_xml(plan), plan)
    assert not root.findall("sequence/media/audio/track/clipitem")
    assert [digest(p) for p in assets[1]] == before


def test_missing_changed_media_and_url_refused(assets, tmp_path):
    plan = plan_for(assets[1])
    broken = copy.deepcopy(plan)
    broken["sources"][0]["path"] = str(tmp_path / "missing.mp4")
    with pytest.raises(FileNotFoundError):
        build_xml(broken)
    broken = copy.deepcopy(plan)
    broken["sources"][0]["size_bytes"] += 1
    with pytest.raises(ValueError, match="変更"):
        build_xml(broken)
    broken = copy.deepcopy(plan)
    broken["sources"][0]["path"] = "https://drive.google.com/file/video"
    with pytest.raises(ValueError, match="絶対パス"):
        build_xml(broken)


@pytest.mark.parametrize("field", ["start", "end", "in", "out"])
def test_xml_tampered_frame_detected(assets, field):
    plan = plan_for(assets[1])
    root = ET.fromstring(build_xml(plan))
    node = root.find(f"sequence/media/video/track/clipitem/{field}")
    node.text = str(int(node.text) + 1)
    with pytest.raises(ValueError, match="カット位置"):
        validate_xml(ET.tostring(root), plan)


def test_syntax_path_and_audio_validation(assets):
    plan = plan_for(assets[1])
    with pytest.raises(ET.ParseError):
        validate_xml(b"<invalid", plan)
    root = ET.fromstring(build_xml(plan))
    root.find(".//pathurl").text = "file:///wrong/source.mp4"
    with pytest.raises(ValueError, match="参照"):
        validate_xml(ET.tostring(root), plan)
    root = ET.fromstring(build_xml(plan))
    track = root.find("sequence/media/audio/track")
    track.remove(track.find("clipitem"))
    with pytest.raises(ValueError, match="音声有無"):
        validate_xml(ET.tostring(root), plan)


def test_export_no_overwrite_cli_and_plan_unchanged(assets, tmp_path):
    plan = plan_for(assets[1])
    original = copy.deepcopy(plan)
    path = tmp_path / "timeline.xml"
    export_xml(plan, path)
    assert plan == original
    with pytest.raises(FileExistsError):
        export_xml(plan, path)
    alias = tmp_path / "existing-link.xml"
    alias.symlink_to(tmp_path / "not-created.xml")
    with pytest.raises(FileExistsError):
        export_xml(plan, alias)
    assert not (tmp_path / "not-created.xml").exists()
    plan_path = tmp_path / "edit_plan.json"
    plan_path.write_text(json.dumps(plan))
    result = subprocess.run([sys.executable, "-m", "lnzard.premiere_cli", "--plan", str(plan_path), "--output", str(tmp_path / "cli.xml")], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "未検証" in result.stdout
    plan_path.write_text("[]")
    result = subprocess.run([sys.executable, "-m", "lnzard.premiere_cli", "--plan", str(plan_path), "--output", str(tmp_path / "bad.xml")], capture_output=True, text=True)
    assert result.returncode == 1
    assert not (tmp_path / "bad.xml").exists()


def test_real_no_audio_video(assets, tmp_path):
    path = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(assets[1][0]), "-map", "0:v:0", "-c", "copy", "-an", str(path)], check=True)
    plan = plan_for([path], music=None)
    assert not plan["sources"][0]["audio"]
    root = validate_xml(build_xml(plan), plan)
    assert not root.findall(".//audio/track/clipitem")


def test_ntsc_native_rate_exact_plan_clock(tmp_path):
    path = tmp_path / "ntsc.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x36:r=30000/1001:d=16", "-an", "-c:v", "mpeg4", str(path)], check=True)
    plan = plan_for([path], music=None)
    document = build_xml(plan)
    root = ET.fromstring(document)
    file = root.find(".//file[pathurl]")
    assert file.findtext("rate/ntsc") == "TRUE"
    assert file.findtext("rate/timebase") == "30"
    timeline = read_independently(document)
    assert timeline.duration().rescaled_to(30).value == 450
    assert list(timeline.find_clips())[1].source_range.start_time.rescaled_to(30).value == 31


def test_vfr_rotation_and_audio_offset_fail_explicitly(assets, tmp_path):
    variable = tmp_path / "vfr.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x36:r=60:d=20", "-vf", "select=if(lt(t\\,10)\\,not(mod(n\\,2))\\,not(mod(n\\,3)))", "-fps_mode", "vfr", "-c:v", "mpeg4", str(variable)], check=True)
    with pytest.raises(ValueError, match="FPS"):
        build_xml(plan_for([variable], music=None))
    rotated = tmp_path / "rotated.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation:v:0", "90", "-i", str(assets[1][0]), "-c", "copy", str(rotated)], check=True)
    with pytest.raises(ValueError, match="回転"):
        build_xml(plan_for([rotated]))
    delayed = tmp_path / "offset.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(assets[1][0]), "-itsoffset", "2", "-i", str(assets[0] / "BGM 日本語.wav"), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-t", "92", str(delayed)], check=True)
    with pytest.raises(ValueError, match="オフセット"):
        build_xml(plan_for([delayed]))


def test_xml_wrong_crop_and_channel_count_rejected(assets):
    plan = plan_for(assets[1], music=assets[0] / "BGM 日本語.wav")
    root = ET.fromstring(build_xml(plan))
    root.find(".//parameter[parameterid='scale']/value").text = "100"
    with pytest.raises(ValueError, match="クロップ"):
        validate_xml(ET.tostring(root), plan)
    root = ET.fromstring(build_xml(plan))
    audio = root.find("sequence/media/audio")
    audio.remove(audio.findall("track")[1])
    with pytest.raises(ValueError, match="チャンネル数"):
        validate_xml(ET.tostring(root), plan)


def test_same_saved_plan_drives_mp4_and_xml(assets, tmp_path):
    from lnzard.render import render_plan
    plan_path = tmp_path / "edit_plan.json"
    plan_path.write_text(json.dumps(plan_for(assets[1])))
    before = plan_path.read_bytes()
    saved = json.loads(before)
    metadata = render_plan(saved, tmp_path / "final.mp4")
    document = export_xml(saved, tmp_path / "final.xml")
    root = validate_xml(document, saved)
    stream = next(s for s in metadata["streams"] if s["codec_type"] == "video")
    assert int(stream["nb_read_frames"]) == int(root.findtext("sequence/duration")) == 450
    assert plan_path.read_bytes() == before
