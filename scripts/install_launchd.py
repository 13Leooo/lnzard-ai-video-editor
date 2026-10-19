#!/usr/bin/env python3
"""Generate a user LaunchAgent; never installs or loads it automatically."""
import argparse
from pathlib import Path
import plistlib
import shutil
import sys

parser = argparse.ArgumentParser(description="launchd設定ファイルを生成")
parser.add_argument("--config", required=True, type=Path)
parser.add_argument("--output", required=True, type=Path)
args = parser.parse_args()
config = args.config.expanduser().resolve(strict=True)
# Resolve entry point from the active venv, avoiding shell PATH dependencies in launchd.
entry = Path(sys.executable).parent / "lnzard-ingest"
if not entry.is_file():
    parser.error("先に仮想環境で pip install -e . を実行してください")
ffprobe = shutil.which("ffprobe")
if not ffprobe:
    parser.error("FFmpegをインストールしてください")
payload = {
    "Label": "com.lnzard.ingest",
    "ProgramArguments": [str(entry), "--config", str(config)],
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 30,
    "EnvironmentVariables": {"PATH": f"{Path(ffprobe).parent}:/usr/bin:/bin:/usr/sbin:/sbin"},
    "ProcessType": "Background",
}
with args.output.expanduser().open("xb") as handle:
    plistlib.dump(payload, handle)
print(f"生成しました: {args.output}")
