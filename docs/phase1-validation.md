# Phase 1 検証記録

Codex Cloud / Linux / Python 3.12.14 にて実行。

```text
python -m pytest -v --junitxml=/tmp/lnzard-results.xml
18 passed in 2.65s
```

FFmpegで生成した実MP4を使用。ffprobeを実行し、原本維持・SHA-256一致・SQLite成功記録を確認しました。監視サービスを別プロセスで起動し、起動後に追加した動画の取り込み、二重起動の拒否、SIGTERMでの正常終了も確認しました。launchdのplistは生成・構文・引数・既存出力を上書きしないことを検証しました。

MacBook M1実機、Google Drive for desktopの実同期、macOSの権限設定、launchdによるログイン時の自動起動、スリープ復帰、実機電源断、長時間・大容量素材の処理は未検証です。GitHub Actionsの実行結果はこのローカル検証記録とは別です。
