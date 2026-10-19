import copy
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time
from collections import namedtuple

from fastapi.testclient import TestClient
import pytest

from lnzard.dashboard import create_app
from lnzard.ingest import digest
from lnzard.pipeline import Pipeline
from lnzard.pipeline_config import PipelineConfig
from lnzard.reuse_history import list_usage
from lnzard.transfers import publish_bundle, verified_copy


@pytest.fixture
def setup(tmp_path):
    drive = tmp_path / "Drive"
    for name in ("INBOX", "MUSIC", "OUTPUT", "FAILED"):
        (drive / name).mkdir(parents=True)
    cfg = PipelineConfig(drive, tmp_path / "local", stable_seconds=.1, scan_interval=.1, min_free_gb=0, seconds=15)
    return cfg


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    root = tmp_path_factory.mktemp("pipeline-media")
    silent, audio, bgm = root / "silent.mp4", root / "audio.mp4", root / "bgm.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x36:r=30:d=20", "-c:v", "mpeg4", "-threads", "2", str(silent)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(silent), "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=20", "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", str(audio)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=20", str(bgm)], check=True)
    return silent, audio, bgm


@pytest.fixture
def engine(setup):
    now = [0.0]
    engine = Pipeline(setup, clock=lambda: now[0])
    engine.acquire()
    yield engine, now
    engine.close()


def upload(engine, now, source):
    target = engine.config.inbox / source.name
    shutil.copyfile(source, target)
    engine.tick()
    assert engine.store.list() == []
    now[0] += 1
    engine.tick()
    return target


@pytest.mark.parametrize("kind", ["silent", "video_audio", "external_bgm"])
def test_real_end_to_end_safe_ingest_audio_edit_xml_transfer(engine, media, kind):
    service, now = engine
    source = media[0] if kind != "video_audio" else media[1]
    if kind == "external_bgm":
        shutil.copyfile(media[2], service.config.music / media[2].name)
        settings = service.store.settings()
        settings["bgm"] = media[2].name
        service.store.set_settings(settings)
    before = digest(source)
    inbox = upload(service, now, source)
    jobs = service.store.list()
    assert len(jobs) == 1
    job = jobs[0]
    assert job["status"] == "completed", job["error"]
    assert job["sync_status"] == "local_copy_complete_remote_unverified"
    assert digest(inbox) == digest(Path(job["local_path"])) == before
    folder = Path(job["output_path"])
    assert {p.name for p in folder.iterdir()} == {"final.mp4", "timeline.xml", "edit_plan.json", "audio-analysis.json", "manifest.json"}
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["remote_sync"] == "unverified"
    plan = json.loads((folder / "edit_plan.json").read_text())
    assert bool(plan["audio"]) == (kind != "silent")
    assert len(list_usage(service.config.history_db)) == len(plan["segments"])
    assert not (service.jobdir(job["id"]) / "tmp").exists()
    # A renamed identical upload creates no new auto job or duplicate history.
    shutil.copyfile(inbox, service.config.inbox / "renamed.MOV")
    service.tick()
    now[0] += 1
    service.tick()
    assert len(service.store.list()) == 1
    assert len(list_usage(service.config.history_db)) == len(plan["segments"])
    assert list(service.config.failed.iterdir()) == []
    if kind == "silent":
        app = create_app(service.config, start_worker=False)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            response = client.get(f"/api/jobs/{job['id']}/preview", headers={"Range": "bytes=0-127"})
            assert response.status_code == 206
            assert len(response.content) == 128
            assert response.headers["content-type"] == "video/mp4"


def test_xml_failure_restart_retry_preserves_plan_and_defers_history(engine, media, monkeypatch):
    import lnzard.pipeline as module
    service, now = engine
    export = module.export_xml
    def fail(*args, **kwargs):
        raise ValueError("simulated XML failure")
    monkeypatch.setattr(module, "export_xml", fail)
    source = upload(service, now, media[0])
    job = service.store.list()[0]
    assert job["status"] == "failed" and job["stage"] == "xml"
    directory = service.jobdir(job["id"])
    assert (directory / "final.mp4").exists() and (directory / "tmp").exists()
    assert list_usage(service.config.history_db) == []
    assert not (service.config.output / job["id"]).exists()
    assert all(p.suffix == ".json" for p in service.config.failed.iterdir())
    original_plan = (directory / "edit_plan.json").read_bytes()
    settings = service.store.settings()
    settings["seconds"] = 30
    service.store.set_settings(settings)
    monkeypatch.setattr(module, "export_xml", export)
    def must_not_render(*args, **kwargs):
        raise AssertionError("completed local MP4 must not be rendered again")
    monkeypatch.setattr(module, "render_plan", must_not_render)
    # Simulate termination during an active stage. Only the next lock owner recovers.
    service.store.change(job["id"], status="editing")
    service.close()
    recovered = Pipeline(service.config, clock=lambda: now[0])
    recovered.acquire()
    publisher = module.publish_bundle
    def failed_transfer(*args, **kwargs):
        raise OSError("simulated Drive copy failure")
    monkeypatch.setattr(module, "publish_bundle", failed_transfer)
    try:
        assert recovered.store.get(job["id"])["status"] == "waiting"
        recovered.tick()
        failed = recovered.store.get(job["id"])
        assert failed["status"] == "failed" and failed["stage"] == "exporting"
        assert list_usage(service.config.history_db) == []
        assert (directory / "timeline.xml").exists() and (directory / "tmp").exists()
        monkeypatch.setattr(module, "publish_bundle", publisher)
        recovered.store.retry(job["id"])
        recovered.tick()
        done = recovered.store.get(job["id"])
        assert done["status"] == "completed", done["error"]
        assert (directory / "edit_plan.json").read_bytes() == original_plan
        assert len(list_usage(service.config.history_db)) > 0
        assert source.exists()
        count = len(list_usage(service.config.history_db))
        # Simulate a crash after the reuse commit but before the job-status commit.
        recovered.store.change(job["id"], status="finalizing", output=done["output_path"])
        recovered.close()
        recovered.acquire()
        recovered.tick()
        assert recovered.store.get(job["id"])["status"] == "completed"
        assert len(list_usage(service.config.history_db)) == count
    finally:
        recovered.close()


def test_corrupt_unsupported_missing_bgm_and_space(engine, media, monkeypatch):
    service, now = engine
    corrupt = service.config.inbox / "broken.mp4"
    corrupt.write_bytes(b"incomplete media")
    unsupported = service.config.inbox / "camera.avi"
    unsupported.write_bytes(b"unsupported type")
    service.tick()
    now[0] += 1
    service.tick()
    jobs = service.store.list()
    assert len(jobs) == 2 and all(j["status"] == "failed" for j in jobs)
    assert list_usage(service.config.history_db) == []
    assert list(service.config.jobs.rglob("*.part")), "failed ingest temporary bytes must be retained"
    settings = service.store.settings()
    settings["bgm"] = "missing.wav"
    service.store.set_settings(settings)
    video = service.config.inbox / "valid.mp4"
    shutil.copyfile(media[0], video)
    service.tick()
    now[0] += 1
    service.tick()
    job = next(j for j in service.store.list() if j["source_path"] == str(video))
    assert job["status"] == "failed" and "BGM" in job["error"]
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage(1, 1, 0))
    another = service.config.inbox / "space.mp4"
    shutil.copyfile(media[1], another)
    service.tick()
    now[0] += 1
    service.tick()
    job = next(j for j in service.store.list() if j["source_path"] == str(another))
    assert job["status"] == "failed" and "容量不足" in job["error"]
    assert another.exists() and corrupt.exists() and unsupported.exists()


def test_lock_prevents_duplicate_worker_and_premature_recovery(setup):
    first, second = Pipeline(setup), Pipeline(setup)
    first.acquire()
    job = first.store.enqueue("a" * 64, "source")
    first.store.change(job["id"], status="editing")
    try:
        with pytest.raises(ValueError, match="既に起動"):
            second.acquire()
        assert first.store.get(job["id"])["status"] == "editing"
    finally:
        first.close()
        second.close()


def test_transfer_partial_recovery_no_clobber(tmp_path, monkeypatch):
    import lnzard.transfers as module
    output = tmp_path / "output"
    output.mkdir()
    a, b = tmp_path / "a.mp4", tmp_path / "b.xml"
    a.write_bytes(b"media")
    b.write_bytes(b"<xml/>")
    original = module.verified_copy
    def fail_second(source, target, **kwargs):
        if Path(source) == b:
            raise OSError("Drive local transfer failed")
        return original(source, target, **kwargs)
    monkeypatch.setattr(module, "verified_copy", fail_second)
    with pytest.raises(OSError):
        publish_bundle(output, "job", {"final.mp4": a, "timeline.xml": b})
    assert not (output / "job").exists()
    assert list((output / ".lnzard-staging").iterdir())
    monkeypatch.setattr(module, "verified_copy", original)
    folder = publish_bundle(output, "job", {"final.mp4": a, "timeline.xml": b})
    assert publish_bundle(output, "job", {"final.mp4": a, "timeline.xml": b}) == folder
    (folder / "final.mp4").write_bytes(b"do not overwrite")
    with pytest.raises(ValueError):
        publish_bundle(output, "job", {"final.mp4": a, "timeline.xml": b})
    assert (folder / "final.mp4").read_bytes() == b"do not overwrite"


def test_api_settings_jobs_csrf_origin_host_preview_and_rescan(setup, tmp_path):
    app = create_app(setup, start_worker=False)
    engine = app.state.pipeline
    with TestClient(app, base_url="http://127.0.0.1") as client:
        page = client.get("/")
        assert page.status_code == 200 and 'id="settings"' in page.text
        assert client.get("/static/app.js").status_code == 200
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert client.get("/api/jobs", headers={"Host": "evil.example"}).status_code == 400
        assert client.post("/api/rescan").status_code == 403
        token = client.get("/api/session").json()["csrf_token"]
        headers = {"X-LNzard-Token": token}
        assert client.post("/api/rescan", headers={**headers, "Origin": "https://evil.example"}).status_code == 403
        assert client.post("/api/rescan", headers=headers).json()["scheduled"]
        settings = client.get("/api/settings").json()
        settings.update(seconds=45, reuse_mode="allow_reuse")
        assert client.put("/api/settings", headers=headers, json=settings).status_code == 200
        settings["bgm"] = "../secret.wav"
        assert client.put("/api/settings", headers=headers, json=settings).status_code == 409
        settings.update(bgm=None, seconds=12)
        assert client.put("/api/settings", headers=headers, json=settings).status_code == 422
        job = engine.store.enqueue("b" * 64, "file.mp4", setup.vault / "file.mp4")
        assert client.get("/api/jobs").json()[0]["id"] == job["id"]
        assert client.get("/api/jobs/unknown").status_code == 404
        assert client.get(f"/api/jobs/{job['id']}/preview").status_code == 404
        engine.store.change(job["id"], status="failed", error="test failure")
        assert client.get(f"/api/jobs/{job['id']}").json()["job"]["error"] == "test failure"
        assert client.post(f"/api/jobs/{job['id']}/retry", headers=headers).status_code == 200
        assert client.post(f"/api/jobs/{job['id']}/retry", headers=headers).status_code == 409
        engine.store.change(job["id"], status="completed")
        new = client.post(f"/api/jobs/{job['id']}/reedit", headers=headers)
        assert new.status_code == 200 and new.json()["settings"]["seconds"] == 45
        assert client.get("/api/status").json()["storage"]["local"]["free_bytes"] > 0
        if sys.platform != "darwin":
            assert client.post("/api/open-output", headers=headers).status_code == 409
        preview = engine.jobdir(job["id"]) / "final.mp4"
        preview.symlink_to(tmp_path / "private.mp4")
        assert client.get(f"/api/jobs/{job['id']}/preview").status_code == 404


def test_watchdog_worker_detects_new_input(setup, media, monkeypatch):
    service = Pipeline(setup)
    # Keep this watcher test focused on detection/ingestion rather than encoding.
    monkeypatch.setattr(service, "process", lambda job: service.store.change(job["id"], status="completed"))
    service.start()
    try:
        shutil.copyfile(media[0], setup.inbox / "upload.mp4")
        deadline = time.monotonic() + 20
        while not any(j["status"] == "completed" for j in service.store.list()):
            assert time.monotonic() < deadline, service.last_error
            time.sleep(.05)
        assert len(service.store.list()) == 1
    finally:
        service.stop()
        assert not service.thread.is_alive()


def test_launchd_pipeline_and_config_preflight(setup, tmp_path):
    config = tmp_path / "pipeline.yaml"
    config.write_text(f"drive_root: {setup.drive_root}\nlocal_root: {setup.local_root}\nmin_free_gb: 0\n")
    plist = tmp_path / "pipeline.plist"
    subprocess.run([sys.executable, "scripts/install_launchd.py", "--service", "pipeline", "--config", str(config), "--output", str(plist)], check=True)
    with plist.open("rb") as handle:
        data = plistlib.load(handle)
    assert data["Label"] == "com.lnzard.pipeline"
    assert data["ProgramArguments"][0].endswith("lnzard-pipeline")
    assert data["RunAtLoad"] and data["KeepAlive"]
    assert data["StandardErrorPath"].endswith("launchd.err.log")
    result = subprocess.run([sys.executable, "-m", "lnzard.pipeline_cli", "--config", str(config), "--check"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    with pytest.raises(ValueError):
        PipelineConfig(setup.drive_root, setup.drive_root / "unsafe").validate()


def test_ffmpeg_failure_then_manual_retry(engine, media, monkeypatch):
    import lnzard.pipeline as module
    service, now = engine
    renderer = module.render_plan
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "ffmpeg")
    monkeypatch.setattr(module, "render_plan", fail)
    source = upload(service, now, media[0])
    job = service.store.list()[0]
    assert job["status"] == "failed" and job["stage"] == "editing"
    assert list_usage(service.config.history_db) == []
    directory = service.jobdir(job["id"])
    plan = (directory / "edit_plan.json").read_bytes()
    assert (directory / "tmp").exists() and source.exists()
    monkeypatch.setattr(module, "render_plan", renderer)
    service.store.retry(job["id"])
    service.tick()
    assert service.store.get(job["id"])["status"] == "completed"
    assert (directory / "edit_plan.json").read_bytes() == plan


def test_bundle_rejects_modified_source_and_symlink_config(setup, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    setup.local_root.mkdir()
    (setup.local_root / "jobs").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="リンク"):
        setup.prepare()
    source = tmp_path / "source.wav"
    source.write_bytes(b"new upload")
    with pytest.raises(ValueError, match="入力が変更"):
        verified_copy(source, tmp_path / "target.wav", expected_sha="0" * 64)
    assert not (tmp_path / "target.wav").exists()


def test_audio_extraction_capacity_checked_before_analysis(engine, media, monkeypatch):
    import lnzard.pipeline as module
    service, now = engine
    monkeypatch.setattr(module, "probe_media", lambda source: {"audio_duration_seconds": 1_000_000_000})
    source = upload(service, now, media[1])
    job = service.store.list()[0]
    assert job["status"] == "failed" and "容量不足" in job["error"]
    assert not (service.jobdir(job["id"]) / "audio-analysis.json").exists()
    assert source.exists() and list_usage(service.config.history_db) == []
