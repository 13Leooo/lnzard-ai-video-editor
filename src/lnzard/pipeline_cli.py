import argparse
import shutil

from .pipeline_config import PipelineConfig


def main():
    parser = argparse.ArgumentParser(description="Drive同期フォルダの自動編集とローカル管理UI")
    parser.add_argument("--config", required=True)
    parser.add_argument("--check", action="store_true", help="設定・フォルダ・ツール・空き容量を確認して終了")
    args = parser.parse_args()
    try:
        config = PipelineConfig.load(args.config)
        for command in ("ffmpeg", "ffprobe"):
            if not shutil.which(command):
                raise ValueError(f"{command}が見つかりません")
        if args.check:
            config.prepare()
            config.check_drive()
            from .pipeline import Pipeline
            engine = Pipeline(config)
            engine.ensure_space(output=True)
            print("設定・フォルダ・FFmpeg・空き容量を確認しました。Driveリモート同期とPremiere読み込みは未検証です")
            return
        import uvicorn
        from .dashboard import create_app
        uvicorn.run(create_app(config), host="127.0.0.1", port=config.port, workers=1, proxy_headers=False, access_log=False)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"パイプライン起動エラー: {exc}\n")


if __name__ == "__main__":
    main()
