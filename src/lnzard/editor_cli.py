import argparse
import json
from pathlib import Path
import subprocess
import sqlite3

from .audio import save_report
from .edit_plan import MODES, build_plan, validate_plan
from .render import render_plan
from .reuse_history import MODES as REUSE_MODES, default_history_path


def main():
    parser = argparse.ArgumentParser(description="フレーム編集計画からDJ縦動画を生成")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="解析・計画作成・MP4出力")
    create.add_argument("inputs", nargs="+")
    create.add_argument("--analysis")
    create.add_argument("--style", help="明示指定したediting_style.jsonの尺・カット間隔を適用。--secondsより優先")
    create.add_argument("--reuse-mode", choices=REUSE_MODES, default="prefer_unused")
    create.add_argument("--history-db", help="使用履歴SQLite。省略時LNZARD_HISTORY_DBまたは.lnzard/reuse.sqlite3")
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
    render.add_argument("--history-db", help="保存済みプランの履歴DBを上書き指定")
    args = parser.parse_args()
    try:
        if Path(args.output).expanduser().resolve() == Path(args.plan).expanduser().resolve():
            raise ValueError("計画とMP4の保存先は別にしてください")
        if Path(args.output).expanduser().exists():
            raise FileExistsError("既存MP4は上書きしません")
        if args.command == "create":
            db = Path(args.history_db).expanduser().resolve() if args.history_db else default_history_path()
            if db in {Path(args.plan).expanduser().resolve(), Path(args.output).expanduser().resolve()}:
                raise ValueError("使用履歴DB・編集プラン・完成MP4は別のパスにしてください")
            rights = json.loads(Path(args.rights).read_text(encoding="utf-8")) if args.rights else None
            if rights is not None and not isinstance(rights, dict):
                raise ValueError("著作権情報はJSONオブジェクトにしてください")
            plan = build_plan(args.inputs, args.analysis, music_source=args.music, seconds=args.seconds, allow_silent=args.allow_silent, rights=rights, reuse_mode=args.reuse_mode, history_db=args.history_db, editing_style=json.loads(Path(args.style).read_text(encoding="utf-8")) if args.style else None)
            save_report(plan, args.plan)
            for warning in plan["warnings"]:
                print(f"注意: {warning}")
            if args.plan_only:
                print(f"編集計画を保存: {args.plan}")
                return
        else:
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
        validate_plan(plan)
        db_path = args.history_db or plan.get("smart_reuse", {}).get("history_db") or default_history_path()
        if Path(db_path).expanduser().resolve() == Path(args.plan).expanduser().resolve():
            raise ValueError("使用履歴DBと編集プランは別のパスにしてください")
        render_plan(plan, args.output, history_db=db_path)
        print(f"縦動画を生成: {args.output}")
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError, sqlite3.Error) as exc:
        parser.exit(1, f"編集エラー: {exc}\n")


if __name__ == "__main__":
    main()
