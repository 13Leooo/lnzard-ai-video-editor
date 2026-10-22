"""Isolated Studio routes. Existing CSRF/origin/host protection applies."""
from pathlib import Path
import subprocess

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from .viral import compare_reports, make_style
from .viral_store import ViralStore


class Reference(BaseModel):
    model_config = ConfigDict(extra='forbid')
    filename: str = Field(max_length=1024)
    metadata: dict = Field(default_factory=dict)
    text_annotations: list[dict] | None = None


class Selection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=100)


def router(root):
    store = ViralStore(root)
    routes = APIRouter()

    @routes.get('/viral')
    def page():
        return FileResponse(Path(__file__).parent / 'web' / 'viral.html')

    @routes.get('/api/viral')
    def listing():
        return {'reports': store.list(), 'reference_folder': str(store.inputs),
                'files': sorted(p.name for p in store.inputs.iterdir() if p.is_file() and not p.is_symlink())}

    @routes.post('/api/viral/analyze')
    def analyze(data: Reference):
        path = (store.inputs / data.filename).resolve()
        if path.parent != store.inputs.resolve() or not path.is_file() or (store.inputs / data.filename).is_symlink():
            raise HTTPException(400, '専用referencesフォルダ直下のローカル動画を選択してください')
        try:
            return store.analyze(path, data.metadata, data.text_annotations)
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(422, f'解析失敗: {type(exc).__name__}: {exc}') from exc

    @routes.get('/api/viral/{key}')
    def detail(key: str):
        return store.get(key)

    @routes.post('/api/viral/compare')
    def compare(data: Selection):
        return compare_reports([store.get(key) for key in data.ids])

    @routes.post('/api/viral/style')
    def style(data: Selection):
        return make_style([store.get(key) for key in data.ids])

    return routes
