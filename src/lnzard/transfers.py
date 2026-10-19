"""Local filesystem transfers only. No claim about Drive's remote sync state."""
import json
import os
from pathlib import Path
import shutil
import uuid

from .ingest import digest, fingerprint


def fsync_dir(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def verified_copy(source, target, *, temporary_dir=None, retain_partial=False, expected_sha=None, private_staging=False):
    source, target = Path(source), Path(target)
    before = fingerprint(source)
    sha = digest(source)
    if expected_sha is not None and sha != expected_sha:
        raise ValueError("コピー開始前に入力が変更されました")
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_file() or digest(target) != sha:
            raise ValueError(f"既存の別データを上書きしません: {target}")
        if fingerprint(source) != before:
            raise ValueError("コピー確認中に入力が変更されました")
        return sha
    part = Path(temporary_dir or target.parent) / f".{target.name}.{uuid.uuid4().hex}.part"
    # Retain this transfer's partial file on failure for diagnosis.
    with source.open("rb") as inp, part.open("xb") as out:
        shutil.copyfileobj(inp, out, 1024 * 1024)
        out.flush()
        os.fsync(out.fileno())
    if fingerprint(source) != before or digest(part) != sha or digest(source) != sha:
        raise ValueError("コピーのハッシュ照合に失敗しました")
    if private_staging:
        # The caller has just created this unique private transfer directory.
        # File Provider filesystems may not implement hard links; rename works
        # without requiring hard-link support in the Drive destination.
        os.rename(part, target)
    else:
        os.link(part, target)
    fsync_dir(target.parent)
    if not retain_partial and part.exists():
        part.unlink()
    return sha


def verify_bundle(folder, job_id, sources):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("出力フォルダが不正です")
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("job_id") != job_id or set(manifest.get("files", {})) != set(sources):
        raise ValueError("出力のマニフェストがジョブと一致しません")
    for name, source in sources.items():
        target = folder / name
        if target.is_symlink() or not target.is_file() or digest(target) != digest(source) or manifest["files"][name] != digest(target):
            raise ValueError(f"出力転送の検証に失敗しました: {name}")
    return manifest


def publish_bundle(output_dir, job_id, sources):
    target = output_dir / job_id
    if target.exists() or target.is_symlink():
        verify_bundle(target, job_id, sources)
        return target
    staging_root = output_dir / ".lnzard-staging"
    if staging_root.is_symlink():
        raise ValueError("転送一時フォルダにシンボリックリンクは使えません")
    staging_root.mkdir(exist_ok=True)
    stage = staging_root / (job_id + "-" + uuid.uuid4().hex)
    stage.mkdir()
    hashes = {name: verified_copy(source, stage / name, private_staging=True) for name, source in sources.items()}
    manifest = {"job_id": job_id, "files": hashes, "transfer_status": "local_copy_complete", "remote_sync": "unverified"}
    with (stage / "manifest.json").open("x", encoding="utf-8") as out:
        json.dump(manifest, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    verify_bundle(stage, job_id, sources)
    fsync_dir(stage)
    if target.exists() or target.is_symlink():
        raise FileExistsError("出力先が別の処理で作成されました")
    os.rename(stage, target)
    fsync_dir(output_dir)
    return target
