from contextlib import contextmanager
import json
import math
import sqlite3
import uuid

from .pipeline_config import validate_settings

ACTIVE = ("analyzing", "editing", "rendered", "exporting", "finalizing")


class JobStore:
    def __init__(self, config):
        self.path = config.state / "jobs.sqlite3"
        with self.db() as db:
            app = db.execute("PRAGMA application_id").fetchone()[0]
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if app not in (0, 0x4C4E5A4A) or (app == 0 and tables):
                raise ValueError("ジョブ専用DBではありません")
            if app == 0x4C4E5A4A and db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("未対応のジョブDBバージョンです")
            db.executescript("""
                BEGIN IMMEDIATE;
                PRAGMA application_id=1280203338;
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, auto_key TEXT UNIQUE, sha256 TEXT NOT NULL,
                    source_path TEXT NOT NULL, local_path TEXT, parent_id TEXT,
                    status TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'waiting',
                    settings TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 0,
                    error TEXT, output_path TEXT, sync_status TEXT NOT NULL DEFAULT 'not_transferred',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, job_id TEXT, status TEXT, detail TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, config TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS batch_items (batch_id TEXT NOT NULL REFERENCES batches(id), position INTEGER NOT NULL, job_id TEXT UNIQUE NOT NULL REFERENCES jobs(id), PRIMARY KEY(batch_id,position));
                PRAGMA user_version=1;
                COMMIT;
            """)
            defaults = {"seconds": config.seconds, "bgm": config.bgm, "reuse_mode": config.reuse_mode, "rights": {}}
            db.execute("INSERT OR IGNORE INTO settings VALUES (1,?)", (json.dumps(defaults),))
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def settings(self):
        with self.db() as db:
            return json.loads(db.execute("SELECT value FROM settings WHERE id=1").fetchone()[0])

    def set_settings(self, value):
        validate_settings(value)
        with self.db() as db:
            db.execute("UPDATE settings SET value=? WHERE id=1", (json.dumps(value, ensure_ascii=False),))
        return value

    def enqueue(self, sha, source, local=None, *, automatic=True, parent=None, settings=None, dedupe_key=None, material_only=False):
        with self.db() as db:
            # Serialize the duplicate check and INSERT across watcher/API requests.
            db.execute("BEGIN IMMEDIATE")
            identity = dedupe_key if dedupe_key is not None else sha if automatic else None
            if identity is not None:
                existing = db.execute("SELECT id FROM jobs WHERE auto_key=?", (identity,)).fetchone()
                if existing:
                    return self.get(existing[0])
            key = uuid.uuid4().hex
            db.execute("INSERT INTO jobs(id,auto_key,sha256,source_path,local_path,parent_id,status,settings) VALUES (?,?,?,?,?,?,?,?)",
                       (key, identity, sha, str(source), str(local) if local else None, parent, "material" if material_only else "waiting", json.dumps(settings if settings is not None else self.settings(), ensure_ascii=False)))
        return self.get(key)

    @staticmethod
    def decode(row):
        if row is None:
            raise KeyError("ジョブが見つかりません")
        result = dict(row)
        result["settings"] = json.loads(result["settings"])
        return result

    def get(self, key):
        with self.db() as db:
            return self.decode(db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone())

    def list(self):
        with self.db() as db:
            return [self.decode(row) for row in db.execute("SELECT * FROM jobs ORDER BY created_at DESC,rowid DESC")]

    def change(self, key, *, status, stage=None, error=None, output=None, stop_batch=False):
        with self.db() as db:
            db.execute("UPDATE jobs SET status=?, stage=?, error=?, output_path=COALESCE(?,output_path), sync_status=CASE WHEN ? IN ('completed','finalizing') THEN 'local_copy_complete_remote_unverified' ELSE sync_status END, updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, stage or status, error, str(output) if output else None, status, key))
            db.execute("INSERT INTO events(job_id,status,detail) VALUES (?,?,?)", (key, status, error or stage or status))
            if stop_batch:
                item = db.execute('SELECT batch_id,position FROM batch_items WHERE job_id=?', (key,)).fetchone()
                if item:
                    db.execute("UPDATE jobs SET status='stopped',stage='stopped',error=?,updated_at=CURRENT_TIMESTAMP WHERE status='waiting' AND id IN (SELECT job_id FROM batch_items WHERE batch_id=? AND position>?)",
                        ('一括生成を停止しました：'+str(error),item['batch_id'],item['position']))

    def ingested(self, key, path):
        with self.db() as db:
            db.execute("UPDATE jobs SET local_path=?,status=CASE WHEN local_path IS NULL THEN 'waiting' ELSE status END,error=CASE WHEN local_path IS NULL THEN NULL ELSE error END,updated_at=CURRENT_TIMESTAMP WHERE id=?", (str(path), key))

    def claim(self):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT j.id FROM jobs j WHERE j.status='waiting' AND j.local_path IS NOT NULL
                AND NOT EXISTS (SELECT 1 FROM batch_items item JOIN batch_items earlier ON earlier.batch_id=item.batch_id AND earlier.position<item.position
                    JOIN jobs previous ON previous.id=earlier.job_id WHERE item.job_id=j.id AND previous.status NOT IN ('completed','failed','stopped'))
                ORDER BY j.rowid LIMIT 1""").fetchone()
            if not row:
                return None
            db.execute("UPDATE jobs SET status='analyzing',stage='analyzing',attempt=attempt+1,error=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=?", (row[0],))
            key = row[0]
        return self.get(key)

    def recover(self):
        with self.db() as db:
            db.execute("UPDATE jobs SET status='waiting',error='前回の中断を保存済み成果物から再開します',updated_at=CURRENT_TIMESTAMP WHERE status IN ('analyzing','editing','rendered','exporting','finalizing')")

    def retry(self, key):
        with self.db() as db:
            result = db.execute("UPDATE jobs SET status='waiting',error=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='failed'", (key,))
            if result.rowcount != 1:
                raise ValueError("再試行できるのは失敗ジョブだけです")
        return self.get(key)

    def reedit(self, key):
        job = self.get(key)
        if job["settings"].get("multicam"):
            raise ValueError("マルチカメラの再編集は素材を再選択して新規グループを作成してください")
        if job["status"] not in ("completed", "failed") or not job["local_path"]:
            raise ValueError("再編集には取り込み済みの完成・失敗ジョブが必要です")
        return self.enqueue(job["sha256"], job["source_path"], job["local_path"], automatic=False, parent=key)

    def events(self, key):
        self.get(key)
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM events WHERE job_id=? ORDER BY id", (key,))]


    def multicam(self, source_ids, *, master=0, offsets=None, bgm=None, external_start=None, request_key=None, mobile_auto=False, fixed_template=None, reuse_mode=None):
        if not 3 <= len(source_ids) <= 16 or len(set(source_ids)) != len(source_ids):
            raise ValueError("異なる素材ジョブを3〜16本選択してください")
        rows = [self.get(key) for key in source_ids]
        if any(not r['local_path'] or r['settings'].get('multicam') for r in rows):
            raise ValueError("取り込み済みの単一素材ジョブを指定してください")
        if len({r['sha256'] for r in rows}) != len(rows) or not 0 <= master < len(rows):
            raise ValueError("素材の重複またはマスター指定が不正です")
        if offsets is not None and len(offsets) != len(rows):
            raise ValueError("手動オフセット数が素材数と一致しません")
        if offsets is not None and (offsets[0] not in (None, 0) or any(x is not None and (isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or abs(x) > 86400) for x in offsets)):
            raise ValueError("手動オフセットは有限の秒数、CAM1は0秒にしてください")
        if bgm and (external_start is None or not math.isfinite(external_start) or external_start < 0):
            raise ValueError("外部マスター音源の開始秒を明示してください")
        settings = {**self.settings(), 'bgm': bgm,
                    'multicam': {'source_ids': source_ids, 'master': master, 'offsets': offsets, 'external_start': external_start, **({'mobile_auto': True} if mobile_auto else {})},
                    'multicam_approved': False}
        if reuse_mode is not None:
            settings['reuse_mode'] = reuse_mode
        if fixed_template is not None:
            from .templates import validate_template
            validate_template(fixed_template)
            settings.update(seconds=fixed_template['seconds'], fixed_template=fixed_template)
        validate_settings({k: v for k, v in settings.items() if k not in ('multicam', 'multicam_approved', 'fixed_template')})
        first = rows[0]
        job = self.enqueue(first['sha256'], first['source_path'], first['local_path'], automatic=False, parent=first['id'], settings=settings, dedupe_key=request_key)
        return self.get(job['id'])

    def approve_multicam(self, key, sync_sha256=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.decode(db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone())
            if row['status'] != 'awaiting_sync' or not row['settings'].get('multicam'):
                raise ValueError("同期結果確認待ちのマルチカメラジョブだけ開始できます")
            if not isinstance(sync_sha256, str) or len(sync_sha256) != 64:
                raise ValueError('確認する同期結果のハッシュが必要です')
            settings = {**row['settings'], 'multicam_approved': True, 'multicam_sync_sha256': sync_sha256}
            db.execute("UPDATE jobs SET settings=?,status='waiting',stage='approved' WHERE id=?", (json.dumps(settings), key))
        return self.get(key)


    def batch_by_request(self, request_key):
        with self.db() as db:
            row = db.execute('SELECT id FROM batches WHERE request_key=?', (request_key,)).fetchone()
        return self.batch(row[0]) if row else None

    def create_batch(self, source_ids, settings, request, count):
        rows = [self.get(key) for key in source_ids]
        if len(rows) not in (1,3) or any(not row['local_path'] or row['settings'].get('multicam') for row in rows):
            raise ValueError('保存済みの1本素材または同期済み3本を選んでください')
        if len({row['sha256'] for row in rows}) != len(rows) or type(count) is not int or not 1 <= count <= 50:
            raise ValueError('素材の重複または生成本数が不正です')
        validate_settings({k:v for k,v in settings.items() if k not in ('fixed_template','batch_music_sha256','multicam','multicam_approved')})
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT id,config FROM batches WHERE request_key=?', (request['request_id'],)).fetchone()
            if existing:
                if json.loads(existing['config'])['request'] != request:
                    raise ValueError('同じ一括生成の識別子で条件を変更できません。新しく開始してください')
                batch_id = existing['id']
            else:
                batch_id = uuid.uuid4().hex
                db.execute('INSERT INTO batches(id,request_key,config) VALUES (?,?,?)', (batch_id,request['request_id'],json.dumps({'request':request},ensure_ascii=False)))
                first = rows[0]
                for position in range(1,count+1):
                    key = uuid.uuid4().hex
                    frozen = {**settings, 'batch_id':batch_id, 'batch_index':position, 'batch_count':count}
                    db.execute('INSERT INTO jobs(id,auto_key,sha256,source_path,local_path,parent_id,status,settings) VALUES (?,?,?,?,?,?,?,?)',
                        (key,'batch:'+batch_id+':'+str(position),first['sha256'],first['source_path'],first['local_path'],first['id'],'waiting',json.dumps(frozen,ensure_ascii=False)))
                    db.execute('INSERT INTO batch_items VALUES (?,?,?)', (batch_id,position,key))
        return self.batch(batch_id)

    def batch(self, key):
        with self.db() as db:
            row = db.execute('SELECT * FROM batches WHERE id=?', (key,)).fetchone()
            if row is None:
                raise KeyError('一括生成が見つかりません')
            items = [dict(r) for r in db.execute('SELECT j.id,j.status,j.stage,j.error,bi.position FROM batch_items bi JOIN jobs j ON j.id=bi.job_id WHERE bi.batch_id=? ORDER BY bi.position', (key,))]
        completed = sum(j['status']=='completed' for j in items)
        failed = sum(j['status']=='failed' for j in items)
        stopped = sum(j['status']=='stopped' for j in items)
        pending = len(items)-completed-failed-stopped
        return {'id':row['id'], 'created_at':row['created_at'], 'request':json.loads(row['config'])['request'],
                'total':len(items), 'completed':completed, 'failed':failed, 'stopped':stopped, 'pending':pending,
                'status':'processing' if pending else 'completed' if not failed and not stopped else 'completed_with_errors', 'items':items}

    def batches(self):
        with self.db() as db:
            keys = [r[0] for r in db.execute('SELECT id FROM batches ORDER BY rowid DESC')]
        return [self.batch(key) for key in keys]
