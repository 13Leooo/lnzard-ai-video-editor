"""Single-worker, restartable Drive-desktop pipeline. No Google API required."""
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import shutil
import threading
import time
import uuid

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from .audio import analyze_audio, save_report
from .compatibility import prepare_plan
from .config import Config
from .edit_plan import build_plan, validate_plan
from .ingest import Ingestor, digest, fingerprint
from .jobs import JobStore
from .multicam import synchronize, build_multicam_plan
from .premiere_xml import export_xml, validate_xml
from .render import render_plan, validate_rendered_output
from .reuse_history import identify_source, record_completed_usage, history_snapshot, verify_unused
from .transfers import publish_bundle, verified_copy
from .video import probe_media


class NotReady(Exception):
    pass


class PipelineIngestor(Ingestor):
    def __init__(self, owner):
        self.owner = owner
        self.active_job = None
        c = owner.config
        super().__init__(Config(c.inbox, c.vault, c.state / "ingest", c.stable_seconds, c.scan_interval), clock=owner.clock)

    def record(self, path, status, detail):
        super().record(path, status, detail)
        if status == "error" and self.active_job:
            self.owner.fail(self.active_job, "ingesting", detail)

    def ingest(self, source, expected):
        job = None
        try:
            if fingerprint(source) != expected:
                return False
            sha = digest(source)
            if fingerprint(source) != expected:
                return False
            job = self.owner.store.enqueue(sha, source)
            if job["local_path"]:
                local = Path(job["local_path"])
                if local.is_file() and not local.is_symlink() and digest(local) == sha:
                    return True
            if job["status"] == "failed":
                return False
            self.owner.ensure_space(expected[2] * 3)
            temporary = self.owner.jobdir(job["id"]) / "tmp" / ("ingest-" + uuid.uuid4().hex)
            temporary.mkdir(parents=True)
            self.active_job = job["id"]
            okay = super().ingest(source, expected, temporary_dir=temporary, retain_temporary=True)
            if okay:
                row = self.db.execute("SELECT destination FROM videos WHERE sha256=?", (sha,)).fetchone()
                self.owner.store.ingested(job["id"], row[0])
            return okay
        except Exception as exc:
            if job:
                self.owner.fail(job["id"], "ingesting", str(exc))
            else:
                self.owner.last_error = str(exc)
                self.owner.log.exception("入力確認に失敗: %s", source)
            return False
        finally:
            self.active_job = None


class Pipeline:
    def __init__(self, config, *, clock=time.monotonic):
        config.prepare()
        self.config, self.clock = config, clock
        self.store = JobStore(config)
        self.log = logging.getLogger("lnzard.pipeline." + str(config.local_root))
        self.log.setLevel(logging.INFO)
        if not self.log.handlers:
            handler = RotatingFileHandler(config.state / "pipeline.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            self.log.addHandler(handler)
        self.last_error = None
        self.lock = None
        self.ingestor = None
        self.observer = None
        self.thread = None
        self.stopped, self.changed = threading.Event(), threading.Event()
        self.seen = {}
        self.unsupported_done = {}

    def jobdir(self, key):
        if len(key) != 32 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("ジョブIDが不正です")
        path = self.config.jobs / key
        path.mkdir(exist_ok=True)
        if path.is_symlink() or path.resolve().parent != self.config.jobs.resolve():
            raise ValueError("ジョブ保存先が不正です")
        return path

    def acquire(self):
        if self.lock is not None:
            raise ValueError("このパイプラインは起動済みです")
        lock = (self.config.state / "pipeline.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise ValueError("同じローカル保管庫のパイプラインが既に起動しています")
        self.lock = lock
        try:
            self.store.recover()
        except Exception:
            self.lock.close()
            self.lock = None
            raise

    def close(self):
        if self.observer:
            self.observer.stop()
            self.observer.join()
            self.observer = None
        if self.ingestor:
            self.ingestor.close()
            self.ingestor = None
        if self.lock:
            self.lock.close()
            self.lock = None

    def start(self):
        self.acquire()
        self.stopped.clear()
        self.thread = threading.Thread(target=self._run, daemon=True, name="lnzard-pipeline")
        self.thread.start()

    def stop(self):
        self.stopped.set()
        self.changed.set()
        if self.thread:
            self.thread.join(timeout=10)
        # A still-running worker retains the process lock until it exits. launchd
        # may terminate the process; recovery uses the persisted checkpoints.

    def _run(self):
        try:
            while not self.stopped.is_set():
                try:
                    if self.observer is None and self.config.inbox.is_dir():
                        owner = self
                        class Events(FileSystemEventHandler):
                            def on_any_event(self, event):
                                owner.changed.set()
                        observer = Observer()
                        try:
                            observer.schedule(Events(), str(self.config.inbox), recursive=True)
                            observer.start()
                            self.observer = observer
                        except OSError:
                            self.log.exception("watchdog開始失敗。定期スキャンを継続")
                            if observer.is_alive():
                                observer.stop()
                                observer.join()
                    self.tick()
                except Exception as exc:
                    self.last_error = str(exc)
                    self.log.exception("監視ループエラー。次回スキャンを継続")
                self.changed.wait(self.config.scan_interval)
                self.changed.clear()
        finally:
            self.close()

    def ensure_space(self, extra=0, *, output=False):
        reserve = int(self.config.min_free_gb * 1024 ** 3)
        paths = [self.config.local_root]
        if output:
            self.config.check_drive()
            paths.append(self.config.output)
        for path in paths:
            if shutil.disk_usage(path).free < reserve + extra:
                raise OSError(f"ディスク容量不足: {path}（必要な作業容量と空き容量予約を確保できません）")

    def ready(self, path):
        current = fingerprint(path)
        old = self.seen.get(path)
        if old is None or old[0] != current:
            self.seen[path] = (current, self.clock())
            return False
        return self.clock() - old[1] >= self.config.stable_seconds

    def scan(self):
        self.config.check_drive()
        for path in self.config.music.iterdir():
            if path.suffix.lower() in {".mp3", ".wav"} and not path.is_symlink() and path.is_file():
                self.ready(path)
        if self.ingestor is None:
            self.ingestor = PipelineIngestor(self)
        self.ingestor.scan()
        for path in self.config.inbox.rglob("*"):
            if path.suffix.lower() not in {".avi", ".mkv", ".webm", ".m4v", ".mp3", ".wav"} or not path.is_file() or path.is_symlink():
                continue
            if self.ready(path) and self.unsupported_done.get(path) != fingerprint(path):
                sha = digest(path)
                job = self.store.enqueue(sha, path)
                if job["status"] == "waiting":
                    self.fail(job["id"], "ingesting", "INBOXはMP4/MOV専用です。BGMはMUSICへ配置してください")
                self.unsupported_done[path] = fingerprint(path)
        self.last_error = None

    def tick(self):
        if self.lock is None:
            raise RuntimeError("パイプラインの排他ロックが必要です")
        self.scan()
        job = self.store.claim()
        if job:
            self.process(job)
        return job

    def _music_source(self, job, directory):
        bgm = job["settings"].get("bgm")
        if bgm is None:
            return Path(job["local_path"])
        checkpoint = directory / "music-source.json"
        if checkpoint.exists():
            data = json.loads(checkpoint.read_text(encoding="utf-8"))
            path = Path(data["path"])
            if path.resolve().parent != self.config.music_vault.resolve() or path.is_symlink() or digest(path) != data["sha256"]:
                raise ValueError("保存済みBGMが変更されています")
            if job['settings'].get('batch_music_sha256') and data['sha256'] != job['settings']['batch_music_sha256']:
                raise ValueError('一括生成の音楽が登録時から変更されています')
            return path
        source = self.config.music / bgm
        if source.is_symlink() or not source.is_file() or source.resolve().parent != self.config.music.resolve():
            raise ValueError(f"指定BGMが見つかりません: {bgm}")
        if not self.ready(source):
            raise NotReady("BGMの書き込み完了を待っています")
        self.ensure_space(source.stat().st_size * 3)
        sha = digest(source)
        if job['settings'].get('batch_music_sha256') and sha != job['settings']['batch_music_sha256']:
            raise ValueError('一括生成の音楽が登録時から変更されています')
        target = self.config.music_vault / (sha + source.suffix.lower())
        temporary = directory / "tmp" / ("music-" + uuid.uuid4().hex)
        temporary.mkdir(parents=True)
        verified_copy(source, target, temporary_dir=temporary, retain_partial=True, expected_sha=sha)
        save_report({"path": str(target), "sha256": sha}, checkpoint)
        return target

    def fail(self, key, stage, error, *, stop_batch=False):
        self.store.change(key, status="failed", stage=stage, error=error, stop_batch=stop_batch)
        self.log.error("job=%s stage=%s %s", key, stage, error)
        try:
            self.config.check_drive()
            job = self.store.get(key)
            report = {"job_id": key, "stage": stage, "error": error, "attempt": job["attempt"], "source_path": job["source_path"]}
            name = f"{key}-attempt-{job['attempt']}-{uuid.uuid4().hex[:8]}.json"
            save_report(report, self.config.failed / name)
        except Exception:
            self.log.exception("FAILEDへのエラー情報保存失敗（ジョブDBのエラーは保持）")

    def known_syncs(self, required_shas=()):
        result = []
        for job in self.store.list():
            expected = job['settings'].get('multicam_sync_sha256')
            if not expected or not job['settings'].get('multicam_approved'):
                continue
            path = self.config.jobs / job['id'] / 'sync.json'
            if path.is_file() and not path.is_symlink() and digest(path) == expected:
                result.append(json.loads(path.read_text(encoding='utf-8')))
            elif required_shas:
                try:
                    related = {self.store.get(key)['sha256'] for key in job['settings']['multicam']['source_ids']}
                except KeyError:
                    raise ValueError('保存済み3カメラの素材情報が不足し、安全な重複判定ができません') from None
                if related.intersection(required_shas):
                    raise ValueError('保存済み3カメラの同期情報が見つからないか変更されています。安全な重複判定ができないため停止しました')
        return result

    def process(self, job):
        key = job["id"]
        stage = "analyzing"
        directory = self.jobdir(key)
        temporary = directory / "tmp" / f"attempt-{job['attempt']}"
        temporary.mkdir(parents=True, exist_ok=True)
        try:
            self.config.check_drive()
            source = Path(job["local_path"])
            if source.is_symlink() or source.resolve().parent != self.config.vault.resolve() or digest(source) != job["sha256"]:
                raise ValueError("ローカル元素材が見つからないか変更されています")
            self.ensure_space(source.stat().st_size * 3 + job["settings"]["seconds"] * 8_000_000, output=True)
            analysis_path = directory / "audio-analysis.json"
            plan_path = directory / "edit_plan.json"
            mp4, xml = directory / "final.mp4", directory / "timeline.xml"
            multicam = job['settings'].get('multicam')
            strict = job['settings']['reuse_mode'] == 'unused_only'
            required = {self.store.get(i)['sha256'] for i in multicam['source_ids']} if multicam else {job['sha256']}
            syncs = self.known_syncs(required) if strict else []
            usage = history_snapshot(self.config.history_db, syncs=syncs) if strict else None
            sync = None
            if multicam:
                rows = [self.store.get(i) for i in multicam['source_ids']]
                files = [Path(r['local_path']) for r in rows]
                for path, row in zip(files, rows):
                    if path.is_symlink() or path.resolve().parent != self.config.vault.resolve() or digest(path) != row['sha256']:
                        raise ValueError('マルチカメラのローカル素材が変更されています')
                sync_path = directory / 'sync.json'
                if not sync_path.exists() or (multicam.get('mobile_auto') and not job['settings'].get('multicam_approved')):
                    self.ensure_space(16 * 1024 ** 2)
                    sync = synchronize(files, multicam.get('offsets'), work_dir=temporary)
                    save_report(sync, sync_path)
                else:
                    sync = json.loads(sync_path.read_text(encoding='utf-8'))
                    for item in sync['cameras']:
                        identify_source(item)
                    if [c['sha256'] for c in sync['cameras']] != [r['sha256'] for r in rows]:
                        raise ValueError('同期結果と選択素材が一致しません')
                if job['settings'].get('multicam_approved') and job['settings'].get('multicam_sync_sha256') != digest(sync_path):
                    raise ValueError('確認後に同期結果が変更されています。新しいグループで同期し直してください')
                if not job['settings'].get('multicam_approved'):
                    self.store.change(key, status='awaiting_sync', stage='sync_review')
                    if multicam.get('mobile_auto'):
                        # Only freshly validated audio synchronization is eligible. Never
                        # substitute a manual offset or relax the existing confidence checks.
                        methods = [camera['method'] for camera in sync['cameras']]
                        if len(rows) != 3 or methods != ['reference', 'audio_correlation', 'audio_correlation']:
                            raise ValueError('3本の音声同期を自動確認できません。同時撮影の音声付き動画を選び直してください')
                        self.store.approve_multicam(key, digest(sync_path))
                        self.changed.set()
                    return
            if not plan_path.exists():
                music = files[multicam['master']] if multicam and job['settings'].get('bgm') is None else self._music_source(job, directory)
                if not analysis_path.exists():
                    duration = probe_media(music)["audio_duration_seconds"]
                    self.ensure_space(int(duration * 44100) + job["settings"]["seconds"] * 8_000_000)
                    report = analyze_audio(music, work_dir=temporary)
                    if report["status"] == "error":
                        save_report(report, temporary / "audio-error.json")
                        raise ValueError(report.get("error", "音楽解析失敗"))
                    save_report(report, analysis_path)
                if multicam:
                    plan = build_multicam_plan(sync, seconds=job['settings']['seconds'], master=multicam['master'],
                                              external=music if job['settings'].get('bgm') else None,
                                              external_start_seconds=multicam.get('external_start'), analysis_file=analysis_path,
                                              rights=job['settings'].get('rights'), reuse_mode=job['settings']['reuse_mode'], history_db=self.config.history_db,
                                              fixed_template=job['settings'].get('fixed_template'), usage_snapshot=usage,
                                              output_seconds=job['settings']['seconds'] if job['settings'].get('batch_id') else None)
                else:
                    plan = build_plan([source], analysis_path, music_source=music, seconds=job["settings"]["seconds"], allow_silent=True,
                                      rights=job["settings"].get("rights"), reuse_mode=job["settings"]["reuse_mode"], history_db=self.config.history_db,
                                      fixed_template=job["settings"].get("fixed_template"), usage_snapshot=usage,
                                      output_seconds=job["settings"]["seconds"] if job["settings"].get("batch_id") else None)
                if multicam:
                    plan['multicam']['sync_sha256'] = digest(sync_path)
                save_report(plan, plan_path)
            if multicam:
                saved_plan = json.loads(plan_path.read_text(encoding='utf-8'))
                if saved_plan.get('multicam', {}).get('sync_sha256') != digest(sync_path):
                    raise ValueError('同期結果と保存済み編集プランが一致しません')
            original_plan_path = plan_path
            revision = directory / "compatibility-v1"
            if revision.is_symlink():
                raise ValueError("互換ジョブ保存先にリンクは使用できません")
            revised_plan = revision / "edit_plan.json"
            if revised_plan.exists():
                plan = json.loads(revised_plan.read_text(encoding="utf-8"))
                if plan.get("compatibility_parent_sha256") != digest(original_plan_path):
                    raise ValueError("互換プラン作成後に元プランが変更されています")
            else:
                original_plan = json.loads(plan_path.read_text(encoding="utf-8"))
                plan = prepare_plan(original_plan, revision / "media", ensure_space=self.ensure_space)
                if plan != original_plan:
                    plan["compatibility_parent_sha256"] = digest(original_plan_path)
                    save_report(plan, revised_plan)
            if revised_plan.exists():
                # Preserve the old plan, MP4 and receipt. Retry uses a separate
                # revision, including after an interrupted new render/export.
                plan_path = revised_plan
                mp4, xml = revision / "final.mp4", revision / "timeline.xml"
            validate_plan(plan)
            for item in plan["sources"]:
                identify_source(item)
            if strict:
                verify_unused(plan, self.config.history_db, self.config.output / key / "final.mp4", syncs=syncs)
            stage = "editing"
            self.store.change(key, status="editing")
            receipt_path = mp4.parent / "render-receipt.json"
            if not mp4.exists():
                render_plan(plan, mp4, history_db=self.config.history_db, record_history=False, work_dir=temporary)
            validate_rendered_output(plan, mp4)
            receipt = {"plan_sha256": digest(plan_path), "mp4_sha256": digest(mp4)}
            if receipt_path.exists():
                if json.loads(receipt_path.read_text()) != receipt:
                    raise ValueError("保存済みプランまたはMP4が変更されています")
            else:
                save_report(receipt, receipt_path)
            self.store.change(key, status="rendered", stage="xml")
            stage = "xml"
            if not xml.exists():
                export_xml(plan, xml)
            validate_xml(xml.read_bytes(), plan)
            stage = "exporting"
            self.store.change(key, status="exporting")
            sources = {"final.mp4": mp4, "timeline.xml": xml, "edit_plan.json": plan_path, "audio-analysis.json": analysis_path}
            if multicam:
                if digest(sync_path) != job['settings']['multicam_sync_sha256']:
                    raise ValueError('処理中に同期結果が変更されました')
                sources['sync.json'] = directory / 'sync.json'
            self.ensure_space(sum(p.stat().st_size for p in sources.values()) * 2, output=True)
            output = publish_bundle(self.config.output, key, sources)
            stage = "finalizing"
            self.store.change(key, status="finalizing", output=output)
            if strict:
                record_completed_usage(plan, output / "final.mp4", self.config.history_db, syncs=syncs)
            else:
                record_completed_usage(plan, output / "final.mp4", self.config.history_db)
            self.store.change(key, status="completed", output=output)
            self.log.info("job=%s 完了（Driveリモート同期は未確認）", key)
            # Only our job-owned temporary tree; never source media or checkpoints.
            tmp = directory / "tmp"
            if tmp.exists() and not tmp.is_symlink():
                try:
                    shutil.rmtree(tmp)
                except OSError:
                    self.log.exception("成功ジョブの一時データ削除失敗")
        except NotReady as exc:
            self.store.change(key, status="waiting", stage="waiting_bgm", error=str(exc))
        except Exception as exc:
            self.log.exception("job=%s stage=%s", key, stage)
            self.fail(key, stage, str(exc), stop_batch=bool(job["settings"].get("batch_id")) and (stage not in ("editing", "xml") or isinstance(exc, OSError)))

    def artifacts(self, key):
        folder = self.jobdir(key)
        revised = folder / "compatibility-v1"
        if revised.is_symlink():
            raise ValueError("互換ジョブ保存先が不正です")
        return revised if (revised / "edit_plan.json").is_file() else folder

    def storage(self):
        result = {}
        for name, path in (("local", self.config.local_root), ("drive_output", self.config.output)):
            try:
                data = shutil.disk_usage(path)
                result[name] = {"free_bytes": data.free, "total_bytes": data.total, "path": str(path)}
            except OSError as exc:
                result[name] = {"error": str(exc), "path": str(path)}
        return result
