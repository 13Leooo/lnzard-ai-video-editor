"""Polling is authoritative; watchdog events only shorten the next scan delay."""
import hashlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import time

log = logging.getLogger(__name__)


def fingerprint(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("通常ファイルではありません（シンボリックリンクは対象外）")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


class Ingestor:
    def __init__(self, config, clock=time.monotonic):
        config.validate()
        self.config, self.clock = config, clock
        config.destination_dir.mkdir(parents=True, exist_ok=True)
        config.state_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(config.state_dir / "ingest.sqlite3")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS videos (
                sha256 TEXT PRIMARY KEY, destination TEXT NOT NULL, size INTEGER NOT NULL,
                completed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS attempts (
                id INTEGER PRIMARY KEY, source TEXT NOT NULL, status TEXT NOT NULL,
                detail TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        """)
        self.seen = {}
        self.completed = {}

    def close(self):
        self.db.close()

    def record(self, path, status, detail):
        with self.db:
            self.db.execute("INSERT INTO attempts(source,status,detail) VALUES (?,?,?)", (str(path), status, detail))
        log.info("%s %s %s", status, path, detail)

    def probe(self, path):
        run = subprocess.run([
            self.config.ffprobe, "-v", "error", "-show_format", "-show_streams",
            "-of", "json", str(path),
        ], capture_output=True, text=True, timeout=self.config.probe_timeout, check=True)
        metadata = json.loads(run.stdout)
        streams = metadata.get("streams", [])
        if not any(s.get("codec_type") == "video" and s.get("width", 0) > 0 and s.get("height", 0) > 0 for s in streams):
            raise ValueError("有効な映像ストリームがありません")
        duration = float(metadata.get("format", {}).get("duration", 0))
        if not 0 < duration < float("inf"):
            raise ValueError("動画の長さが不正です")

    def ingest(self, source, expected, *, temporary_dir=None, retain_temporary=False):
        temporary = None
        try:
            if fingerprint(source) != expected:
                raise ValueError("コピー前に入力ファイルが変更されました")
            with tempfile.NamedTemporaryFile(dir=temporary_dir or self.config.destination_dir, prefix=".ingest-", suffix=".part", delete=False) as out:
                temporary = Path(out.name)
                with source.open("rb") as inp:
                    for block in iter(lambda: inp.read(1024 * 1024), b""):
                        out.write(block)
                out.flush()
                os.fsync(out.fileno())
            copied_hash = digest(temporary)
            source_hash = digest(source)
            if fingerprint(source) != expected or copied_hash != source_hash:
                raise ValueError("転送中に入力が変更されたか、コピー検証に失敗しました")
            # Validate the exact bytes that will be retained, never the changing source.
            self.probe(temporary)
            existing = self.db.execute("SELECT destination FROM videos WHERE sha256=?", (copied_hash,)).fetchone()
            if existing:
                saved = Path(existing[0])
                if saved.is_file() and not saved.is_symlink() and digest(saved) == copied_hash:
                    self.record(source, "duplicate", copied_hash)
                    return True
            destination = self.config.destination_dir / (copied_hash + source.suffix.lower())
            # Atomic, no-clobber publication. Crash before DB commit is recovered by re-scan.
            try:
                os.link(temporary, destination)
            except FileExistsError:
                if destination.is_symlink() or not destination.is_file() or digest(destination) != copied_hash:
                    raise ValueError(f"保存先が既存の別データと衝突しています: {destination}")
            directory_fd = os.open(self.config.destination_dir, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO videos(sha256,destination,size) VALUES (?,?,?)", (copied_hash, str(destination), expected[2]))
            self.record(source, "completed", str(destination))
            return True
        except (OSError, ValueError, subprocess.SubprocessError, sqlite3.Error) as exc:
            log.exception("取り込み失敗: %s", source)
            self.record(source, "error", str(exc))
            return False
        finally:
            if temporary is not None and not retain_temporary:
                temporary.unlink(missing_ok=True)

    def scan(self):
        source = self.config.source_dir
        if not source.is_dir():
            log.warning("入力フォルダが利用できません。次回再試行: %s", source)
            self.seen.clear()
            return
        present = set()
        def walk_error(error):
            log.error("入力フォルダの走査失敗: %s", error)
        for root, dirs, files in os.walk(source, followlinks=False, onerror=walk_error):
            dirs[:] = [d for d in dirs if not (Path(root) / d).is_symlink()]
            for name in files:
                path = Path(root) / name
                if path.suffix.lower() not in {".mp4", ".mov"} or path.is_symlink():
                    continue
                present.add(path)
                try:
                    signature = fingerprint(path)
                    if self.completed.get(path) == signature:
                        continue
                    previous = self.seen.get(path)
                    if previous is None or previous[0] != signature:
                        self.seen[path] = (signature, self.clock())
                    elif self.clock() - previous[1] >= self.config.stable_seconds:
                        if self.ingest(path, signature):
                            self.completed[path] = signature
                        else:
                            # Retry after a fresh stability interval, including after failed sync.
                            self.seen[path] = (signature, self.clock())
                except OSError:
                    log.exception("ファイルの確認失敗: %s", path)
        self.seen = {p: v for p, v in self.seen.items() if p in present}
        self.completed = {p: v for p, v in self.completed.items() if p in present}
