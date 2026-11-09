"""Opt-in private PWA access. Never binds a socket or trusts forwarded headers."""
from dataclasses import dataclass
from contextlib import contextmanager
import errno
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import threading
import tempfile
import time
from urllib.parse import unquote, urlsplit
import uuid
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

WEB = Path(__file__).parent / 'web' / 'mobile'
COOKIE = 'lnzard_mobile'
SESSION_SECONDS = 8 * 60 * 60


@dataclass(frozen=True)
class MobileOptions:
    token: str = ''
    origin: str = ''
    max_upload_bytes: int = 1024 ** 3

    def __post_init__(self):
        if self.token and (len(self.token) < 32 or len(self.token) > 512):
            raise ValueError('LNZARD_MOBILE_TOKENは32〜512文字にしてください')
        if type(self.max_upload_bytes) is not int or not 1 <= self.max_upload_bytes <= 20 * 1024 ** 3:
            raise ValueError('アップロード上限は1バイト〜20 GiBです')
        if self.origin:
            p = urlsplit(self.origin)
            if (not self.token or p.scheme != 'https' or not p.hostname or p.username or p.password
                    or p.path or p.query or p.fragment or p.port not in (None, 443)
                    or not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net', p.hostname)
                    or self.origin != f'https://{p.hostname}'):
                raise ValueError('遠隔利用にはトークンとhttps://<Mac名>.<tailnet>.ts.net形式のOriginが必要です')

    @property
    def remote(self):
        return bool(self.origin)

    @property
    def hosts(self):
        return [urlsplit(self.origin).hostname] if self.origin else []

    @classmethod
    def from_env(cls):
        return cls(os.environ.get('LNZARD_MOBILE_TOKEN', ''), os.environ.get('LNZARD_MOBILE_ORIGIN', ''),
                   int(os.environ.get('LNZARD_MOBILE_MAX_UPLOAD_BYTES', str(1024 ** 3))))


class Mobile:
    def __init__(self, engine, options):
        self.engine, self.options = engine, options
        self.sessions = {}
        self.session_lock = threading.Lock()
        self.attempts = []  # Global, bounded login budget; forwarded IPs are untrusted.
        from .templates import TemplateStore
        self.templates = TemplateStore(engine.config.state)
        self.upload_slots = threading.BoundedSemaphore(2)
        self.directory = engine.config.local_root / 'mobile-uploads'
        if self.directory.is_symlink():
            raise ValueError('mobile-uploadsにシンボリックリンクは使えません')
        self.db_path = self.directory / 'uploads.sqlite3'
        if self.db_path.is_symlink():
            raise ValueError('アップロードDBにシンボリックリンクは使えません')
        if options.token:
            self.directory.mkdir(mode=0o700, exist_ok=True)
            with self.db() as db:
                db.execute('CREATE TABLE IF NOT EXISTS uploads (id TEXT PRIMARY KEY, name TEXT NOT NULL, sha TEXT NOT NULL, job_id TEXT)')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def session(self, request):
        value = request.cookies.get(COOKIE, '')
        with self.session_lock:
            now = time.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if v[0] > now}
            return self.sessions.get(hashlib.sha256(value.encode()).hexdigest())

    def origin(self, request):
        if request.url.hostname in self.options.hosts:
            return self.options.origin
        return str(request.base_url).rstrip('/')

    async def safety(self, request, call_next):
        path = request.url.path
        public = path in {'/mobile', '/mobile/', '/mobile/manifest.webmanifest', '/mobile/sw.js',
                          '/mobile/app.js', '/mobile/style.css', '/mobile/icon-192.png', '/mobile/icon-512.png',
                          '/mobile/api/login'}
        protected = path.startswith('/mobile/api/') or (self.options.remote and path.startswith('/api/'))
        session = self.session(request)
        if protected and not public and not session:
            response = JSONResponse({'detail': 'ログインが必要です'}, status_code=401)
        elif request.method not in ('GET', 'HEAD', 'OPTIONS') and (protected or self.options.remote):
            # A custom header plus strict Origin rejects cross-site and simple-form login CSRF.
            origin = request.headers.get('origin')
            if origin != self.origin(request):
                response = JSONResponse({'detail': 'Originが一致しません'}, status_code=403)
            elif path == '/mobile/api/login':
                if request.headers.get('x-lnzard-login') != '1':
                    response = JSONResponse({'detail': 'ログインヘッダーが必要です'}, status_code=403)
                else:
                    response = await call_next(request)
            elif not session or not hmac.compare_digest(request.headers.get('x-lnzard-token', ''), session[1]):
                response = JSONResponse({'detail': '操作用トークンが一致しません'}, status_code=403)
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
                                 'X-Frame-Options': 'DENY', 'Referrer-Policy': 'no-referrer',
                                 'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self'; connect-src 'self'; worker-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
        return response

    async def login(self, request):
        if not self.options.token:
            raise HTTPException(503, 'MacでLNZARD_MOBILE_TOKENを設定して再起動してください')
        now = time.monotonic()
        with self.session_lock:
            self.attempts = [t for t in self.attempts if now - t < 60]
            if len(self.attempts) >= 10:
                raise HTTPException(429, 'ログイン試行が多すぎます。1分後に再試行してください')
            self.attempts.append(now)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 1024:
                raise HTTPException(413, 'ログイン要求が大きすぎます')
        try:
            value = json.loads(body).get('token')
        except (ValueError, AttributeError):
            raise HTTPException(400, 'ログイン要求が不正です')
        if not isinstance(value, str) or not hmac.compare_digest(hashlib.sha256(value.encode()).digest(), hashlib.sha256(self.options.token.encode()).digest()):
            raise HTTPException(401, '認証に失敗しました')
        cookie, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.session_lock:
            self.sessions = {k: v for k, v in self.sessions.items() if v[0] > now}
            if len(self.sessions) >= 32:
                raise HTTPException(429, 'セッション数の上限です')
            self.sessions.pop(hashlib.sha256(request.cookies.get(COOKIE, '').encode()).hexdigest(), None)
            self.sessions[hashlib.sha256(cookie.encode()).hexdigest()] = (now + SESSION_SECONDS, csrf)
        response = JSONResponse({'csrf_token': csrf, 'max_upload_bytes': self.options.max_upload_bytes})
        response.set_cookie(COOKIE, cookie, max_age=SESSION_SECONDS, httponly=True, secure=self.options.remote,
                            samesite='strict', path='/')
        return response

    async def upload(self, request):
        if not self.upload_slots.acquire(blocking=False):
            raise HTTPException(429, '同時アップロード上限です')
        try:
            return await self._upload(request)
        finally:
            self.upload_slots.release()

    async def _upload(self, request):
        # Browser sends the raw File, so multipart parsers cannot spool an unbounded body.
        name = unquote(request.headers.get('x-upload-name', ''))
        if (not name or len(name) > 180 or '/' in name or '\\' in name or name in {'.', '..'}
                or any(ord(c) < 32 or ord(c) == 127 for c in name) or Path(name).suffix.lower() not in {'.mp4', '.mov'}):
            raise HTTPException(400, 'MP4/MOVの安全なファイル名を指定してください')
        if request.headers.get('content-type', '').split(';')[0] not in {'video/mp4', 'video/quicktime', 'application/octet-stream'}:
            raise HTTPException(415, '動画形式が未対応です')
        try:
            length = int(request.headers.get('content-length', '0'))
        except ValueError:
            raise HTTPException(400, 'Content-Lengthが不正です')
        if length < 0 or length > self.options.max_upload_bytes:
            raise HTTPException(413, 'アップロード上限を超えています')
        key = uuid.uuid4().hex
        # Never put user-supplied names in a filesystem path.
        part = self.directory / f'.{key}.part'
        target = self.directory / (key + Path(name).suffix.lower())
        total, sha = 0, hashlib.sha256()
        published = False
        try:
            await run_in_threadpool(self.engine.ensure_space, max(length * 3, 1024 * 1024))
            with part.open('xb') as out:
                os.chmod(part, 0o600)
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > self.options.max_upload_bytes:
                        raise HTTPException(413, 'アップロード上限を超えています')
                    await run_in_threadpool(self.engine.ensure_space, total * 3 + 1024 * 1024)
                    sha.update(chunk)
                    await run_in_threadpool(out.write, chunk)
                await run_in_threadpool(out.flush)
                await run_in_threadpool(os.fsync, out.fileno())
            if not total or (length and length != total):
                raise HTTPException(400, '空の動画または不完全なアップロードです')
            await run_in_threadpool(validate_upload, part)
            os.link(part, target)
            published = True
            with self.db() as db:
                db.execute('INSERT INTO uploads VALUES (?,?,?,NULL)', (key, target.name, sha.hexdigest()))
            return {'upload_id': key, 'name': name, 'bytes': total}
        except OSError as exc:
            if published:
                target.unlink(missing_ok=True)
            raise HTTPException(507 if exc.errno in {errno.ENOSPC, errno.EDQUOT} or '容量不足' in str(exc) else 503,
                                '保存容量またはローカルストレージを確認してください') from exc
        except BaseException:
            if published:
                target.unlink(missing_ok=True)
            raise
        finally:
            part.unlink(missing_ok=True)

    def register(self, key, template_id=None, smart_reuse=False):
        if not re.fullmatch('[a-f0-9]{32}', key):
            raise HTTPException(404, 'アップロードが見つかりません')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT name,sha,job_id FROM uploads WHERE id=?', (key,)).fetchone()
            if not row:
                raise HTTPException(404, 'アップロードが見つかりません')
            name, sha, job_id = row
            if job_id and template_id is None and not smart_reuse:
                return self.engine.store.get(job_id)
            template = self.templates.get(template_id) if template_id else None
            source, local = self.prepare_upload(name, sha)
            if template is None and not smart_reuse:
                job = self.engine.store.enqueue(sha, source, local=local)
                db.execute('UPDATE uploads SET job_id=? WHERE id=?', (job['id'], key))
            else:
                settings = {**self.engine.store.settings(), **({'seconds': template['seconds'], 'fixed_template': template} if template else {})}
                if smart_reuse:
                    settings['reuse_mode'] = 'unused_only'
                identity = ('mobile-unused:' if smart_reuse else 'mobile-template:') + key + ':' + (template_id or '')
                job = self.engine.store.enqueue(sha, source, local=local, automatic=False, settings=settings, dedupe_key=identity)
        self.engine.changed.set()
        return job


    def prepare_upload(self, name, sha):
        self.engine.config.check_drive()
        source = self.directory / name
        if source.is_symlink() or not source.is_file():
            raise HTTPException(409, 'アップロードファイルを確認してください')
        from .ingest import digest
        if digest(source) != sha:
            raise HTTPException(409, 'アップロード後にファイルが変更されました')
        # The validated, complete local upload is immutable through this API.
        # No watcher sees partial uploads; no original or Drive input is moved.
        self.engine.ensure_space(source.stat().st_size * 3, output=True)
        from .transfers import verified_copy
        local = self.engine.config.vault / (sha + source.suffix)
        with tempfile.TemporaryDirectory(prefix='.register-', dir=self.directory) as temporary:
            verified_copy(source, local, temporary_dir=temporary, expected_sha=sha)
        return source, local

    def register_multicam(self, upload_ids, template_id=None, smart_reuse=False):
        if len(upload_ids) != 3 or len(set(upload_ids)) != 3 or any(not re.fullmatch('[a-f0-9]{32}', key) for key in upload_ids):
            raise HTTPException(422, 'CAM 1・2・3に異なる動画を1本ずつ指定してください')
        template = self.templates.get(template_id) if template_id else None
        identity_data = [upload_ids, template_id, "unused_only"] if smart_reuse else [upload_ids, template_id] if template_id else upload_ids
        identity = 'mobile-multicam:' + hashlib.sha256(json.dumps(identity_data).encode()).hexdigest()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = [db.execute('SELECT name,sha FROM uploads WHERE id=?', (key,)).fetchone() for key in upload_ids]
            if any(row is None for row in rows):
                raise HTTPException(404, '送信済みの動画が見つかりません')
            if len({row[1] for row in rows}) != 3:
                raise HTTPException(409, '同じ動画は複数のカメラに使えません。同時撮影の別の3本を選んでください')
            sources = []
            for name, sha in rows:
                source, local = self.prepare_upload(name, sha)
                material = self.engine.store.enqueue(sha, source, local, automatic=False,
                    dedupe_key='mobile-material:' + sha, material_only=True)
                sources.append(material['id'])
            job = self.engine.store.multicam(sources, request_key=identity, mobile_auto=True, fixed_template=template, reuse_mode='unused_only' if smart_reuse else None)
        self.engine.changed.set()
        return job


    def saved_materials(self):
        from .reuse_history import history_snapshot
        past = history_snapshot(self.engine.config.history_db, syncs=self.engine.known_syncs())
        rows, result, seen = self.engine.store.list(), [], set()
        valid = {}
        for job in rows:
            if job['settings'].get('multicam') or not job['local_path']:
                continue
            path = Path(job['local_path'])
            if path.is_symlink() or not path.is_file() or path.resolve().parent != self.engine.config.vault.resolve():
                continue
            valid[job['id']] = job
            if job['sha256'] not in seen:
                seen.add(job['sha256'])
                ranges = past.get(job['sha256'], [])
                result.append({'id':job['id'], 'kind':'single', 'name':Path(job['source_path']).name,
                               'used_seconds':sum(hi-lo for lo,hi in ranges)/30,
                               'used_ranges':[[lo/30,hi/30] for lo,hi in ranges]})
        # Fully received uploads are selectable even if the user never started
        # an edit. Promotion to the verified vault happens only on explicit use.
        with self.db() as db:
            uploads = db.execute('SELECT id,name,sha FROM uploads ORDER BY rowid DESC').fetchall()
        for key,name,sha in uploads:
            path = self.directory / name
            if sha in seen or path.is_symlink() or not path.is_file() or path.resolve().parent != self.directory.resolve():
                continue
            seen.add(sha)
            ranges = past.get(sha, [])
            result.append({'id':key, 'kind':'single', 'name':Path(name).name,
                           'used_seconds':sum(hi-lo for lo,hi in ranges)/30,
                           'used_ranges':[[lo/30,hi/30] for lo,hi in ranges]})
        for job in rows:
            group = job['settings'].get('multicam')
            if not group or len(group['source_ids']) != 3 or not job['settings'].get('multicam_approved'):
                continue
            if not all(key in valid for key in group['source_ids']):
                continue
            sync = self.engine.config.jobs / job['id'] / 'sync.json'
            if sync.is_file() and not sync.is_symlink() and hashlib.sha256(sync.read_bytes()).hexdigest() == job['settings'].get('multicam_sync_sha256'):
                result.append({'id':job['id'], 'kind':'multicam', 'name':'同期済み3カメラ '+job['id'][:6]})
        return result

    def resolve_saved(self, value):
        from .ingest import digest
        try:
            original = self.engine.store.get(value.material_id)
        except KeyError:
            with self.db() as db:
                row = db.execute('SELECT name,sha FROM uploads WHERE id=?', (value.material_id,)).fetchone()
            if row is None:
                raise HTTPException(404, '保存素材が見つかりません') from None
            source, local = self.prepare_upload(*row)
            original = self.engine.store.enqueue(row[1], source, local, automatic=False,
                dedupe_key='mobile-material:'+row[1], material_only=True)
        group = original['settings'].get('multicam')
        if group and not any(item['id'] == value.material_id for item in self.saved_materials()):
            raise HTTPException(409, '保存素材が見つからないか、元動画または同期情報が利用できません')
        if not group and not original['local_path']:
            raise HTTPException(409, '取り込み済みの保存素材を選んでください')
        if group and not value.simultaneous:
            raise HTTPException(422, '同時撮影した3カメラであることを確認してください')
        sources = group['source_ids'] if group else [original['id']]
        for key in sources:
            row = self.engine.store.get(key)
            path = Path(row['local_path'])
            if path.is_symlink() or not path.is_file() or path.resolve().parent != self.engine.config.vault.resolve() or digest(path) != row['sha256']:
                raise HTTPException(409, '保存した元動画が変更されています。編集を停止しました')
        return original, sources

    def register_saved(self, value):
        original, sources = self.resolve_saved(value)
        group = original['settings'].get('multicam')
        template = self.templates.get(value.template_id) if value.template_id else None
        identity = 'saved-unused:' + hashlib.sha256(json.dumps([value.request_id,value.material_id,value.template_id]).encode()).hexdigest()
        if group:
            job = self.engine.store.multicam(sources, request_key=identity, mobile_auto=True, fixed_template=template, reuse_mode='unused_only')
        else:
            settings = {**self.engine.store.settings(), 'reuse_mode':'unused_only', **({'seconds':template['seconds'], 'fixed_template':template} if template else {})}
            job = self.engine.store.enqueue(original['sha256'], original['source_path'], original['local_path'],
                automatic=False, parent=original['id'], settings=settings, dedupe_key=identity)
        self.engine.changed.set()
        return job


    def create_batch(self, value):
        request = value.model_dump()
        existing = self.engine.store.batch_by_request(value.request_id)
        if existing:
            if existing['request'] != request:
                raise HTTPException(409, '同じ一括生成の識別子で条件を変更できません。新しく開始してください')
            return existing
        original, sources = self.resolve_saved(value)
        group = original['settings'].get('multicam')
        settings = {**self.engine.store.settings(), 'seconds':value.seconds, 'bgm':value.music, 'reuse_mode':'unused_only'}
        from .pipeline_config import validate_settings
        validate_settings(settings)
        if value.template_id:
            settings['fixed_template'] = self.templates.get(value.template_id)
        if value.music:
            path = self.engine.config.music / value.music
            if path.is_symlink() or not path.is_file() or path.resolve().parent != self.engine.config.music.resolve():
                raise HTTPException(409, 'MUSICフォルダに指定した音楽がありません')
            from .ingest import digest, fingerprint
            before = fingerprint(path)
            settings['batch_music_sha256'] = digest(path)
            if fingerprint(path) != before:
                raise HTTPException(409, '音楽を書き込み中です。完了後に登録してください')
        if group:
            settings['multicam'] = {'source_ids':sources, 'master':0, 'offsets':None,
                'external_start':value.music_start_seconds if value.music else None, 'mobile_auto':True}
            settings['multicam_approved'] = False
        elif value.music_start_seconds != 0:
            raise HTTPException(422, '1本編集の音楽開始位置は先頭のみです')
        result = self.engine.store.create_batch(sources, settings, request, value.count)
        self.engine.changed.set()
        return result


class SavedEdit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    material_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    request_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    template_id: str | None = Field(default=None, pattern=r'^[a-f0-9]{32}$')
    simultaneous: StrictBool = False


class BatchEdit(SavedEdit):
    count: int = Field(default=10, strict=True, ge=1, le=50)
    seconds: Literal[15,30,45,60,75,90] = 15
    music: str | None = Field(default=None, max_length=255)
    music_start_seconds: float = Field(default=0, ge=0, le=86400, allow_inf_nan=False)


class MulticamUploads(BaseModel):
    model_config = ConfigDict(extra='forbid')
    upload_ids: list[str] = Field(min_length=3, max_length=3)
    simultaneous: StrictBool
    smart_reuse: StrictBool = False
    template_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class TemplateName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)


def validate_upload(path):
    try:
        result = subprocess.run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-f', 'mov',
                                 '-show_streams', '-show_format', '-of', 'json', str(path)],
                                capture_output=True, timeout=60, check=True)
        data = json.loads(result.stdout)
        if not any(s.get('codec_type') == 'video' for s in data.get('streams', [])):
            raise ValueError('no video')
        duration = float(data.get('format', {}).get('duration', 0))
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('no duration')
    except (subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise HTTPException(422, '有効なMP4/MOV動画を確認できません') from exc


def install_mobile(app, engine, options):
    mobile = app.state.mobile = Mobile(engine, options)

    @app.get('/mobile')
    def redirect():
        return RedirectResponse('/mobile/')

    @app.get('/mobile/')
    def page():
        return FileResponse(WEB / 'index.html')

    @app.get('/mobile/viral')
    def viral_page():
        return FileResponse(WEB.parent / 'viral.html')

    @app.get('/mobile/multicam')
    def multicam_page():
        return FileResponse(WEB.parent / 'index.html')

    @app.get('/mobile/{asset}')
    def asset(asset: str):
        types = {'app.js': 'application/javascript', 'client.js': 'application/javascript', 'sw.js': 'application/javascript', 'style.css': 'text/css',
                 'manifest.webmanifest': 'application/manifest+json', 'icon-192.png': 'image/png', 'icon-512.png': 'image/png'}
        if asset not in types:
            raise HTTPException(404)
        return FileResponse(WEB / asset, media_type=types[asset])

    @app.post('/mobile/api/login')
    async def login(request: Request):
        return await mobile.login(request)

    @app.get('/mobile/api/session')
    def session(request: Request):
        return {'csrf_token': mobile.session(request)[1], 'max_upload_bytes': options.max_upload_bytes}

    @app.post('/mobile/api/logout')
    def logout(request: Request):
        with mobile.session_lock:
            mobile.sessions.pop(hashlib.sha256(request.cookies.get(COOKIE, '').encode()).hexdigest(), None)
        response = JSONResponse({'logged_out': True})
        response.delete_cookie(COOKIE, path='/', secure=options.remote, httponly=True, samesite='strict')
        return response

    @app.get('/mobile/api/jobs')
    def jobs():
        return [mobile_job(j) for j in engine.store.list() if j['status'] != 'material']

    @app.get('/mobile/api/status')
    def status():
        return {'worker_alive': bool(engine.thread and engine.thread.is_alive()), 'last_error': engine.last_error}

    @app.post('/mobile/api/uploads', status_code=201)
    async def upload(request: Request):
        return await mobile.upload(request)

    @app.post('/mobile/api/uploads/{key}/jobs')
    def register(key: str, template_id: str | None = None, smart_reuse: bool = False):
        try:
            return mobile_job(mobile.register(key, template_id, smart_reuse))
        except OSError as exc:
            raise HTTPException(507 if exc.errno in {errno.ENOSPC, errno.EDQUOT} or '容量不足' in str(exc) else 503,
                                '登録用の保存容量またはローカルストレージを確認してください') from exc

    @app.get('/mobile/api/materials')
    def saved_materials():
        return mobile.saved_materials()

    @app.post('/mobile/api/reuse')
    async def saved_edit(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 2048:
                raise HTTPException(413, '保存素材の要求が大きすぎます')
        try:
            value = SavedEdit.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, '保存素材と編集の識別子を確認してください') from None
        return mobile_job(await run_in_threadpool(mobile.register_saved, value))

    @app.get('/mobile/api/music')
    def music():
        folder = engine.config.music
        if folder.is_symlink() or not folder.is_dir():
            return []
        return sorted(p.name for p in folder.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() in ('.mp3','.wav'))

    @app.get('/mobile/api/batches')
    def batches():
        return engine.store.batches()

    @app.post('/mobile/api/batches', status_code=201)
    async def create_batch(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 4096:
                raise HTTPException(413, '一括生成の要求が大きすぎます')
        try:
            value = BatchEdit.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, '保存素材・本数（1〜50）・尺・音楽の指定を確認してください') from None
        try:
            return await run_in_threadpool(mobile.create_batch, value)
        except OSError as exc:
            raise HTTPException(507 if exc.errno in (errno.ENOSPC,errno.EDQUOT) else 503, '保存容量とローカル素材を確認してください') from exc

    @app.get('/mobile/api/templates')
    def templates():
        return mobile.templates.list()

    @app.post('/mobile/api/jobs/{key}/templates', status_code=201)
    async def save_template(key: str, request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 1024:
                raise HTTPException(413, 'テンプレート名の要求が大きすぎます')
        try:
            value = TemplateName.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, 'テンプレート名を1〜80文字で入力してください') from None
        def save():
            job = engine.store.get(key)
            if job['status'] != 'completed':
                raise HTTPException(409, '完成した動画からだけテンプレートを保存できます')
            folder = engine.artifacts(key)
            path = folder / 'edit_plan.json'
            if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
                raise HTTPException(409, '完成した編集プランが見つかりません')
            if path.stat().st_size > 8 * 1024 ** 2:
                raise HTTPException(413, '編集プランが大きすぎます')
            plan = json.loads(path.read_text(encoding='utf-8'))
            analysis_path = folder / 'audio-analysis.json'
            if analysis_path.is_file() and not analysis_path.is_symlink() and analysis_path.stat().st_size <= 8 * 1024 ** 2:
                analysis = json.loads(analysis_path.read_text(encoding='utf-8'))
                if analysis.get('status') == 'ok':
                    plan['music_analysis'] = analysis
            return mobile.templates.save(value.name, plan, source_job_id=key)
        return await run_in_threadpool(save)

    @app.post('/mobile/api/multicam')
    async def multicam(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 2048:
                raise HTTPException(413, '登録要求が大きすぎます')
        try:
            value = MulticamUploads.model_validate_json(body)
        except ValidationError:
            raise HTTPException(422, '同時撮影した3本の動画と確認が必要です') from None
        if not value.simultaneous:
            raise HTTPException(422, '同時撮影した3本だけに対応しています。別撮りは未対応です')
        try:
            return mobile_job(await run_in_threadpool(mobile.register_multicam, value.upload_ids, value.template_id, value.smart_reuse))
        except OSError as exc:
            raise HTTPException(507 if exc.errno in {errno.ENOSPC, errno.EDQUOT} else 503,
                                '保存容量またはローカルストレージを確認してください') from exc

    @app.get('/mobile/api/jobs/{key}/sync')
    def sync_report(key: str):
        job = engine.store.get(key)
        if not job['settings'].get('multicam'):
            raise HTTPException(404, '3本編集のジョブではありません')
        path = engine.jobdir(key) / 'sync.json'
        if path.is_symlink() or not path.is_file():
            raise HTTPException(409, '同期結果はまだありません。編集状態とエラーを確認してください')
        report = json.loads(path.read_text(encoding='utf-8'))
        fields = ('id', 'method', 'offset_seconds', 'offset_frames', 'quantization_error_ms',
                  'confidence', 'competing_score', 'drift_residual_seconds')
        return {'cameras': [{name: camera[name] for name in fields} for camera in report['cameras']],
                'warnings': report['warnings'], 'analysis_limit_seconds': report['analysis_limit_seconds']}

    @app.get('/mobile/api/jobs/{key}/xml')
    def xml(key: str):
        job = engine.store.get(key)
        if job['status'] != 'completed':
            raise HTTPException(409, '完成したジョブだけXMLを保存できます')
        folder = engine.artifacts(key)
        path = folder / 'timeline.xml'
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            raise HTTPException(404, '編集用XMLがありません')
        return FileResponse(path, media_type='application/xml', filename='lnzard-' + key + '.xml', content_disposition_type='attachment')

    @app.get('/mobile/api/jobs/{key}/preview')
    @app.get('/mobile/api/jobs/{key}/download')
    def video(key: str, request: Request):
        job = engine.store.get(key)
        if job['status'] != 'completed':
            raise HTTPException(409, '完成したジョブだけ再生できます')
        folder = engine.artifacts(key)
        path = folder / 'final.mp4'
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            raise HTTPException(404, '完成動画がありません')
        return FileResponse(path, media_type='video/mp4', filename='lnzard-' + key + '.mp4',
                            content_disposition_type='attachment' if request.url.path.endswith('/download') else 'inline')


def mobile_job(job):
    return {**{k: job[k] for k in ('id', 'status', 'stage', 'error', 'created_at')},
            'kind': 'multicam' if job['settings'].get('multicam') else 'single',
            **({'batch': {k:job['settings'][k] for k in ('batch_id','batch_index','batch_count')}} if job['settings'].get('batch_id') else {}),
            **({'template': {k: job['settings']['fixed_template'].get(k) for k in ('id', 'name', 'version', 'source_job_id')}} if job['settings'].get('fixed_template') else {})}
