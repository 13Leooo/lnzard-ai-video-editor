# L-Nzard AI VIDEO EDITOR

DJ動画を安全に取り込むPythonアプリです。現在は **Phase 1（素材のローカル保存）とPhase 2（音楽解析）** を実装しています。自動編集・AI解析・MP4書き出し・Premiere XML生成はまだ行いません。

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

テストはFFmpegで小さな実動画を生成し、コピー検証・転送途中・破損動画・重複・再起動・既存ファイル保護・監視プロセス・二重起動防止・launchd設定生成を確認します。GitHub ActionsにはLinux/macOSとPython 3.11/3.12のテストおよびJUnit結果保存を設定しています。Cloudでの実行結果は `docs/phase1-validation.md` と `docs/phase2-validation.md` を参照してください。

## 構成

```text
src/lnzard/config.py   設定読み込み・安全確認
src/lnzard/ingest.py   安定確認・検査・コピー・SQLite履歴
src/lnzard/cli.py      監視・定期スキャン・ログ・終了処理
scripts/              launchd設定生成
tests/               自動テスト
```

`config.yaml`、`.env`、動画、DB、認証情報はコミットしないでください。今後の映像解析・編集計画・書き出しは、確認をいただいてから追加します。

## Phase 2：音楽解析エンジン

Phase 1とは独立したコマンドで、動画の音声または別途用意した楽曲を解析します。監視サービスからの自動解析はまだ行いません。最新の依存関係を同じ仮想環境にインストールしてください。

```bash
python -m pip install -r requirements.txt -e .
lnzard-analyze /path/to/DJ.mov --output /path/to/analysis.json
# 別の楽曲も指定できます
lnzard-analyze /path/to/music.wav --output /path/to/music-analysis.json --chunk-seconds 30
```

入力はMP4・MOV・WAV・MP3（大文字拡張子も可）。FFmpeg/ffprobeがPATHに必要です。映像は変更せず、最初の音声ストリームをモノラル22,050 Hzへ変換して解析します。既存のJSONは上書きしません。保存先の親フォルダは先に作成してください。

JSONの主な項目：

| 項目 | 内容 |
| --- | --- |
| `schema_version` | `lnzard.audio.v1`。将来の編集計画生成用の形式識別子 |
| `source` | 元ファイルの絶対パス |
| `status` | `ok` / `silent` / `no_audio` / `error` |
| `duration_seconds` | 抽出音声の長さ（音声なし・抽出失敗は0） |
| `bpm` | 区間ごとのlibrosa推定テンポの中央値。推定できなければnull |
| `beats_seconds`, `onsets_seconds` | ビート・音の立ち上がり時刻の配列 |
| `energy` | 約1秒ごとの開始・終了・RMS・0〜1のスコア |
| `highlights` | スコア0.7以上が続く区間 |
| `buildups` | RMSの上昇傾向から求める候補区間とスコア |
| `drops` | 直前4区間と後続2区間のRMS差から求める候補時刻とスコア |
| `analysis` | 解析設定、librosaバージョン、方式、音声開始オフセット |
| `warnings`, `error` | 精度上の注意、失敗理由（失敗時） |

各時刻は秒単位で、入力ファイルの開始位置を基準にします。動画の音声が遅れて始まる場合はffprobeの音声開始オフセットを加算します。`duration_seconds`はそのオフセットを含みません。別途指定した楽曲はその楽曲自体の開始基準です。映像との自動同期はまだ行いません。`edit_plan.json`自体はPhase 2では生成しません。

### 解析の限界

- BPMとビートは推定です。半分/倍のBPM、短い音源、変拍子、テンポ変化、無拍部分、DJの曲切り替えでは誤差が出ます。BPMは曲全体の唯一の正解を保証しません。
- 音量と立ち上がり密度によるスコアは、その音源内での相対値です。ジャンルや実際の観客の盛り上がりを判定するAIではありません。持続音や会話も候補になる可能性があります。
- ビルドアップ・ドロップは音量差に基づく候補です。音量が変わらないドロップや音楽的な構造は捉えきれません。スコアは確率・信頼度ではありません。
- 区間解析には前後2秒の重なりを設けていますが、境界付近でビートの欠落・ずれが起こり得ます。RMS・候補時刻は約1秒の分解能です。
- 無音の判定閾値はピーク振幅`1e-5`。ほぼ無音の音源も`silent`になる場合があります。音声なしは`no_audio`で、どちらも終了コード0です。壊れた入力・抽出失敗は`error`のJSONを保存して終了コード1になります。

### 長時間音源とリソース

波形は既定30秒＋前後2秒だけ読み込みます。`--chunk-seconds`は10〜300秒で調節できます。全音声波形をRAMへ展開しません。ただし時刻配列・1秒ごとの特徴・JSONは音源の長さに比例して増えるため、無制限の長さに一定メモリで対応するものではありません。

一時音声はローカルディスクに保存します（16-bitモノラル22,050 Hz、約159 MB/時間）。空き容量を確保し、必要なら`--temp-dir /path/to/local-temp`を指定してください。通常終了・処理エラー時は一時音声を削除します。強制終了・電源断時は一時フォルダが残る場合があります。

外部コマンド1回のタイムアウトは既定3,600秒です。遅いディスクや長い素材では`--timeout-seconds`を増やしてください。解析全体の制限時間ではありません。librosa/Numbaの初回実行はコンパイルに時間がかかります。

Apple Siliconでは通常のPython仮想環境とpipで導入する設計です。MacBook M1実機での導入・性能・実DJ素材の精度は未検証です。ライブラリ付属の音源ダウンロードは使用せず、テスト音声はコードで生成します。
