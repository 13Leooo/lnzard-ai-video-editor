import argparse
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

from .premiere_xml import export_xml


def main():
    parser = argparse.ArgumentParser(description="Phase 3編集計画からPremiere用FCP7 XMLを生成")
    parser.add_argument("--plan", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--name", default="L-Nzard DJ Edit")
    args = parser.parse_args()
    try:
        plan = json.loads(Path(args.plan).expanduser().read_text(encoding="utf-8"))
        export_xml(plan, args.output, name=args.name)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ET.ParseError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"XML出力エラー: {exc}\n")
    print(f"FCP7 XMLを保存: {args.output}\n注意: Premiere Pro実機での読み込み・表示一致は未検証です")


if __name__ == "__main__":
    main()
