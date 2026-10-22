"""Independent, append-only reference reports; existing jobs/history are untouched."""
import fcntl
import json
from pathlib import Path
import shutil
import sqlite3
import uuid

from .audio import save_report
from .viral import VERSION, analyze_reference, digest, metadata_checked, text_checked, make_style


class ViralStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.inputs = self.root / 'references'
        self.inputs.mkdir(exist_ok=True)
        self.db = self.root / 'viral.sqlite3'
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, source TEXT, status TEXT, report TEXT, error TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)')
            db.execute('CREATE TABLE IF NOT EXISTS performance (id TEXT PRIMARY KEY, data TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)')

    def connect(self):
        return sqlite3.connect(self.db, timeout=30)

    def list(self):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute('SELECT id,source,status,error,created_at FROM reports ORDER BY created_at DESC,rowid DESC')]

    def get(self, key):
        with self.connect() as db:
            row = db.execute('SELECT report,status,error FROM reports WHERE id=?', (key,)).fetchone()
        if not row:
            raise KeyError(key)
        if row[1] != 'completed':
            raise ValueError(row[2] or '解析未完了です')
        return json.loads(row[0])

    def analyze(self, source, metadata=None, annotations=None):
        source = Path(source).expanduser().resolve(strict=True)
        if self.root == source or self.root in source.parents and self.inputs not in source.parents:
            raise ValueError('解析データ領域自体は素材に指定できません')
        metadata = metadata_checked(metadata)
        # Reject concurrent analysis across CLI and UI to bound M1 memory.
        with (self.root / 'analysis.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError('別の参考動画を解析中です。完了後に再実行してください') from exc
            if shutil.disk_usage(self.root).free < 512 * 1024**2:
                raise ValueError('参考動画解析には512MiB以上の空き容量が必要です')
            key = uuid.uuid4().hex
            with self.connect() as db:
                # A prior process may have stopped while owning this same lock.
                db.execute("UPDATE reports SET status='failed',error='前回の解析が中断されました。再実行してください' WHERE status='analyzing'")
                db.execute('INSERT INTO reports(id,source,status) VALUES (?,?,?)', (key,str(source),'analyzing'))
            try:
                sha = digest(source)
                cache = self.root / (sha + '.' + VERSION + '.features.json')
                if cache.exists():
                    report = json.loads(cache.read_text())
                    if report['schema_version'] != VERSION:
                        raise ValueError('解析バージョンが異なります。新しい保存先を指定してください')
                    text_checked(annotations, report['source']['duration_seconds'])
                    report['metadata'] = metadata
                    report['source']['path'] = str(source)
                    report['source']['size_bytes'] = source.stat().st_size
                    report['source']['mtime_ns'] = source.stat().st_mtime_ns
                    report['audio']['source'] = str(source)
                    report['text'] = {'method': 'manual' if annotations is not None else 'unknown', 'annotations': annotations,
                                      'events_per_second': len(annotations)/report['source']['duration_seconds'] if annotations is not None else None,
                                      'in_opening': any(a['start_seconds'] < 3 for a in annotations) if annotations is not None else None}
                    report['cache_reused'] = True
                else:
                    report = analyze_reference(source, metadata=metadata, text_annotations=annotations)
                    if report["reference_id"] != sha or digest(source) != sha:
                        raise ValueError("解析中に元動画が変更されました")
                    save_report(report, cache)
                    report['cache_reused'] = False
                if digest(source) != sha:
                    raise ValueError('解析中に元動画が変更されました')
                report['recommended_settings'] = make_style([report])
                folder = self.root / key
                folder.mkdir()
                save_report(report, folder / 'viral_analysis.json')
                save_report(make_style([report]), folder / 'editing_style.json')
                with self.connect() as db:
                    db.execute('UPDATE reports SET status=?, report=? WHERE id=?', ('completed',json.dumps(report, allow_nan=False),key))
                return {'id': key, 'report': report}
            except Exception as exc:
                with self.connect() as db:
                    db.execute('UPDATE reports SET status=?,error=? WHERE id=?', ('failed',f'{type(exc).__name__}: {exc}',key))
                raise

    def performance(self, data):
        """Manual future tracker input, never claims learning or fetches a URL."""
        required = ('output_id', 'style_id', 'engine_version', 'edit_plan_sha256')
        if any(not isinstance(data.get(k), str) or not data[k] for k in required):
            raise ValueError('output_id/style_id/engine_version/edit_plan_sha256が必要です')
        metadata_checked(data.get('metrics'))
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False)
        if len(encoded) > 65536:
            raise ValueError('投稿記録が大きすぎます')
        key = uuid.uuid4().hex
        with self.connect() as db:
            db.execute('INSERT INTO performance(id,data) VALUES (?,?)', (key,encoded))
        return key
