"""Bounded-window music estimates, never ground-truth musical annotations."""
from dataclasses import asdict, dataclass
from contextlib import nullcontext
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

import librosa
import numpy as np
import soundfile as sf


@dataclass(frozen=True)
class AudioOptions:
    chunk_seconds: float = 30
    timeout_seconds: float = 3600
    sample_rate: int = 22050

    def validate(self):
        if not math.isfinite(self.chunk_seconds) or not 10 <= self.chunk_seconds <= 300:
            raise ValueError("chunk_secondsは10〜300秒にしてください")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_secondsは正の有限数にしてください")
        if self.sample_rate != 22050:
            raise ValueError("現在の解析サンプルレートは22050 Hz固定です")


def _command(args, timeout):
    # Keep FFmpeg diagnostics out of RAM, even for a malformed long input.
    with tempfile.TemporaryFile() as errors:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=errors, timeout=timeout)
        if result.returncode:
            errors.seek(0)
            raise ValueError(errors.read(4096).decode(errors='replace') or "メディア処理に失敗しました")
        return result.stdout


def analyze_audio(filename, options=None, *, ffmpeg="ffmpeg", ffprobe="ffprobe", temp_dir=None, work_dir=None):
    options = options or AudioOptions()
    options.validate()
    source = Path(filename).expanduser().resolve()
    if source.suffix.lower() not in {".mp4", ".mov", ".wav", ".mp3"}:
        raise ValueError("入力はMP4・MOV・WAV・MP3にしてください")
    report = {
        "schema_version": "lnzard.audio.v1", "source": str(source),
        "status": "error", "duration_seconds": 0.0,
        "bpm": None, "beats_seconds": [], "onsets_seconds": [],
        "energy": [], "highlights": [], "buildups": [], "drops": [],
        "analysis": {"options": asdict(options), "librosa_version": librosa.__version__,
                     "time_origin": "source_start_seconds", "audio_stream": 0,
                     "method": "overlapping-window beat tracking; median window tempo; 1-second RMS scoring"},
        "warnings": ["BPM・ビート・ビルドアップ・ドロップは推定です。半分/倍のBPMや区間境界のずれが生じます。"],
    }
    try:
        metadata = json.loads(_command([ffprobe, "-v", "error", "-show_entries", "stream=codec_type,start_time:format=start_time", "-of", "json", str(source)], options.timeout_seconds))
        audio_streams = [s for s in metadata.get("streams", []) if s.get("codec_type") == "audio"]
        if not audio_streams:
            report["status"] = "no_audio"
            report["warnings"].append("音声ストリームがありません")
            return report
        # FFmpeg normalizes extraction to audio start; retain its source timeline offset.
        start = audio_streams[0].get("start_time", "0")
        container_start = metadata.get("format", {}).get("start_time", "0")
        offset = max(0.0, float(start) - float(container_start))
        if not math.isfinite(offset):
            raise ValueError("音声の開始時刻が不正です")
        report["analysis"]["audio_offset_seconds"] = offset
        workspace = nullcontext(tempfile.mkdtemp(prefix="audio-", dir=work_dir)) if work_dir is not None else tempfile.TemporaryDirectory(prefix="lnzard-audio-", dir=temp_dir)
        with workspace as directory:
            wav = Path(directory) / "audio.wav"
            _command([ffmpeg, "-nostdin", "-v", "error", "-i", str(source), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(options.sample_rate), "-c:a", "pcm_s16le", "-rf64", "auto", str(wav)], options.timeout_seconds)
            _analyze_wav(wav, options, offset, report)
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        report["error"] = str(exc)
        report["status"] = "error"
    return report


def _analyze_wav(wav, options, offset, report):
    sr = options.sample_rate
    tempos, beats, onsets, energy = [], [], [], []
    hop = 512
    with sf.SoundFile(wav) as audio:
        duration = len(audio) / sr
        report["duration_seconds"] = duration
        if not duration:
            report["status"] = "silent"
            return
        chunk = int(options.chunk_seconds * sr)
        overlap = 2 * sr
        peak = 0.0
        for base in range(0, len(audio), chunk):
            left = max(0, base - overlap)
            right = min(len(audio), base + chunk + overlap)
            audio.seek(left)
            y = audio.read(right - left, dtype="float32")
            peak = max(peak, float(np.max(np.abs(y))))
            owned_end = min(len(audio), base + chunk)
            core = y[base - left:owned_end - left]
            # One-second bins stored in source time; partial final bins are retained.
            for position in range(0, len(core), sr):
                section = core[position:position + sr]
                rms = float(np.sqrt(np.mean(section * section)))
                energy.append({"start_seconds": offset + (base + position) / sr,
                               "end_seconds": offset + min(base + position + sr, owned_end) / sr,
                               "rms": rms})
            if float(np.max(np.abs(core))) < 1e-5:
                continue
            envelope = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
            onset_frames = librosa.onset.onset_detect(onset_envelope=envelope, sr=sr, hop_length=hop)
            tempo, beat_frames = librosa.beat.beat_track(onset_envelope=envelope, sr=sr, hop_length=hop, trim=False)
            for frames, target in ((onset_frames, onsets), (beat_frames, beats)):
                for t in librosa.frames_to_time(frames, sr=sr, hop_length=hop):
                    sample = left + float(t) * sr
                    if base <= sample < owned_end:
                        target.append(offset + sample / sr)
            value = float(np.asarray(tempo).reshape(-1)[0])
            if len(beat_frames) >= 3 and value > 0:
                tempos.append(value)
    report["status"] = "silent" if peak < 1e-5 else "ok"
    report["bpm"] = round(float(np.median(tempos)), 3) if tempos else None
    # Suppress near-identical detections at overlapping window seams.
    for name, values in (("beats_seconds", beats), ("onsets_seconds", onsets)):
        kept = []
        for value in sorted(values):
            if not kept or value - kept[-1] >= 0.08:
                kept.append(round(value, 6))
        report[name] = kept
    report["energy"] = energy
    _score(report)
    if report["bpm"] is None and report["status"] == "ok":
        report["warnings"].append("安定したテンポを推定できませんでした")


def _score(report):
    energy = report["energy"]
    if not energy:
        return
    if report["status"] == "silent":
        for row in energy:
            row["score"] = 0.0
        return
    rms = np.array([row["rms"] for row in energy])
    scale = float(np.percentile(rms, 95))
    onset_values = np.array(report["onsets_seconds"])
    scores = []
    for row in energy:
        count = int(np.searchsorted(onset_values, row["end_seconds"]) - np.searchsorted(onset_values, row["start_seconds"]))
        score = min(1.0, 0.8 * row["rms"] / max(scale, 1e-8) + 0.2 * min(count / 4, 1))
        row["score"] = round(score, 6)
        scores.append(score)
    start = None
    for i in range(len(scores) + 1):
        high = i < len(scores) and scores[i] >= 0.7
        if high and start is None:
            start = i
        if not high and start is not None:
            report["highlights"].append({"start_seconds": energy[start]["start_seconds"], "end_seconds": energy[i - 1]["end_seconds"], "score": round(float(np.mean(scores[start:i])), 6)})
            start = None
    last_drop = -10
    for i in range(4, len(rms) - 1):
        before = rms[i - 4:i]
        after = float(np.mean(rms[i:i + 2]))
        if after > max(float(np.mean(before)) * 1.6, scale * 0.5) and i - last_drop >= 4:
            report["drops"].append({"time_seconds": energy[i]["start_seconds"], "score": round(min(1.0, (after - float(np.mean(before))) / max(scale, 1e-8)), 6)})
            last_drop = i
        slope = float(np.polyfit(np.arange(4), before, 1)[0])
        if slope > scale * 0.025 and before[-1] > before[0] * 1.3:
            candidate = {"start_seconds": energy[i - 4]["start_seconds"], "end_seconds": energy[i - 1]["end_seconds"], "score": round(min(1.0, slope / max(scale * 0.15, 1e-8)), 6)}
            if report["buildups"] and candidate["start_seconds"] < report["buildups"][-1]["end_seconds"]:
                report["buildups"][-1]["end_seconds"] = candidate["end_seconds"]
                report["buildups"][-1]["score"] = max(candidate["score"], report["buildups"][-1]["score"])
            else:
                report["buildups"].append(candidate)


def save_report(report, filename):
    """Atomic publication without overwriting an existing analysis or source."""
    destination = Path(filename).expanduser().resolve()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent, prefix=".audio-", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
