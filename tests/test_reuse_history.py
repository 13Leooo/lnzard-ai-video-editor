import copy
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from lnzard.edit_plan import build_plan
from lnzard.reuse_history import (
    history_snapshot, identify_source, list_usage, merge_intervals,
    overlap_ratio, publish_with_history, reset_history,
)


@pytest.fixture
def scene(tmp_path, monkeypatch):
    import lnzard.edit_plan as module
    source = tmp_path / "original.mp4"
    source.write_bytes(b"synthetic unit-test media identity")
    scores = {0: .8, 450: .6}
    def probe(path):
        path = Path(path).resolve()
        info = path.stat()
        return {"path": str(path), "frames": 900, "duration_seconds": 30,
                "video": True, "audio": False, "audio_offset_seconds": 0, "audio_duration_seconds": 0,
                "width": 160, "height": 90, "source_fps": "30/1", "size_bytes": info.st_size, "mtime_ns": info.st_mtime_ns}
    def visual(media):
        return {"scene_starts": [0, 450], "samples": [{"frame": f, "score": score, "quality": score, "motion": 0, "lighting_change": 0} for f, score in scores.items()], "warnings": []}
    monkeypatch.setattr(module, "probe_media", probe)
    monkeypatch.setattr(module, "analyze_video", visual)
    return source, tmp_path / "history.sqlite3", scores


def make_plan(scene, **kwargs):
    source, db, _ = scene
    return build_plan([source], seconds=kwargs.pop("seconds", 15), allow_silent=True, history_db=db, **kwargs)


def record_unit_fixture(plan, db, tmp_path, name):
    # Exercise the transaction boundary with a staged artifact. Real codec/output
    # validation is separately tested through render_plan below and in Phase 3.
    staged = tmp_path / f"{name}.staged"
    staged.write_bytes(b"validated MP4 boundary stand-in")
    identities = [identify_source(s) for s in plan["sources"]]
    publish_with_history(plan, identities, staged, tmp_path / f"{name}.mp4", db)
    return identities


def seed_first_half(scene, tmp_path):
    plan = make_plan(scene)
    plan["segments"] = [{"timeline_in_frame": 0, "timeline_out_frame": 450, "source_id": "video-0", "source_in_frame": 0, "source_out_frame": 450, "speed": 1}]
    record_unit_fixture(plan, scene[1], tmp_path, "first-half")
    return plan


def test_first_plan_is_unused_and_planning_does_not_record(scene):
    plan = make_plan(scene)
    assert plan["smart_reuse"]["mode"] == "prefer_unused"
    assert plan["segments"][0]["source_in_frame"] == 0
    assert all(s["history_overlap_ratio"] == 0 for s in plan["segments"])
    assert not scene[1].exists()


def test_second_edit_prefers_different_unused_scene(scene, tmp_path):
    seed_first_half(scene, tmp_path)
    plan = make_plan(scene)
    assert plan["segments"][0]["source_in_frame"] == 450
    assert plan["segments"][0]["history_overlap_ratio"] == 0


@pytest.mark.parametrize("mode,expected", [("prefer_unused", 450), ("allow_reuse", 0), ("ignore_history", 0)])
def test_modes_balance_quality_and_history(scene, tmp_path, mode, expected):
    seed_first_half(scene, tmp_path)
    plan = make_plan(scene, reuse_mode=mode)
    assert plan["segments"][0]["source_in_frame"] == expected


def test_low_quality_unused_not_forced(scene, tmp_path):
    seed_first_half(scene, tmp_path)
    scene[2][0] = .95
    scene[2][450] = .02
    plan = make_plan(scene)
    assert plan["segments"][0]["source_in_frame"] == 0
    assert plan["segments"][0]["history_overlap_ratio"] == 1


def test_all_used_still_edits(scene, tmp_path):
    full = make_plan(scene, seconds=30)
    record_unit_fixture(full, scene[1], tmp_path, "full")
    plan = make_plan(scene)
    assert all(s["history_overlap_ratio"] == 1 for s in plan["segments"])
    assert plan["output"]["duration_frames"] == 450


def test_alias_same_content_idempotent_registration(scene, tmp_path):
    plan = seed_first_half(scene, tmp_path)
    alias = tmp_path / "renamed.mov"
    shutil.copyfile(scene[0], alias)
    renamed = copy.deepcopy(plan)
    source = renamed["sources"][0]
    source.update(path=str(alias), size_bytes=alias.stat().st_size, mtime_ns=alias.stat().st_mtime_ns)
    record_unit_fixture(renamed, scene[1], tmp_path, "renamed-output")
    record_unit_fixture(plan, scene[1], tmp_path, "rerender")
    with sqlite3.connect(scene[1]) as db:
        assert db.execute("SELECT count(*) FROM materials").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM aliases").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM renders").fetchone()[0] == 1
    assert len(list_usage(scene[1])) == 1
    alias_plan = build_plan([alias], seconds=15, allow_silent=True, history_db=scene[1])
    assert alias_plan["segments"][0]["source_in_frame"] == 450
    with pytest.raises(ValueError, match="同じ内容"):
        build_plan([scene[0], alias], seconds=15, allow_silent=True, history_db=scene[1])


def test_overlap_union_not_double_counted():
    ranges = [(0, 20), (10, 30), (10, 20), (30, 40)]
    assert merge_intervals(ranges) == [(0, 40)]
    assert overlap_ratio(20, 60, ranges) == .5
    assert overlap_ratio(40, 60, ranges) == 0
    assert overlap_ratio(5, 15, ranges) == 1


@pytest.mark.parametrize("start,end", [(-1, 3), (5, 5), (5, 4), (0.5, 4), (False, 4)])
def test_invalid_frame_ranges(start, end):
    with pytest.raises(ValueError):
        overlap_ratio(start, end, [])


def test_sql_insert_error_rolls_back(scene, tmp_path, monkeypatch):
    import lnzard.reuse_history as module
    plan = make_plan(scene)
    original = module._insert_usage
    def fail(*args):
        original(*args)
        raise sqlite3.OperationalError("simulated disk error")
    monkeypatch.setattr(module, "_insert_usage", fail)
    with pytest.raises(sqlite3.Error):
        record_unit_fixture(plan, scene[1], tmp_path, "failed")
    assert list_usage(scene[1]) == []
    assert not (tmp_path / "failed.mp4").exists()
    with sqlite3.connect(scene[1]) as db:
        assert db.execute("SELECT count(*) FROM materials").fetchone()[0] == 0


def test_commit_failure_removes_only_our_new_output(scene, tmp_path, monkeypatch):
    import lnzard.reuse_history as module
    plan = make_plan(scene)
    original = module._write
    class BrokenCommit:
        def __init__(self, db):
            self.db = db
        def __getattr__(self, key):
            return getattr(self.db, key)
        def commit(self):
            raise sqlite3.OperationalError("simulated commit failure")
    monkeypatch.setattr(module, "_write", lambda path: BrokenCommit(original(path)))
    with pytest.raises(sqlite3.Error):
        record_unit_fixture(plan, scene[1], tmp_path, "not-published")
    assert not (tmp_path / "not-published.mp4").exists()
    assert list_usage(scene[1]) == []
    assert scene[0].exists()


def test_existing_output_preserved_and_transaction_rolled_back(scene, tmp_path):
    plan = make_plan(scene)
    (tmp_path / "collision.mp4").write_bytes(b"existing user output")
    with pytest.raises(FileExistsError):
        record_unit_fixture(plan, scene[1], tmp_path, "collision")
    assert (tmp_path / "collision.mp4").read_bytes() == b"existing user output"
    assert list_usage(scene[1]) == []


def test_reset_requires_confirmation_and_does_not_delete_media(scene, tmp_path):
    plan = seed_first_half(scene, tmp_path)
    with pytest.raises(ValueError, match="RESET"):
        reset_history(scene[1], confirmation=None)
    assert len(list_usage(scene[1])) == 1
    sha = plan["sources"][0]["sha256"]
    assert reset_history(scene[1], confirmation="RESET", sha256=sha) == 1
    assert history_snapshot(scene[1]) == {}
    assert scene[0].exists() and (tmp_path / "first-half.mp4").exists()
    assert make_plan(scene)["segments"][0]["source_in_frame"] == 0


def test_history_cli_list_overlap_and_explicit_reset(scene, tmp_path):
    seed_first_half(scene, tmp_path)
    base = [sys.executable, "-m", "lnzard.history_cli", "--db", str(scene[1])]
    run = subprocess.run(base + ["list", "--json"], capture_output=True, text=True, check=True)
    assert len(json.loads(run.stdout)) == 1
    run = subprocess.run(base + ["overlap", str(scene[0]), "--in-frame", "300", "--out-frame", "600"], capture_output=True, text=True, check=True)
    assert json.loads(run.stdout)["overlap_ratio"] == .5
    assert subprocess.run(base + ["reset"], input="", capture_output=True, text=True).returncode == 1
    assert list_usage(scene[1])
    subprocess.run(base + ["reset", "--confirm", "RESET"], capture_output=True, text=True, check=True)
    assert list_usage(scene[1]) == []


def test_wrong_database_and_changed_content_refused(scene, tmp_path):
    foreign = tmp_path / "phase1.sqlite3"
    with sqlite3.connect(foreign) as db:
        db.execute("CREATE TABLE original (id INTEGER)")
    with pytest.raises(ValueError, match="専用DB"):
        build_plan([scene[0]], seconds=15, allow_silent=True, history_db=foreign)
    plan = make_plan(scene)
    scene[0].write_bytes(b"different content")
    with pytest.raises(ValueError, match="変更|SHA256"):
        identify_source(plan["sources"][0])


def test_real_render_success_then_failure_preserves_history(tmp_path, monkeypatch):
    from lnzard.render import render_plan
    import lnzard.render as module
    source = tmp_path / "synthetic.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x36:r=30:d=32", "-c:v", "mpeg4", "-threads", "2", str(source)], check=True)
    db = tmp_path / "real-history.sqlite3"
    plan = build_plan([source], seconds=15, allow_silent=True, history_db=db)
    assert list_usage(db) == []
    metadata = render_plan(plan, tmp_path / "complete.mp4")
    assert int(metadata["streams"][0]["nb_read_frames"]) == 450
    rows = list_usage(db)
    assert len(rows) == len(plan["segments"])
    for row, cut in zip(sorted(rows, key=lambda r: r["segment_index"]), plan["segments"]):
        assert (row["source_in_frame"], row["source_out_frame"]) == (cut["source_in_frame"], cut["source_out_frame"])
    next_plan = build_plan([source], seconds=15, allow_silent=True, history_db=db)
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, "ffmpeg")
    monkeypatch.setattr(module, "_run", fail)
    with pytest.raises(subprocess.SubprocessError):
        render_plan(next_plan, tmp_path / "failed.mp4")
    assert list_usage(db) == rows
    assert not (tmp_path / "failed.mp4").exists()


def test_scoped_reset_keeps_other_materials(scene, tmp_path):
    first = seed_first_half(scene, tmp_path)
    other = tmp_path / "other.mp4"
    other.write_bytes(b"different material content")
    second = build_plan([other], seconds=15, allow_silent=True, history_db=scene[1])
    record_unit_fixture(second, scene[1], tmp_path, "other-output")
    reset_history(scene[1], confirmation="RESET", sha256=first["sources"][0]["sha256"])
    rows = list_usage(scene[1])
    assert rows and all(r["material_sha256"] == second["sources"][0]["sha256"] for r in rows)


def test_cli_plan_only_modes_and_database_path_guard(scene, tmp_path, monkeypatch):
    from lnzard.editor_cli import main
    plan = tmp_path / "plan.json"
    output = tmp_path / "final.mp4"
    monkeypatch.setattr(sys, "argv", ["lnzard-edit", "create", str(scene[0]), "--seconds", "15", "--allow-silent", "--reuse-mode", "allow_reuse", "--history-db", str(scene[1]), "--plan", str(plan), "--output", str(output), "--plan-only"])
    main()
    assert json.loads(plan.read_text())["smart_reuse"]["mode"] == "allow_reuse"
    assert not scene[1].exists() and not output.exists()
    monkeypatch.setattr(sys, "argv", ["lnzard-edit", "create", str(scene[0]), "--plan", str(tmp_path / "bad.json"), "--output", str(output), "--history-db", str(output)])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 1
    assert not output.exists()


def test_hash_detects_same_size_and_mtime_content_change(scene):
    import os
    source = scene[0]
    plan = make_plan(scene)
    info = source.stat()
    source.write_bytes(b"x" * info.st_size)
    os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
    with pytest.raises(ValueError, match="SHA256"):
        identify_source(plan["sources"][0])
