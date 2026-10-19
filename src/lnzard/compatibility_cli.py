"""Explicit, non-destructive preparation for standalone MP4 and XML workflows."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

from .audio import save_report
from .compatibility import prepare_plan


def main():
    parser = argparse.ArgumentParser(description='既存プランのカットを保ち、MP4/XML共通の30fps互換プランを別名保存')
    parser.add_argument('--plan', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--media-dir', required=True)
    args = parser.parse_args()
    try:
        output = Path(args.output).expanduser().absolute()
        if output.exists() or output.is_symlink():
            raise FileExistsError('出力プランは未使用の別名を指定してください')
        plan = json.loads(Path(args.plan).expanduser().read_text(encoding='utf-8'))
        media = Path(args.media_dir).expanduser().absolute()
        def space(extra):
            if shutil.disk_usage(media).free < extra + 5 * 1024 ** 3:
                raise OSError('互換変換のディスク容量不足（5GiBの予約容量を含む）')
        result = prepare_plan(plan, media, ensure_space=space)
        # save_report refuses existing plans; source plan is never rewritten.
        save_report(result, output)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'互換メディア準備エラー: {exc}\n')
    print(f'共通プランを保存: {output}\nMP4とXMLは両方ともこのプランから新規生成してください。Premiere実機互換性は未検証です。')


if __name__ == '__main__':
    main()
