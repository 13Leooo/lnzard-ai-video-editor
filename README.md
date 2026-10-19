# L-Nzard AI VIDEO EDITOR

DJ動画を安全に取り込むPythonアプリです。現在は **Phase 1（素材のローカル保存）** のみ実装しています。自動編集・AI解析・MP4書き出し・Premiere XML生成はまだ行いません。

## 仕組み

Google Drive for desktopの同期済みフォルダを監視し、MP4/MOV（大文字拡張子、サブフォルダも対象）を同期対象外のローカルフォルダへコピーします。Google Drive内の原本は削除・変更しません。API認証情報は不要です。

1. 起動時と定期的な全件スキャンで未処理動画を探します。watchdogの通知でもスキャンします。
2. サイズ・更新時刻・ファイル識別情報が既定30秒変わらないことを確認します。
3. 保存先の一時ファイルにコピーし、ディスクへ書き込みます。
4. コピーと原本のSHA-256、およびコピー前後の原本情報を比較します。
5. コピーした内容をffprobeで検査し、映像ストリームと正の再生時間を確認します。
6. ハッシュ名で上書きせず公開し、SQLiteへ成功を記録します。同じ内容ならファイル名が違っても重複保存しません。

**同期完了判定の限界：** ファイルが一定時間変化しないことは、Google Drive側の同期完了を保証しません。長い転送停止後に再開した場合は、新しい内容として再検査します。Drive for desktopで入力フォルダを「オフラインで使用可能」にし、同期完了も確認してください。ffprobeはコンテナ情報の検査であり、全フレームの破損検査ではありません。

## MacBook M1での準備（実機未検証）

Python 3.11以降、FFmpeg、Google Drive for desktopが必要です。Homebrewが導入済みの場合：

```bash
brew install python@3.11 ffmpeg
cd /path/to/lnzard-ai-video-editor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -e .
cp config.example.yaml config.yaml
```

`config.yaml`の3つのパスを自分の環境に合わせて変更してください。

- `source_dir`: Google Drive for desktopの素材専用フォルダ。Finderから実際のパスを確認します。
- `destination_dir`: 素材保存先。例 `~/LNzardLocal/originals`
- `state_dir`: SQLiteとログの保存先。例 `~/LNzardLocal/state`

保存先・履歴をGoogle Drive、iCloud、Dropbox等の同期対象に入れないでください。入力・保存先・履歴のパスは互いに重複できません。一般的なmacOSのCloudStorage/iCloud配下は拒否しますが、独自設定された同期場所までは自動判定できません。十分な空き容量も必要です（一時コピー分を含む）。

```bash
lnzard-ingest --config "$PWD/config.yaml"
```

終了はCtrl+C。入力フォルダがまだ利用できない場合は待機して再試行します。失敗した動画も一定時間後に再試行します。初回スキャンの後、安定確認時間が経過してからコピーされます。`ffprobe`がPATHにない場合は設定の`ffprobe`に絶対パスを指定してください。

## 自動起動（launchd）

仮想環境を有効にした状態で、実際に配置したリポジトリ内から実行してください。

```bash
python scripts/install_launchd.py --config "$PWD/config.yaml" --output /tmp/com.lnzard.ingest.plist
mkdir -p "$HOME/Library/LaunchAgents"
# 同名ファイルが既にある場合は内容を確認し、バックアップしてから配置してください。
cp -i /tmp/com.lnzard.ingest.plist "$HOME/Library/LaunchAgents/com.lnzard.ingest.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lnzard.ingest.plist"
launchctl print "gui/$(id -u)/com.lnzard.ingest"
```

ユーザーログイン時に起動し、終了時はlaunchdが再起動します。スリープ中は処理せず、復帰後の定期スキャンで再開します。未ログイン時の起動は対象外です。Macのプライバシー設定やDriveのアクセス許可が必要になる場合があります。リポジトリや仮想環境を移動したら設定を作り直してください。macOS上でのDrive連携・ログイン・復帰動作は未検証です。

停止・自動起動解除：

```bash
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lnzard.ingest.plist"
```

## ログと履歴

- `state_dir/ingest.log`: 最大5 MB×現行＋過去3世代のログ。エラー詳細も保存します。
- `state_dir/ingest.sqlite3`: `videos`に成功履歴、`attempts`に成功・重複・失敗履歴を記録します。SQLiteの履歴は自動削除しません。
- 成功前に異常終了した動画は再起動後に再検査します。保存だけ完了しDB記録前に停止した場合も既存ファイルを照合して復旧します。
- 強制終了や電源断で残った`.ingest-*.part`は自動削除しません。**サービス停止後**に確認して削除できます。原本は影響を受けません。
- 正常処理済み素材は同じプロセス内では再検査を省略します。保存済み素材を外部で変更・削除した場合は、サービスを再起動して再検査してください。不一致ファイルは勝手に上書きせずエラーにします。
- 同じ`state_dir`での二重起動はロックで防止します。SQLiteはローカルディスクに置いてください。

## Cloudでの開発とテスト

Google Drive、MacBook、認証情報なしで検証できます。Python 3.11以降と`ffmpeg`/`ffprobe`を用意してください。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -e .
python -m pytest -v --junitxml=test-results.xml
```

テストはFFmpegで小さな実動画を生成し、コピー検証・転送途中・破損動画・重複・再起動・既存ファイル保護・監視プロセス・二重起動防止・launchd設定生成を確認します。GitHub ActionsにはLinux/macOSとPython 3.11/3.12のテストおよびJUnit結果保存を設定しています。Cloudでの実行結果は `docs/phase1-validation.md` を参照してください。

## 構成

```text
src/lnzard/config.py   設定読み込み・安全確認
src/lnzard/ingest.py   安定確認・検査・コピー・SQLite履歴
src/lnzard/cli.py      監視・定期スキャン・ログ・終了処理
scripts/              launchd設定生成
tests/               自動テスト
```

`config.yaml`、`.env`、動画、DB、認証情報はコミットしないでください。Phase 2以降の編集計画・解析・書き出しは、確認をいただいてから追加します。
