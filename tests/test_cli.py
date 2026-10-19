import os
from pathlib import Path
import plistlib
import signal
import sqlite3
import subprocess
import sys
import time


def test_service_start_watch_copy_lock_and_shutdown(tmp_path):
    source = tmp_path / "drive"
    source.mkdir()
    config = tmp_path / "config.yaml"
    config.write_text(f"source_dir: {source}\ndestination_dir: {tmp_path}/local\nstate_dir: {tmp_path}/state\nstable_seconds: 0.1\nscan_interval: 0.1\n")
    command = [sys.executable, "-m", "lnzard.cli", "--config", str(config)]
    environment = dict(os.environ, PYTHONPATH=str(Path("src").resolve()))
    with (tmp_path / "process.log").open("w") as logs:
        process = subprocess.Popen(command, env=environment, stdout=logs, stderr=logs)
        try:
            deadline = time.monotonic() + 10
            database = tmp_path / "state/ingest.sqlite3"
            while True:
                assert process.poll() is None
                # SQLite creates the file before schema initialization finishes.
                # A read-only schema query avoids creating it from this test.
                if database.exists():
                    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
                        ready = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='videos'").fetchone()
                    if ready:
                        break
                assert time.monotonic() < deadline
                time.sleep(0.05)
            second = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=10)
            assert second.returncode == 1
            assert "既に起動" in second.stderr
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10", "-t", "1", "-c:v", "mpeg4", str(source / "new.mp4")], check=True)
            deadline = time.monotonic() + 15
            while True:
                with sqlite3.connect(tmp_path / "state/ingest.sqlite3") as db:
                    count = db.execute("SELECT count(*) FROM videos").fetchone()[0]
                if count:
                    break
                assert process.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert (source / "new.mp4").is_file()
            process.send_signal(signal.SIGTERM)
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
    assert "completed" in (tmp_path / "state/ingest.log").read_text()


def test_launchd_generation(tmp_path):
    config = tmp_path / "config with spaces.yaml"
    config.write_text("{}")
    output = tmp_path / "agent.plist"
    command = [sys.executable, "scripts/install_launchd.py", "--config", str(config), "--output", str(output)]
    subprocess.run(command, check=True)
    with output.open("rb") as handle:
        data = plistlib.load(handle)
    assert data["ProgramArguments"][2] == str(config)
    assert data["KeepAlive"] is True
    assert data["RunAtLoad"] is True
    assert subprocess.run(command, capture_output=True).returncode != 0
