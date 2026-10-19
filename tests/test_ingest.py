import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

import pytest
from lnzard.config import Config
from lnzard.ingest import Ingestor, digest, fingerprint


@pytest.fixture
def system(tmp_path):
    source = tmp_path / "drive"
    source.mkdir()
    config = Config(source, tmp_path / "local", tmp_path / "state", stable_seconds=2)
    now = [0.0]
    ingestor = Ingestor(config, clock=lambda: now[0])
    yield ingestor, now
    ingestor.close()


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "sample.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10", "-t", "1", "-c:v", "mpeg4", str(path)], check=True)
    return path


def copy_video(ingestor, video, name="DJ.MP4"):
    target = ingestor.config.source_dir / name
    shutil.copyfile(video, target)
    return target


def finish(ingestor, now):
    ingestor.scan()
    now[0] += 3
    ingestor.scan()


def test_real_video_copy_hash_history_and_original_preserved(system, video):
    ingestor, now = system
    source = copy_video(ingestor, video)
    ingestor.scan()
    assert not list(ingestor.config.destination_dir.glob("*.mp4"))
    now[0] = 3
    ingestor.scan()
    outputs = list(ingestor.config.destination_dir.glob("*.mp4"))
    assert len(outputs) == 1
    assert digest(outputs[0]) == digest(source)
    assert source.read_bytes() == video.read_bytes()
    assert ingestor.db.execute("SELECT status FROM attempts").fetchall() == [("completed",)]
    assert not list(ingestor.config.destination_dir.glob("*.part"))


def test_changing_file_waits(system, video):
    ingestor, now = system
    source = copy_video(ingestor, video)
    ingestor.scan()
    now[0] = 3
    source.write_bytes(source.read_bytes() + b"\0")
    ingestor.scan()
    assert ingestor.db.execute("SELECT count(*) FROM videos").fetchone()[0] == 0
    now[0] = 6
    ingestor.scan()
    assert ingestor.db.execute("SELECT count(*) FROM videos").fetchone()[0] == 1


def test_restart_and_renamed_duplicate(system, video):
    ingestor, now = system
    copy_video(ingestor, video)
    finish(ingestor, now)
    copy_video(ingestor, video, "renamed.MOV")
    other = Ingestor(ingestor.config, clock=lambda: now[0])
    try:
        finish(other, now)
        assert other.db.execute("SELECT count(*) FROM videos").fetchone()[0] == 1
        assert other.db.execute("SELECT count(*) FROM attempts WHERE status='duplicate'").fetchone()[0] == 2
    finally:
        other.close()


def test_corrupt_file_logged_and_can_retry(system, video):
    ingestor, now = system
    source = ingestor.config.source_dir / "broken.mov"
    source.write_bytes(b"incomplete")
    finish(ingestor, now)
    assert ingestor.db.execute("SELECT status FROM attempts").fetchone()[0] == "error"
    assert not list(ingestor.config.destination_dir.iterdir())
    shutil.copyfile(video, source)
    finish(ingestor, now)
    assert ingestor.db.execute("SELECT count(*) FROM videos").fetchone()[0] == 1


def test_source_mutates_during_copy(system, video, monkeypatch):
    ingestor, _ = system
    source = copy_video(ingestor, video)
    original = digest
    def mutating(path):
        if path.suffix == ".part":
            source.write_bytes(b"changed")
        return original(path)
    monkeypatch.setattr("lnzard.ingest.digest", mutating)
    assert not ingestor.ingest(source, fingerprint(source))
    assert not list(ingestor.config.destination_dir.iterdir())


def test_existing_destination_never_overwritten(system, video):
    ingestor, _ = system
    source = copy_video(ingestor, video)
    destination = ingestor.config.destination_dir / (digest(source) + ".mp4")
    destination.write_bytes(b"keep me")
    assert not ingestor.ingest(source, fingerprint(source))
    assert destination.read_bytes() == b"keep me"


def test_crash_after_publish_recovered(system, video):
    ingestor, now = system
    source = copy_video(ingestor, video)
    destination = ingestor.config.destination_dir / (digest(source) + ".mp4")
    shutil.copyfile(source, destination)
    finish(ingestor, now)
    assert ingestor.db.execute("SELECT count(*) FROM videos").fetchone()[0] == 1
    assert digest(source) == digest(destination)


def test_missing_destination_restored_on_restart(system, video):
    ingestor, now = system
    copy_video(ingestor, video)
    finish(ingestor, now)
    for path in ingestor.config.destination_dir.iterdir():
        path.unlink()
    other = Ingestor(ingestor.config, clock=lambda: now[0])
    try:
        finish(other, now)
        assert len(list(other.config.destination_dir.glob("*.mp4"))) == 1
    finally:
        other.close()


def test_nested_files_symlinks_and_other_extensions(system, video):
    ingestor, now = system
    nested = ingestor.config.source_dir / "nested"
    nested.mkdir()
    shutil.copyfile(video, nested / "clip.MOV")
    (nested / "linked.mp4").symlink_to(video)
    shutil.copyfile(video, nested / "clip.txt")
    finish(ingestor, now)
    assert ingestor.db.execute("SELECT count(*) FROM videos").fetchone()[0] == 1


def test_missing_source_can_appear_later(system, video):
    ingestor, now = system
    ingestor.config.source_dir.rmdir()
    ingestor.scan()
    ingestor.config.source_dir.mkdir()
    copy_video(ingestor, video)
    finish(ingestor, now)
    assert ingestor.db.execute("SELECT count(*) FROM videos").fetchone()[0] == 1


def test_probe_timeout_is_logged(system, video, monkeypatch):
    ingestor, _ = system
    source = copy_video(ingestor, video)
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("ffprobe", 1)
    monkeypatch.setattr(subprocess, "run", timeout)
    assert not ingestor.ingest(source, fingerprint(source))
    assert ingestor.db.execute("SELECT status FROM attempts").fetchone()[0] == "error"


@pytest.mark.parametrize("field,value", [("stable_seconds", 0), ("scan_interval", -1), ("probe_timeout", float("nan"))])
def test_invalid_intervals(tmp_path, field, value):
    kwargs = {field: value}
    with pytest.raises(ValueError):
        Config(tmp_path / "a", tmp_path / "b", tmp_path / "c", **kwargs).validate()


def test_overlapping_paths_rejected(tmp_path):
    with pytest.raises(ValueError):
        Config(tmp_path, tmp_path / "local", tmp_path / "state").validate()


def test_yaml_paths(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(f"source_dir: {tmp_path}/a\ndestination_dir: {tmp_path}/b\nstate_dir: {tmp_path}/c\n")
    assert Config.load(config).source_dir == tmp_path / "a"
