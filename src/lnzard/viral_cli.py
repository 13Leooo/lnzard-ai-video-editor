import argparse
import json
from pathlib import Path
import sqlite3
import subprocess

from .audio import save_report
from .viral import compare_reports, make_style
from .viral_store import ViralStore


def main():
    p = argparse.ArgumentParser(description='正当に利用できるローカル参考動画を解析（URL取得なし）')
    p.add_argument('--root', required=True, help='専用解析保存先。既存ジョブDBとは別に保存')
    sub = p.add_subparsers(dest='command', required=True)
    a = sub.add_parser('analyze')
    a.add_argument('source')
    a.add_argument('--metadata', help='投稿情報JSON')
    a.add_argument('--text', help='手動字幕注釈JSON配列。未指定は不明、[]は文字なし')
    sub.add_parser('list')
    for name in ('compare', 'style'):
        c = sub.add_parser(name)
        c.add_argument('ids', nargs='+')
        c.add_argument('--output', required=True)
    t = sub.add_parser('performance')
    t.add_argument('json_file')
    args = p.parse_args()
    try:
        store = ViralStore(args.root)
        load = lambda f: json.loads(Path(f).read_text(encoding='utf-8')) if f else None
        if args.command == 'analyze':
            result = store.analyze(args.source, load(args.metadata), load(args.text))
        elif args.command == 'list':
            result = store.list()
        elif args.command == 'performance':
            result = {'id': store.performance(load(args.json_file))}
        else:
            reports = [store.get(key) for key in args.ids]
            result = compare_reports(reports) if args.command == 'compare' else make_style(reports)
            save_report(result, args.output)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        p.exit(1, f'参考動画解析エラー: {exc}\n')


if __name__ == '__main__':
    main()
