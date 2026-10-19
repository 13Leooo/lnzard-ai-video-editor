import argparse
import fcntl
import logging
from logging.handlers import RotatingFileHandler
import shutil
import signal
import threading

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer
from .config import Config
from .ingest import Ingestor


def main():
    parser = argparse.ArgumentParser(description="Drive同期フォルダから動画を安全に保存")
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    try:
        config = Config.load(args.config)
        if not shutil.which(config.ffprobe):
            raise ValueError("ffprobeが見つかりません。FFmpegをインストールしてください")
        config.state_dir.mkdir(parents=True, exist_ok=True)
        with (config.state_dir / "ingest.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("同じ履歴フォルダの取り込み処理が既に起動しています")
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[
                logging.StreamHandler(), RotatingFileHandler(config.state_dir / "ingest.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")])
            run(config)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"起動エラー: {exc}\n")


def run(config):
    stopped, changed = threading.Event(), threading.Event()
    def stop(*_):
        stopped.set()
        changed.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    class Events(FileSystemEventHandler):
        def on_any_event(self, event):
            changed.set()
    ingestor = Ingestor(config)
    observer = None
    try:
        logging.info("取り込み開始: %s", config.source_dir)
        while not stopped.is_set():
            if observer is None and config.source_dir.is_dir():
                candidate = Observer()
                try:
                    candidate.schedule(Events(), str(config.source_dir), recursive=True)
                    candidate.start()
                    observer = candidate
                except OSError:
                    logging.exception("watchdog開始失敗。定期スキャンを継続します")
                    if candidate.is_alive():
                        candidate.stop()
                        candidate.join()
            ingestor.scan()
            changed.wait(config.scan_interval)
            changed.clear()
    finally:
        if observer is not None:
            observer.stop()
            observer.join()
        ingestor.close()
        logging.info("取り込み終了")


if __name__ == "__main__":
    main()
