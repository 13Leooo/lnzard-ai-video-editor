"""Content-addressed, frame-based visual usage history (30 fps, half-open ranges)."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from .ingest import digest, fingerprint

MODES = {"prefer_unused": 0.40, "allow_reuse": 0.12, "ignore_history": 0.0, "unused_only": 0.40}
APPLICATION_ID = 0x4C4E5A52


def default_history_path():
    return Path(os.environ.get("LNZARD_HISTORY_DB", ".lnzard/reuse.sqlite3")).expanduser().resolve()


def identify_source(source):
    path = Path(source["path"])
    before = fingerprint(path)
    if before[2:4] != (source["size_bytes"], source["mtime_ns"]):
        raise ValueError(f"素材が変更されています: {path}")
    sha = digest(path)
    if fingerprint(path) != before:
        raise ValueError(f"ハッシュ計算中に素材が変更されました: {path}")
    if source.get("sha256") and source["sha256"] != sha:
        raise ValueError(f"素材のSHA256が編集計画と一致しません: {path}")
    return {"source": source, "sha256": sha, "fingerprint": before}


def merge_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if type(start) is not int or type(end) is not int or start < 0 or end <= start:
            raise ValueError("使用区間は0以上の整数フレームの半開区間で指定してください")
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def overlap_ratio(start, end, intervals):
    merge_intervals([(start, end)])  # Validate even when history is empty.
    used = sum(max(0, min(end, hi) - max(start, lo)) for lo, hi in merge_intervals(intervals))
    return used / (end - start)


def _verify_schema(db):
    if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID or db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("SMART REUSE専用DBではないか、未対応のバージョンです")


def _read(path):
    path = Path(path).expanduser().resolve()
    if not path.exists():
        return None
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        _verify_schema(db)
    except Exception:
        db.close()
        raise
    return db


def unused_ranges(start, end, intervals):
    result, cursor = [], start
    for lo, hi in merge_intervals(intervals):
        if hi <= cursor or lo >= end:
            continue
        if lo > cursor:
            result.append((cursor, min(lo, end)))
        cursor = max(cursor, hi)
    if cursor < end:
        result.append((cursor, end))
    return result


def project_history(past, syncs):
    result = {sha: merge_intervals(ranges) for sha, ranges in past.items()}
    # Repeated passes cover chains of known synchronized recordings. Conflicting
    # estimates can conservatively exclude extra frames; they never allow reuse.
    for _ in range(len(syncs)):
        before = dict(result)
        for sync in syncs:
            cameras = sync['cameras']
            real = [(lo+c['offset_frames'], hi+c['offset_frames']) for c in cameras
                    for lo,hi in result.get(c['sha256'], [])]
            for c in cameras:
                projected = [(max(0,lo-c['offset_frames']), min(c['frames'],hi-c['offset_frames'])) for lo,hi in real]
                result[c['sha256']] = merge_intervals([*result.get(c['sha256'], []), *[(lo,hi) for lo,hi in projected if hi>lo]])
        if result == before:
            break
    return result


def _snapshot(db, exclude=None):
    result = {}
    tables = ['usages']
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_coverage'").fetchone():
        tables.append('sync_coverage')
    for table in tables:
        query = f'SELECT material_sha256,source_in_frame,source_out_frame FROM {table}'
        for sha,start,end in db.execute(query + (' WHERE edit_key<>?' if exclude else ''), (exclude,) if exclude else ()):
            result.setdefault(sha, []).append((start,end))
    return {sha:merge_intervals(ranges) for sha,ranges in result.items()}


def history_snapshot(path, *, syncs=()):
    db = _read(path)
    if db is None:
        return {}
    try:
        return project_history(_snapshot(db), syncs)
    finally:
        db.close()


def _check_strict(db, plan, identities, output, syncs=()):
    if plan.get('smart_reuse', {}).get('mode') != 'unused_only':
        return
    key = edit_key(plan, identities)
    owner = db.execute('SELECT output_path FROM renders WHERE edit_key=?', (key,)).fetchone()
    own = key if owner and Path(owner[0]).resolve() == Path(output).resolve() else None
    current = [plan['multicam']['sync']] if plan.get('multicam') else []
    past = project_history(_snapshot(db, own), [*syncs, *current])
    by_id = {i['source']['id']: i['sha256'] for i in identities}
    for cut in plan['segments']:
        if overlap_ratio(cut['source_in_frame'], cut['source_out_frame'], past.get(by_id[cut['source_id']], [])):
            raise ValueError('使用済みの時間帯と重複するため編集を停止しました。未使用の素材を選んでください')


def verify_unused(plan, path, output, *, syncs=()):
    db = _read(path)
    if db is None:
        return
    try:
        identities = [identify_source(s) for s in plan['sources']]
        _check_strict(db, plan, identities, output, syncs)
    finally:
        db.close()


def _write(path):
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        app = db.execute("PRAGMA application_id").fetchone()[0]
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        if app == 0 and not tables:
            # All DDL is in this initialization transaction; no partially initialized DB.
            for statement in (
                "CREATE TABLE materials (sha256 TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL, frames INTEGER NOT NULL)",
                "CREATE TABLE aliases (sha256 TEXT REFERENCES materials(sha256) ON DELETE CASCADE, path TEXT NOT NULL, PRIMARY KEY(sha256,path))",
                "CREATE TABLE renders (edit_key TEXT PRIMARY KEY, output_path TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
                "CREATE TABLE usages (edit_key TEXT REFERENCES renders(edit_key) ON DELETE CASCADE, segment_index INTEGER NOT NULL, material_sha256 TEXT REFERENCES materials(sha256), source_in_frame INTEGER NOT NULL CHECK(source_in_frame>=0), source_out_frame INTEGER NOT NULL CHECK(source_out_frame>source_in_frame), timeline_in_frame INTEGER NOT NULL, timeline_out_frame INTEGER NOT NULL, PRIMARY KEY(edit_key, segment_index))",
                "CREATE INDEX usages_material ON usages(material_sha256,source_in_frame,source_out_frame)",
                f"PRAGMA application_id={APPLICATION_ID}",
                "PRAGMA user_version=1",
            ):
                db.execute(statement)
        else:
            _verify_schema(db)
        # Additive extension: old v1 usage/history rows are preserved.
        db.execute("CREATE TABLE IF NOT EXISTS sync_coverage (edit_key TEXT REFERENCES renders(edit_key) ON DELETE CASCADE, material_sha256 TEXT REFERENCES materials(sha256) ON DELETE CASCADE, source_in_frame INTEGER NOT NULL, source_out_frame INTEGER NOT NULL, PRIMARY KEY(edit_key,material_sha256,source_in_frame,source_out_frame))")
        db.commit()
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db
    except Exception:
        db.rollback()
        db.close()
        raise


def edit_key(plan, identities):
    by_id = {item["source"]["id"]: item["sha256"] for item in identities}
    # Visual edit identity, independent of paths, output filenames, scores or DB location.
    document = {"output": plan["output"], "segments": [
        [by_id[s["source_id"]], s["source_in_frame"], s["source_out_frame"], s["timeline_in_frame"], s["timeline_out_frame"], s["speed"]]
        for s in plan["segments"]]}
    return hashlib.sha256(json.dumps(document, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _insert_usage(db, plan, identities, output):
    key = edit_key(plan, identities)
    by_id = {item["source"]["id"]: item["sha256"] for item in identities}
    for item in identities:
        source = item["source"]
        db.execute("INSERT OR IGNORE INTO materials VALUES (?,?,?)", (item["sha256"], source["size_bytes"], source["frames"]))
        db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?)", (item["sha256"], str(Path(source["path"]).resolve())))
    db.execute("INSERT OR IGNORE INTO renders(edit_key,output_path) VALUES (?,?)", (key, str(output)))
    for index, cut in enumerate(plan["segments"]):
        db.execute("INSERT OR IGNORE INTO usages VALUES (?,?,?,?,?,?,?)", (key, index, by_id[cut["source_id"]], cut["source_in_frame"], cut["source_out_frame"], cut["timeline_in_frame"], cut["timeline_out_frame"]))
    if plan.get('multicam'):
        start = plan['multicam']['start_frame']
        end = start + plan['output']['duration_frames']
        for c in plan['multicam']['sync']['cameras']:
            lo, hi = max(0, start-c['offset_frames']), min(c['frames'],end-c['offset_frames'])
            if hi > lo:
                db.execute('INSERT OR IGNORE INTO sync_coverage VALUES (?,?,?,?)', (key,c['sha256'],lo,hi))
    return key


def publish_with_history(plan, identities, staged, output, db_path):
    """Commit only after no-clobber MP4 publication; undo our new output on failure.

    The transaction is short and starts after encoding and validation. No history
    rows are visible to other connections before the final MP4 exists.
    """
    from .edit_plan import validate_plan
    validate_plan(plan)
    for item in identities:
        if fingerprint(Path(item["source"]["path"])) != item["fingerprint"]:
            raise ValueError("レンダリング中に素材が変更されました")
    resolved_db = Path(db_path).expanduser().resolve()
    protected = [Path(output).resolve(), Path(staged).resolve(), *[Path(item["source"]["path"]).resolve() for item in identities]]
    if resolved_db in protected:
        raise ValueError("使用履歴DBは素材・一時動画・完成MP4と別のパスにしてください")
    db = _write(resolved_db)
    published = False
    try:
        db.execute("BEGIN IMMEDIATE")
        _check_strict(db, plan, identities, output)
        _insert_usage(db, plan, identities, output)
        os.link(staged, output)
        published = True
        directory = os.open(Path(output).parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        db.commit()
    except Exception:
        db.rollback()
        if published and Path(output).exists() and os.path.samefile(staged, output):
            Path(output).unlink()
        raise
    finally:
        db.close()


def list_usage(path, sha256=None):
    db = _read(path)
    if db is None:
        return []
    try:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT u.*, r.created_at, r.output_path FROM usages u JOIN renders r USING(edit_key) " + ("WHERE material_sha256=? " if sha256 else "") + "ORDER BY r.created_at,u.edit_key,u.segment_index", (sha256,) if sha256 else ())
        return [dict(row) for row in rows]
    finally:
        db.close()


def reset_history(path, *, confirmation, sha256=None):
    if confirmation != "RESET":
        raise ValueError("履歴リセットにはRESETの明示確認が必要です")
    if sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("対象は64桁の小文字SHA256で指定してください")
    if not Path(path).expanduser().exists():
        return 0
    db = _write(path)
    try:
        db.execute("BEGIN IMMEDIATE")
        count = db.execute("SELECT count(*) FROM usages" + (" WHERE material_sha256=?" if sha256 else ""), (sha256,) if sha256 else ()).fetchone()[0]
        if sha256:
            db.execute("DELETE FROM usages WHERE material_sha256=?", (sha256,))
            db.execute("DELETE FROM materials WHERE sha256=?", (sha256,))
            db.execute("DELETE FROM renders WHERE NOT EXISTS (SELECT 1 FROM usages WHERE usages.edit_key=renders.edit_key)")
        else:
            db.execute("DELETE FROM renders")
            db.execute("DELETE FROM materials")
        db.commit()
        return count
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def record_completed_usage(plan, output, db_path, *, syncs=()):
    """Pipeline finalization after MP4, XML and output bundle have been verified.

    Idempotent across a crash after this commit but before the job-status commit.
    Does not publish, replace or delete the completed output.
    """
    from .render import validate_rendered_output
    from .edit_plan import validate_plan
    validate_plan(plan)
    output = Path(output).resolve(strict=True)
    identities = [identify_source(source) for source in plan["sources"]]
    if Path(db_path).expanduser().resolve() in {output, *[Path(i["source"]["path"]).resolve() for i in identities]}:
        raise ValueError("使用履歴DBは素材・完成MP4と別のパスにしてください")
    validate_rendered_output(plan, output)
    db = _write(db_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        _check_strict(db, plan, identities, output, syncs)
        _insert_usage(db, plan, identities, output)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
