#!/usr/bin/env python3
"""Generate a user LaunchAgent; never installs or loads it automatically."""
import argparse
from pathlib import Path
import plistlib
import shutil
import sys

parser = argparse.ArgumentParser(description="launchd設定ファイルを生成")
parser.add_argument("--config", required=True, type=Path)
parser.add_argument("--service", choices=("ingest", "pipeline"), default="ingest")
parser.add_argument("--output", required=True, type=Path)
args = parser.parse_args()
config = args.config.expanduser().resolve(strict=True)
# Resolve entry point from the active venv, avoiding shell PATH dependencies in launchd.
entry = Path(sys.executable).parent / ("lnzard-pipeline" if args.service == "pipeline" else "lnzard-ingest")
if not entry.is_file():
    parser.error("先に仮想環境で pip install -e . を実行してください")
ffprobe = shutil.which("ffprobe")
if not ffprobe:
    parser.error("FFmpegをインストールしてください")
payload = {
    "Label": "com.lnzard." + args.service,
    "ProgramArguments": [str(entry), "--config", str(config)],
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 30,
    "EnvironmentVariables": {"PATH": f"{Path(ffprobe).parent}:/usr/bin:/bin:/usr/sbin:/sbin"},
    "ProcessType": "Background",
}
if args.service == "pipeline":
    from lnzard.pipeline_config import PipelineConfig
    pipeline = PipelineConfig.load(config)
    pipeline.state.mkdir(parents=True, exist_ok=True)
    payload["WorkingDirectory"] = str(pipeline.local_root)
    payload["StandardOutPath"] = str(pipeline.state / "launchd.out.log")
    payload["StandardErrorPath"] = str(pipeline.state / "launchd.err.log")
with args.output.expanduser().open("xb") as handle:
    plistlib.dump(payload, handle)
print(f"生成しました: {args.output}")
