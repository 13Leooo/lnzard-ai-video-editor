import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest
import soundfile as sf

from lnzard.audio import AudioOptions, analyze_audio, save_report


@pytest.fixture
def music(tmp_path):
    sr = 22050
    y = np.zeros(sr * 24, dtype=np.float32)
    # Original synthetic 120 BPM pulses; no downloaded music.
    pulse = np.random.default_rng(42).normal(size=600) * np.exp(-np.arange(600) / 80)
    for t in np.arange(0.5, 24, 0.5):
        index = int(t * sr)
        y[index:index + len(pulse)] = pulse * 0.2
    path = tmp_path / "click.wav"
    sf.write(path, y, sr)
    return path


def test_bpm_beats_onsets_energy_and_json(music, tmp_path):
    report = analyze_audio(music)
    assert report["status"] == "ok"
    assert abs(report["bpm"] - 120) < 4
    beats = np.array(report["beats_seconds"])
    assert len(beats) >= 35
    # Most detected beats must align with the synthetic half-second pulse grid.
    assert np.mean(np.minimum(beats % .5, .5 - beats % .5) < .08) > .85
    assert len(report["onsets_seconds"]) >= 40
    assert len(report["energy"]) == 24
    assert all(0 <= row["score"] <= 1 for row in report["energy"])
    destination = tmp_path / "result.json"
    save_report(report, destination)
    assert json.loads(destination.read_text())["schema_version"] == "lnzard.audio.v1"
    with pytest.raises(FileExistsError):
        save_report(report, destination)


def test_windowed_analysis_time_order_and_bounded_reads(music, monkeypatch):
    original = sf.SoundFile.read
    reads = []
    def checked(self, frames=-1, *args, **kwargs):
        reads.append(frames)
        assert 0 < frames <= 14 * 22050
        return original(self, frames, *args, **kwargs)
    monkeypatch.setattr(sf.SoundFile, "read", checked)
    report = analyze_audio(music, AudioOptions(chunk_seconds=10))
    assert report["status"] == "ok"
    assert len(reads) == 3
    assert len(report["energy"]) == 24
    assert report["beats_seconds"] == sorted(set(report["beats_seconds"]))
    assert all(0 <= value < 24 for value in report["beats_seconds"])
    assert abs(report["bpm"] - 120) < 4


@pytest.mark.parametrize("extension", ["mp3", "mp4", "mov"])
def test_supported_media(music, tmp_path, extension):
    destination = tmp_path / ("input." + extension)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(music), str(destination)], check=True)
    report = analyze_audio(destination)
    assert report["status"] == "ok"
    assert abs(report["bpm"] - 120) < 4


def test_silence(tmp_path):
    path = tmp_path / "silence.wav"
    sf.write(path, np.zeros(22050 * 2), 22050)
    report = analyze_audio(path)
    assert report["status"] == "silent"
    assert report["bpm"] is None
    assert report["beats_seconds"] == []
    assert report["drops"] == []
    assert report["highlights"] == []


def test_video_without_audio(tmp_path):
    path = tmp_path / "silent-video.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10", "-t", "1", "-c:v", "mpeg4", str(path)], check=True)
    report = analyze_audio(path)
    assert report["status"] == "no_audio"
    assert report["bpm"] is None


def test_buildup_drop_and_highlight(tmp_path):
    sr = 22050
    seconds = np.arange(sr * 20) / sr
    amplitude = np.concatenate([np.full(4, .03), np.linspace(.04, .20, 6), np.full(2, .01), np.full(8, .6)])
    y = np.sin(2 * np.pi * 220 * seconds) * np.repeat(amplitude, sr)
    path = tmp_path / "energy.wav"
    sf.write(path, y, sr)
    report = analyze_audio(path)
    assert report["status"] == "ok"
    assert report["buildups"]
    assert any(abs(row["time_seconds"] - 12) <= 1 for row in report["drops"])
    assert any(row["start_seconds"] <= 13 < row["end_seconds"] for row in report["highlights"])


def test_broken_and_missing_media(tmp_path):
    path = tmp_path / "broken.wav"
    path.write_bytes(b"not audio")
    assert analyze_audio(path)["status"] == "error"
    assert analyze_audio(tmp_path / "missing.mp4")["status"] == "error"


def test_cli_silent_success_and_error_status(tmp_path):
    source = tmp_path / "silence.wav"
    sf.write(source, np.zeros(22050), 22050)
    output = tmp_path / "result.json"
    command = [sys.executable, "-m", "lnzard.audio_cli", str(source), "--output", str(output)]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(output.read_text())["status"] == "silent"
    output.unlink()
    source.write_bytes(b"invalid")
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1
    assert json.loads(output.read_text())["status"] == "error"


@pytest.mark.parametrize("value", [0, 9, 301, float("nan")])
def test_invalid_options(value):
    with pytest.raises(ValueError):
        AudioOptions(chunk_seconds=value).validate()


def test_video_audio_offset_and_original_unchanged(music, tmp_path):
    from lnzard.ingest import digest
    destination = tmp_path / "dj.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10", "-itsoffset", "2", "-i", str(music), "-map", "0:v:0", "-map", "1:a:0", "-t", "26", "-c:v", "mpeg4", "-c:a", "aac", str(destination)], check=True)
    original = digest(destination)
    report = analyze_audio(destination)
    assert report["status"] == "ok"
    assert 1.8 < report["analysis"]["audio_offset_seconds"] < 2.1
    assert report["energy"][0]["start_seconds"] == report["analysis"]["audio_offset_seconds"]
    assert report["beats_seconds"][0] >= report["analysis"]["audio_offset_seconds"]
    assert digest(destination) == original


def test_extraction_timeout_returns_error_and_cleans_temp(music, tmp_path, monkeypatch):
    import lnzard.audio as module
    original = module._command
    temporary_root = tmp_path / "temporary"
    temporary_root.mkdir()
    def timeout(args, seconds):
        if args[0] == "ffmpeg":
            raise subprocess.TimeoutExpired(args, seconds)
        return original(args, seconds)
    monkeypatch.setattr(module, "_command", timeout)
    report = analyze_audio(music, temp_dir=temporary_root)
    assert report["status"] == "error"
    assert not list(temporary_root.iterdir())
