import argparse
import json
from pathlib import Path
import sqlite3
import sys

from .reuse_history import default_history_path, history_snapshot, identify_source, list_usage, overlap_ratio, reset_history


def main():
    parser = argparse.ArgumentParser(description="SMART REUSE使用履歴（30fps整数フレーム）")
    parser.add_argument("--db", help="省略時LNZARD_HISTORY_DBまたは.lnzard/reuse.sqlite3")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="完成MP4に使用した区間を一覧表示")
    listing.add_argument("--sha256")
    listing.add_argument("--json", action="store_true")
    overlap = commands.add_parser("overlap", help="素材区間と過去履歴の重複率")
    overlap.add_argument("source")
    overlap.add_argument("--in-frame", type=int, required=True)
    overlap.add_argument("--out-frame", type=int, required=True)
    reset = commands.add_parser("reset", help="履歴だけを削除。素材・MP4は削除しません")
    reset.add_argument("--sha256", help="この素材だけをリセット。省略時は全履歴")
    reset.add_argument("--confirm", help="明示的にRESETと指定するか、対話確認してください")
    args = parser.parse_args()
    try:
        path = Path(args.db).expanduser().resolve() if args.db else default_history_path()
        if args.command == "list":
            rows = list_usage(path, args.sha256)
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            elif not rows:
                print("使用履歴はありません")
            else:
                for row in rows:
                    print(f"{row['created_at']} UTC  {row['material_sha256']}  [{row['source_in_frame']}, {row['source_out_frame']}) frames  {row['output_path']}")
        elif args.command == "overlap":
            source = Path(args.source).expanduser().resolve(strict=True)
            info = source.stat()
            sha = identify_source({"path": str(source), "size_bytes": info.st_size, "mtime_ns": info.st_mtime_ns})["sha256"]
            ratio = overlap_ratio(args.in_frame, args.out_frame, history_snapshot(path).get(sha, []))
            print(json.dumps({"sha256": sha, "source_in_frame": args.in_frame, "source_out_frame": args.out_frame, "overlap_ratio": ratio}, ensure_ascii=False))
        else:
            confirmation = args.confirm
            if confirmation is None and sys.stdin.isatty():
                target = args.sha256 or "すべての素材"
                confirmation = input(f"{path} の {target} の使用履歴をリセットします。実行するにはRESETと入力: ")
            count = reset_history(path, confirmation=confirmation, sha256=args.sha256)
            print(f"{count}区間の履歴をリセットしました。素材・完成動画は変更していません")
    except (OSError, ValueError, sqlite3.Error, EOFError) as exc:
        parser.exit(1, f"履歴エラー: {exc}\n")


if __name__ == "__main__":
    main()
