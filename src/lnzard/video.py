"""Read-only visual analysis. All persisted positions use a normalized 30 fps clock."""
import json
import math
from pathlib import Path
import subprocess

import cv2
import numpy as np
from scenedetect import ContentDetector, SceneManager, open_video

FPS = 30


def probe_media(filename, *, local_only=False):
    path = Path(filename).expanduser().resolve(strict=True)
    restriction = ["-protocol_whitelist", "file,pipe"] if local_only else []
    run = subprocess.run(["ffprobe", *restriction, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], capture_output=True, text=True, timeout=60, check=True)
    metadata = json.loads(run.stdout)
    streams = metadata.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    start = float(metadata.get("format", {}).get("start_time", 0))
    duration = float((video or {}).get("duration", metadata.get("format", {}).get("duration", 0)))
    if not math.isfinite(duration) or duration <= 0 or not math.isfinite(start):
        raise ValueError(f"メディアの長さ・開始時刻が不正です: {path}")
    audio_start = float((audio or {}).get("start_time", start))
    audio_duration = float((audio or {}).get("duration", metadata.get("format", {}).get("duration", 0)))
    if audio and (not math.isfinite(audio_start) or not math.isfinite(audio_duration) or audio_duration <= 0):
        raise ValueError(f"音声の長さ・開始時刻が不正です: {path}")
    return {"path": str(path), "duration_seconds": duration,
            "frames": int(math.floor(duration * FPS + 1e-6)),
            "video": bool(video), "audio": bool(audio),
            "audio_offset_seconds": max(0, audio_start - start),
            "audio_duration_seconds": audio_duration,
            "width": (video or {}).get("width"), "height": (video or {}).get("height"),
            "source_fps": (video or {}).get("avg_frame_rate"),
            "size_bytes": path.stat().st_size, "mtime_ns": path.stat().st_mtime_ns}


def analyze_video(media):
    path = media["path"]
    if not media["video"]:
        raise ValueError(f"映像がありません: {path}")
    warnings = []
    scene_starts = [0]
    try:
        video = open_video(path)
        manager = SceneManager()
        manager.add_detector(ContentDetector(threshold=27.0))
        manager.detect_scenes(video, frame_skip=2, show_progress=False)
        scene_starts += [round(start.get_seconds() * FPS) for start, _ in manager.get_scene_list()]
    except Exception as exc:
        # Failure is visible in the plan; metadata validation is not bypassed.
        warnings.append(f"シーン検出失敗。定間隔特徴で継続: {type(exc).__name__}: {exc}")
    samples = []
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            raise ValueError("OpenCVが動画を開けません")
        previous = None
        next_time = 0.0
        index = 0
        native_fps = cap.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(native_fps) or native_fps <= 0:
            raise ValueError("FPSを取得できません")
        last_time = -1.0
        while cap.grab():
            timestamp = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if not math.isfinite(timestamp) or timestamp < 0 or (index and timestamp <= last_time):
                timestamp = index / native_fps
            last_time = timestamp
            index += 1
            if timestamp + 1e-6 < next_time:
                continue
            okay, frame = cap.retrieve()
            if not okay:
                raise ValueError("フレーム読み込み失敗")
            gray = cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY)
            brightness = float(np.mean(gray)) / 255
            sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            motion = 0.0 if previous is None else float(np.mean(cv2.absdiff(gray, previous))) / 255
            lighting = 0.0 if previous is None else abs(brightness - float(np.mean(previous)) / 255)
            bad_exposure = float(np.mean((gray < 8) | (gray > 247)))
            quality = max(0.0, min(1.0, sharpness / 100)) * (1 - bad_exposure)
            score = max(0.0, min(1.0, 0.35 * min(motion * 8, 1) + 0.25 * min(lighting * 8, 1) + 0.4 * quality))
            samples.append({"frame": min(media["frames"] - 1, round(timestamp * FPS)),
                            "motion": motion, "brightness": brightness, "lighting_change": lighting,
                            "quality": quality, "score": score})
            previous = gray
            next_time = timestamp + 0.5
        if not samples:
            raise ValueError("映像フレームを取得できません")
    except Exception as exc:
        warnings.append(f"映像特徴解析失敗。通常のカットへフォールバック: {type(exc).__name__}: {exc}")
        samples = [{"frame": 0, "motion": 0.0, "brightness": 0.5, "lighting_change": 0.0, "quality": 0.0, "score": 0.0}]
    finally:
        cap.release()
    return {"scene_starts": sorted(set(scene_starts)), "samples": samples, "warnings": warnings}
