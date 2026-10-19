import argparse
from .audio import AudioOptions, analyze_audio, save_report


def main():
    parser = argparse.ArgumentParser(description="音楽解析の推定結果をJSONに保存")
    parser.add_argument("input")
    parser.add_argument("--output", required=True)
    parser.add_argument("--chunk-seconds", type=float, default=30)
    parser.add_argument("--timeout-seconds", type=float, default=3600)
    parser.add_argument("--temp-dir", help="抽出音声を一時保存するローカルフォルダ")
    args = parser.parse_args()
    try:
        report = analyze_audio(args.input, AudioOptions(args.chunk_seconds, args.timeout_seconds), temp_dir=args.temp_dir)
        save_report(report, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"解析エラー: {exc}\n")
    print(f"解析結果: {report['status']} → {args.output}")
    if report["status"] == "error":
        parser.exit(1, f"解析エラー: {report['error']}\n")


if __name__ == "__main__":
    main()
