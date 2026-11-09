from contextlib import asynccontextmanager
import hmac
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .ingest import digest
from .pipeline import Pipeline
from .pipeline_config import validate_settings

WEB = Path(__file__).parent / "web"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    seconds: Literal[15, 30, 45, 60, 75, 90]
    bgm: str | None = None
    reuse_mode: Literal["prefer_unused", "allow_reuse", "ignore_history"] = "prefer_unused"
    rights: dict = Field(default_factory=dict)


class MulticamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source_ids: list[str] = Field(min_length=3, max_length=16)
    master: int = Field(default=0, ge=0, le=15)
    offsets: list[float | None] | None = None
    bgm: str | None = None
    external_start: float | None = Field(default=None, ge=0)


def create_app(config, *, start_worker=True, mobile_options=None):
    from .mobile import MobileOptions, install_mobile
    mobile_options = mobile_options or MobileOptions.from_env()

    engine = Pipeline(config)
    token = secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(app):
        if start_worker:
            engine.start()
        try:
            yield
        finally:
            if start_worker:
                engine.stop()

    app = FastAPI(title="L-Nzard AI VIDEO EDITOR", lifespan=lifespan, docs_url=None, redoc_url=None)
    from .viral_api import router as viral_router
    app.include_router(viral_router(config.local_root / "viral"))
    app.state.pipeline = engine
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "[::1]", *mobile_options.hosts])

    @app.middleware("http")
    async def local_safety(request: Request, call_next):
        if request.url.path.startswith("/mobile") or mobile_options.remote:
            return await app.state.mobile.safety(request, call_next)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if (origin and origin.rstrip("/") != str(request.base_url).rstrip("/")) or not hmac.compare_digest(request.headers.get("x-lnzard-token", ""), token):
                return JSONResponse({"detail": "操作用トークンが一致しません。画面を再読み込みしてください"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; media-src 'self'; frame-ancestors 'none'"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(KeyError)
    async def not_found(request, exc):
        return JSONResponse({"detail": "ジョブが見つかりません"}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(sqlite3.Error)
    async def db_error(request, exc):
        engine.log.exception("ジョブAPIのDBエラー")
        return JSONResponse({"detail": "ジョブDBにアクセスできません。ローカルログを確認してください"}, status_code=503)

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/session")
    def session(request: Request):
        if mobile_options.remote:
            return {"csrf_token": app.state.mobile.session(request)[1]}
        return {"csrf_token": token}

    @app.get("/api/jobs")
    def jobs():
        return [job for job in engine.store.list() if job['status'] != 'material']

    @app.get("/api/materials")
    def materials():
        seen, result = set(), []
        for job in engine.store.list():
            if job['local_path'] and not job['settings'].get('multicam') and job['sha256'] not in seen:
                seen.add(job['sha256'])
                result.append({'id': job['id'], 'name': Path(job['source_path']).name, 'sha256': job['sha256']})
        return result

    @app.post("/api/jobs/multicam")
    def multicam(value: MulticamRequest):
        job = engine.store.multicam(value.source_ids, master=value.master, offsets=value.offsets,
                                    bgm=value.bgm, external_start=value.external_start)
        engine.changed.set()
        return job

    @app.post("/api/jobs/{key}/start-multicam")
    def start_multicam(key: str):
        sync = engine.jobdir(key) / 'sync.json'
        if sync.is_symlink() or not sync.is_file():
            raise ValueError('確認可能な同期結果がありません')
        job = engine.store.approve_multicam(key, digest(sync))
        engine.changed.set()
        return job

    @app.get("/api/jobs/{key}")
    def detail(key: str):
        job = engine.store.get(key)
        warnings = []
        plan = engine.artifacts(key) / "edit_plan.json"
        if plan.exists():
            warnings = json.loads(plan.read_text(encoding="utf-8")).get("warnings", [])
        sync = engine.jobdir(key) / 'sync.json'
        return {"job": job, "events": engine.store.events(key), "warnings": warnings,
                'sync': json.loads(sync.read_text(encoding='utf-8')) if sync.is_file() else None}

    @app.get("/api/jobs/{key}/preview")
    def preview(key: str):
        engine.store.get(key)
        folder = engine.artifacts(key)
        video = folder / "final.mp4"
        if video.is_symlink() or video.resolve().parent != folder.resolve() or not video.is_file():
            raise HTTPException(404, "プレビューできるMP4はまだありません")
        return FileResponse(video, media_type="video/mp4")

    @app.post("/api/jobs/{key}/retry")
    def retry(key: str):
        job = engine.store.retry(key)
        engine.unsupported_done.pop(Path(job["source_path"]), None)
        engine.changed.set()
        return job

    @app.post("/api/jobs/{key}/reedit")
    def reedit(key: str):
        job = engine.store.reedit(key)
        engine.changed.set()
        return job

    @app.get("/api/settings")
    def get_settings():
        return engine.store.settings()

    @app.put("/api/settings")
    def settings(value: Settings):
        data = value.model_dump()
        validate_settings(data)
        return engine.store.set_settings(data)

    @app.get("/api/music")
    def music():
        folder = config.music
        if folder.is_symlink() or not folder.is_dir():
            return []
        return sorted(p.name for p in folder.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() in {".mp3", ".wav"})

    @app.get("/api/status")
    def status():
        return {"storage": engine.storage(), "last_error": engine.last_error, "worker_alive": bool(engine.thread and engine.thread.is_alive()),
                "output_folder": str(config.output), "sync_notice": "OUTPUTのローカルコピー完了とGoogle Driveのリモート同期完了は別です。同期状況はDrive for desktopで確認してください。"}

    @app.post("/api/rescan")
    def rescan():
        engine.changed.set()
        return {"scheduled": True}

    @app.post("/api/open-output")
    def open_output():
        config.check_drive()
        if sys.platform != "darwin":
            raise HTTPException(409, "フォルダを開く操作はMac実機で使用してください")
        subprocess.Popen(["open", str(config.output)])
        return {"opened": True}

    install_mobile(app, engine, mobile_options)
    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
