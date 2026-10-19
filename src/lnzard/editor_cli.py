import argparse
import json
from pathlib import Path
import subprocess

from .audio import save_report
from .edit_plan import MODES, build_plan
from .render import render_plan


def main():
    parser = argparse.ArgumentParser(description="フレーム編集計画からDJ縦動画を生成")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="解析・計画作成・MP4出力")
    create.add_argument("inputs", nargs="+")
    create.add_argument("--analysis")
    create.add_argument("--music", help="連続使用する音源。省略時は最初の動画")
    create.add_argument("--seconds", type=int, choices=MODES, default=30)
    create.add_argument("--plan", required=True)
    create.add_argument("--output", required=True)
    create.add_argument("--plan-only", action="store_true")
    create.add_argument("--allow-silent", action="store_true")
    create.add_argument("--rights", help="owner/license/permission_note等を記入したJSON")
    render = commands.add_parser("render", help="既存edit_plan.jsonからMP4を出力")
    render.add_argument("--plan", required=True)
    render.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        if Path(args.output).expanduser().resolve() == Path(args.plan).expanduser().resolve():
            raise ValueError("計画とMP4の保存先は別にしてください")
        if Path(args.output).expanduser().exists():
            raise FileExistsError("既存MP4は上書きしません")
        if args.command == "create":
            rights = json.loads(Path(args.rights).read_text(encoding="utf-8")) if args.rights else None
            if rights is not None and not isinstance(rights, dict):
                raise ValueError("著作権情報はJSONオブジェクトにしてください")
            plan = build_plan(args.inputs, args.analysis, music_source=args.music, seconds=args.seconds, allow_silent=args.allow_silent, rights=rights)
            save_report(plan, args.plan)
            for warning in plan["warnings"]:
                print(f"注意: {warning}")
            if args.plan_only:
                print(f"編集計画を保存: {args.plan}")
                return
        else:
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        render_plan(plan, args.output)
        print(f"縦動画を生成: {args.output}")
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError) as exc:
        parser.exit(1, f"編集エラー: {exc}\n")


if __name__ == "__main__":
    main()
