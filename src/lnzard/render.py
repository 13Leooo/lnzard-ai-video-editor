"""Render only from a validated frame plan. Source media is read-only."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .edit_plan import validate_plan
from .compatibility import effective_source
from .video import FPS
from .reuse_history import identify_source, publish_with_history


def _run(args, timeout=3600):
    with tempfile.TemporaryFile() as errors:
        result = subprocess.run(args, stdout=subprocess.DEVNULL, stderr=errors, timeout=timeout)
        if result.returncode:
            errors.seek(0)
            raise ValueError(errors.read(8192).decode(errors="replace") or "FFmpeg処理失敗")


def inspect_output(path):
    run = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format", "-of", "json", str(path)], capture_output=True, text=True, check=True, timeout=3600)
    return json.loads(run.stdout)


def _verify_source(source):
    info = Path(source["path"]).stat()
    if info.st_size != source["size_bytes"] or info.st_mtime_ns != source["mtime_ns"]:
        raise ValueError(f"編集計画作成後に素材が変更されています: {source['path']}")


def render_plan(plan, filename, *, history_db=None, record_history=True, work_dir=None):
    validate_plan(plan)
    output = Path(filename).expanduser().resolve()
    if output.suffix.lower() != ".mp4":
        raise ValueError("出力拡張子は.mp4にしてください")
    if output.exists():
        raise FileExistsError(f"既存ファイルは上書きしません: {output}")
    for source in plan["sources"]:
        _verify_source(source)
    if plan["audio"]:
        _verify_source(plan["audio"])
    history_db = history_db if history_db is not None else plan.get("smart_reuse", {}).get("history_db")
    if history_db and Path(history_db).expanduser().resolve() in {output, *[Path(s["path"]).resolve() for s in plan["sources"]], *([Path(plan["audio"]["path"]).resolve()] if plan.get("audio") else [])}:
        raise ValueError("使用履歴DBは素材・完成MP4と別のパスにしてください")
    protected_media = [effective_source(s) for s in plan["sources"] + ([plan["audio"]] if plan.get("audio") else [])]
    protected_paths = {Path(s["path"]).resolve() for s in protected_media}
    if history_db and Path(history_db).expanduser().resolve() in protected_paths:
        raise ValueError("互換素材と使用履歴DBは別のパスにしてください")
    if output in protected_paths:
        raise ValueError("互換素材を完成MP4で上書きできません")
    identities = [identify_source(s) for s in plan["sources"]] if history_db else []
    sources = {s["id"]: resolved for s, resolved in zip(plan["sources"], protected_media)}
    workspace = nullcontext(tempfile.mkdtemp(prefix="render-", dir=work_dir)) if work_dir is not None else tempfile.TemporaryDirectory(prefix=".lnzard-render-", dir=output.parent)
    with workspace as directory:
        root = Path(directory)
        files = []
        for i, cut in enumerate(plan["segments"]):
            clip = root / f"clip-{i:05d}.mp4"
            frames = cut["timeline_out_frame"] - cut["timeline_in_frame"]
            start = cut["source_in_frame"] / FPS
            _run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.9f}", "-i", sources[cut["source_id"]]["path"],
                  "-map", "0:v:0", "-vf", "setpts=PTS-STARTPTS,fps=30,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1",
                  "-frames:v", str(frames), "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
                  "-threads", "2", "-filter_threads", "1", str(clip)])
            # Refuse a short decode rather than silently shortening the timeline.
            metadata = inspect_output(clip)
            stream = next(s for s in metadata["streams"] if s["codec_type"] == "video")
            if int(stream["nb_read_frames"]) != frames:
                raise ValueError("素材のデコード結果が予定フレーム数より短いため中止しました")
            files.append(clip)
        manifest = root / "concat.txt"
        manifest.write_text("".join(f"file '{p.name}'\n" for p in files), encoding="utf-8")
        result = root / "result.mp4"
        frames = plan["output"]["duration_frames"]
        # Normalize concat timestamps to the integer 30fps frame grid. Segment
        # container durations are rounded differently across FFmpeg versions;
        # stream-copy alone can retain tiny gaps and a non-30 average rate.
        # Bound video before muxing so the audio can drain completely.
        joined = root / "joined.mp4"
        _run(["ffmpeg", "-nostdin", "-v", "error", "-f", "concat", "-safe", "1", "-i", str(manifest),
              "-map", "0:v:0", "-an", "-vf", "setpts=N/(30*TB)", "-r", "30", "-fps_mode", "cfr",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
              "-threads", "2", "-filter_threads", "1", "-frames:v", str(frames), str(joined)])
        args = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(joined)]
        if plan["audio"]:
            music = protected_media[-1]
            offset = music["audio_offset_seconds"]
            audio_in = plan["audio"]["source_in_frame"]
            args += ["-i", music["path"], "-filter_complex", f"[1:a:0]asetpts=PTS-STARTPTS+{offset:.9f}/TB,aresample=48000:async=1:first_pts=0,apad,atrim=start_sample={audio_in * 1600}:end_sample={(audio_in + frames) * 1600},asetpts=PTS-STARTPTS[a]",
                     "-map", "0:v:0", "-map", "[a]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-filter_complex_threads", "1"]
        else:
            args += ["-map", "0:v:0", "-an"]
        # Both inputs are already finite and exact: drain all audio and video.
        args += ["-c:v", "copy", "-movflags", "+faststart", str(result)]
        _run(args)
        metadata = validate_rendered_output(plan, result)
        for source in plan["sources"] + ([plan["audio"]] if plan["audio"] else []):
            _verify_source(source)
            effective_source(source)
        with result.open("rb") as handle:
            os.fsync(handle.fileno())
        if history_db and record_history:
            publish_with_history(plan, identities, result, output, history_db)
        else:
            os.link(result, output)
    return metadata


def validate_rendered_output(plan, filename):
    validate_plan(plan)
    frames = plan["output"]["duration_frames"]
    metadata = inspect_output(filename)
    video = next(s for s in metadata["streams"] if s["codec_type"] == "video")
    if (video["width"], video["height"], video["codec_name"], video["avg_frame_rate"], int(video["nb_read_frames"])) != (1080, 1920, "h264", "30/1", frames):
        actual = {key: video.get(key) for key in ("width", "height", "codec_name", "avg_frame_rate", "nb_read_frames")}
        raise ValueError(f"出力映像の形式・フレーム数が編集計画と一致しません: expected_frames={frames}, actual={actual}")
    audio = next((s for s in metadata["streams"] if s["codec_type"] == "audio"), None)
    if bool(audio) != bool(plan["audio"]):
        raise ValueError("出力の音声有無が編集計画と一致しません")
    if audio and abs(float(audio["duration"]) - frames / FPS) > .05:
        raise ValueError("出力音声の長さが編集計画と一致しません")
    return metadata
