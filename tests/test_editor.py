import copy
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest

from lnzard.edit_plan import MODES, build_plan, validate_plan
from lnzard.render import inspect_output, render_plan
from lnzard.video import analyze_video, probe_media


@pytest.fixture
def fake_assets(tmp_path, monkeypatch):
    import lnzard.edit_plan as module
    source = tmp_path / "dj.mp4"
    source.touch()
    def probe(path):
        return {"path": str(Path(path).resolve()), "frames": 3600, "duration_seconds": 120,
                "video": True, "audio": True, "audio_offset_seconds": 0, "audio_duration_seconds": 120,
                "width": 1920, "height": 1080, "source_fps": "24/1", "size_bytes": 0, "mtime_ns": source.stat().st_mtime_ns}
    def analyze(media):
        return {"scene_starts": list(range(0, 3600, 150)),
                "samples": [{"frame": i * 30, "score": .95 if i == 10 else .3,
                             "motion": .8 if i == 50 else .01, "lighting_change": .5 if i == 50 else .01,
                             "quality": .8, "brightness": .5} for i in range(120)], "warnings": []}
    monkeypatch.setattr(module, "probe_media", probe)
    monkeypatch.setattr(module, "analyze_video", analyze)
    analysis = tmp_path / "audio.json"
    analysis.write_text(json.dumps({"schema_version": "lnzard.audio.v1", "source": str(source), "status": "ok", "bpm": 120,
                                    "beats_seconds": [i / 2 for i in range(240)],
                                    "buildups": [{"start_seconds": 4, "end_seconds": 8}], "drops": [{"time_seconds": 12}]}))
    return source, analysis


@pytest.mark.parametrize("seconds", MODES)
def test_modes_integer_frames_beat_cuts_and_no_reuse(fake_assets, seconds):
    source, analysis = fake_assets
    plan = build_plan([source], analysis, seconds=seconds)
    validate_plan(plan)
    assert plan["output"]["duration_frames"] == seconds * 30
    assert plan["segments"][0]["source_in_frame"] == 300
    assert all(s["beat_aligned_out"] for s in plan["segments"][:-1])
    normal = [s["timeline_out_frame"] - s["timeline_in_frame"] for s in plan["segments"] if s["reason"] == "beat_cut"]
    build = [s["timeline_out_frame"] - s["timeline_in_frame"] for s in plan["segments"] if s["reason"] == "buildup"]
    assert build and np.mean(build) < np.mean(normal)
    assert any(s["reason"] == "drop" for s in plan["segments"])


def test_music_and_visual_failure_fallback(fake_assets, monkeypatch):
    import lnzard.edit_plan as module
    source, analysis = fake_assets
    analysis.write_text("{broken")
    def fail(media):
        raise RuntimeError("simulated OpenCV error")
    monkeypatch.setattr(module, "analyze_video", fail)
    plan = build_plan([source], analysis, seconds=15)
    validate_plan(plan)
    assert any("フォールバック" in w for w in plan["warnings"])
    assert plan["segments"][0]["source_in_frame"] == 0


def test_short_media_audio_and_explicit_silence(fake_assets, monkeypatch):
    import lnzard.edit_plan as module
    source, analysis = fake_assets
    original = module.probe_media
    def short(path):
        result = original(path)
        result["frames"] = 100
        return result
    monkeypatch.setattr(module, "probe_media", short)
    with pytest.raises(ValueError, match="素材不足"):
        build_plan([source], analysis, seconds=15)
    def silent(path):
        result = original(path)
        result["audio"] = False
        return result
    monkeypatch.setattr(module, "probe_media", silent)
    with pytest.raises(ValueError, match="音声がありません"):
        build_plan([source], seconds=15)
    assert build_plan([source], seconds=15, allow_silent=True)["audio"] is None
    def short_audio(path):
        result = original(path)
        result["audio_duration_seconds"] = 1
        return result
    monkeypatch.setattr(module, "probe_media", short_audio)
    with pytest.raises(ValueError, match="音源"):
        build_plan([source], seconds=15)


def test_rights_and_mismatched_analysis(fake_assets):
    source, analysis = fake_assets
    rights = {"owner": "test author", "license": "original", "permission_note": "generated tone"}
    plan = build_plan([source], analysis, seconds=15, rights=rights)
    assert plan["audio"]["rights"] == rights
    data = json.loads(analysis.read_text())
    data["source"] = "/different/audio.wav"
    analysis.write_text(json.dumps(data))
    plan = build_plan([source], analysis, seconds=15)
    assert plan["music_analysis"]["bpm"] is None
    assert any("一致" in w for w in plan["warnings"])


@pytest.mark.parametrize("kind", ["overlap", "gap", "speed", "source_bound", "length"])
def test_invalid_plans_rejected(fake_assets, kind):
    plan = build_plan([fake_assets[0]], seconds=15)
    if kind == "overlap":
        plan["segments"][1]["source_in_frame"] = plan["segments"][0]["source_in_frame"]
        plan["segments"][1]["source_out_frame"] = plan["segments"][0]["source_out_frame"]
    elif kind == "gap":
        plan["segments"][1]["timeline_in_frame"] += 1
    elif kind == "speed":
        plan["segments"][0]["speed"] = 2
    elif kind == "source_bound":
        plan["sources"][0]["frames"] = 1
    else:
        plan["output"]["duration_frames"] += 1
    with pytest.raises(ValueError):
        validate_plan(plan)


@pytest.fixture(scope="module")
def real_videos(tmp_path_factory):
    root = tmp_path_factory.mktemp("videos")
    first = root / "camera one.mp4"
    second = root / "camera-two.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=160x90:r=24:d=3",
                    "-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=17", "-f", "lavfi", "-i", "aevalsrc=0.2*sin(2*PI*(220*t+15*t*t)):s=48000:d=20",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-map", "2:a:0", "-c:v", "mpeg4", "-q:v", "3", "-c:a", "aac", "-threads", "2", str(first)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=10", "-c:v", "mpeg4", "-q:v", "3", "-threads", "2", str(second)], check=True)
    return first, second


def test_real_scene_motion_exposure_and_quality(real_videos):
    visual = analyze_video(probe_media(real_videos[0]))
    assert not visual["warnings"]
    assert any(abs(frame - 90) < 5 for frame in visual["scene_starts"])
    dark = [s for s in visual["samples"] if s["frame"] < 75]
    active = [s for s in visual["samples"] if s["frame"] > 120]
    assert max(s["score"] for s in dark) < np.mean([s["score"] for s in active])
    assert max(s["motion"] for s in active) > 0


def decode_audio(path):
    run = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "f32le", "-"], capture_output=True, check=True)
    return np.frombuffer(run.stdout, dtype="<f4")


def test_real_render_mixed_fps_frames_crop_audio_and_source_preservation(real_videos, tmp_path):
    from lnzard.audio import save_report
    from lnzard.ingest import digest
    original = [digest(p) for p in real_videos]
    plan = build_plan(real_videos, seconds=15, rights={"license": "synthetic test"})
    assert len({s["source_id"] for s in plan["segments"]}) == 2
    assert plan["segments"][0]["source_in_frame"] >= 90
    plan_file = tmp_path / "edit_plan.json"
    save_report(plan, plan_file)
    # Exercise round-trip persistence: the renderer consumes only the saved plan.
    output = tmp_path / "vertical.mp4"
    result = render_plan(json.loads(plan_file.read_text()), output)
    video = next(s for s in result["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"], video["avg_frame_rate"], video["codec_name"]) == (1080, 1920, "30/1", "h264")
    assert int(video["nb_read_frames"]) == 450
    assert abs(float(result["format"]["duration"]) - 15) < .06
    actual = decode_audio(output)
    expected = decode_audio(real_videos[0])[:15 * 8000]
    assert len(actual) >= len(expected) - 100
    count = min(len(expected), len(actual))
    assert np.corrcoef(expected[:count], actual[:count])[0, 1] > .95
    assert [digest(p) for p in real_videos] == original
    with pytest.raises(FileExistsError):
        render_plan(plan, output)


def test_changed_source_refused_before_render(real_videos, tmp_path):
    plan = build_plan([real_videos[0]], seconds=15)
    plan["sources"][0]["size_bytes"] += 1
    with pytest.raises(ValueError, match="変更"):
        render_plan(plan, tmp_path / "not-created.mp4")
    assert not (tmp_path / "not-created.mp4").exists()


def test_vfr_and_explicit_silent_render(tmp_path):
    source = tmp_path / "variable.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=60:d=20",
                    "-vf", "select=if(lt(t\\,10)\\,not(mod(n\\,2))\\,not(mod(n\\,3)))", "-fps_mode", "vfr",
                    "-c:v", "mpeg4", "-q:v", "3", "-threads", "2", str(source)], check=True)
    # Verify that the fixture really has different frame intervals.
    run = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=best_effort_timestamp_time", "-of", "json", str(source)], capture_output=True, text=True, check=True)
    times = [float(f["best_effort_timestamp_time"]) for f in json.loads(run.stdout)["frames"]]
    assert len(set(np.round(np.diff(times), 3))) >= 2
    plan = build_plan([source], seconds=15, allow_silent=True)
    # A single continuous segment isolates VFR conversion from shot selection.
    plan["segments"] = [{"timeline_in_frame": 0, "timeline_out_frame": 450, "source_id": "video-0", "source_in_frame": 0, "source_out_frame": 450, "speed": 1}]
    metadata = render_plan(plan, tmp_path / "silent-vertical.mp4")
    assert not any(s["codec_type"] == "audio" for s in metadata["streams"])
    assert int(metadata["streams"][0]["nb_read_frames"]) == 450
    assert abs(float(metadata["format"]["duration"]) - 15) < .04


def test_editor_cli_plan_only_and_bad_plan(real_videos, tmp_path):
    import sys
    command = [sys.executable, "-m", "lnzard.editor_cli"]
    plan = tmp_path / "edit_plan.json"
    output = tmp_path / "vertical.mp4"
    result = subprocess.run(command + ["create", str(real_videos[0]), "--seconds", "15", "--plan", str(plan), "--output", str(output), "--plan-only"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(plan.read_text())["schema_version"] == "lnzard.edit.v1"
    assert not output.exists()
    plan.write_text("[]")
    result = subprocess.run(command + ["render", "--plan", str(plan), "--output", str(output)], capture_output=True, text=True)
    assert result.returncode == 1
    assert "編集エラー" in result.stderr
    assert not output.exists()
