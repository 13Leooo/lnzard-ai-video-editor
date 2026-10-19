# Phase 6：Drive自動編集・ローカル管理UI

## MacBook M1での初回設定（実機未検証）

1. Google Drive for desktopへログインし、素材用の`L-Nzard_AI_Editor`をFinderで開きます。
2. 直下に`INBOX`・`MUSIC`・`OUTPUT`・`FAILED`を自分で作成します。これらを「オフラインで使用可能」にしてください。Driveが起動して同期が落ち着いたことも確認します。
3. 同期対象外のローカル保管先を決めます。推奨は`~/LNzardLocal`です。Drive/iCloud/Dropboxの同期対象に入れないでください。外部ディスクを使う場合はマウントと空き容量を事前確認してください。
4. Python 3.11以降・FFmpegを用意し、リポジトリ内で以下を実行します（Homebrew導入済みの例）。

```bash
brew install python@3.11 ffmpeg
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -e .
cp pipeline.example.yaml pipeline.yaml
```

YAMLの`seconds`・`bgm`・`reuse_mode`は初回の既定値です。初回以降はUIで保存したDB設定を優先します。パス・空き容量・監視間隔・ポートは起動時のYAMLから読みます。

`pipeline.yaml`の`drive_root`を実際のFinderのパス、`local_root`を同期対象外の保存先へ変更します。Googleアカウント名を例のままにしないでください。APIキーやGoogle Drive APIの認証情報は不要です。

```bash
lnzard-pipeline --config "$PWD/pipeline.yaml" --check
lnzard-pipeline --config "$PWD/pipeline.yaml"
```

Macのブラウザで`http://127.0.0.1:8765`を開きます。ポートはYAMLで変更可能ですが、待受先は127.0.0.1固定です。スマホ幅のレスポンシブ表示を実装していますが、スマホからMacへ接続する機能・ログイン認証・外部公開は今回の対象外です。リバースプロキシやポート転送でインターネットへ公開しないでください。

`--check`はローカル保存先を初期化し、設定・Driveフォルダの存在・ツールの有無・予約空き容量を確認します。Drive同期完了やPremiere互換性の確認ではありません。Driveフォルダがなくても起動監視は継続しますが、利用可能になるまでは処理せずUIに理由を表示します。誤って別の場所へ保存しないため、Driveフォルダは自動作成しません。

## 使い方

- スマホから`INBOX`へMP4/MOVをアップロードします。**動画1ファイルにつき1つの自動ジョブ**です。複数動画の自動グループ化はしません。
- BGMを使う場合は`MUSIC`直下へMP3/WAVを置き、UIでファイル名を明示選択して設定を保存します。自動選曲はしません。BGM未指定なら動画の音声を使い、音声のない動画は無音で処理します。BGMと公開許諾の確認は利用者の責任です。権利メモは編集プランへ保存します。
- 編集尺は15/30/45/60/75/90秒、SMART REUSEは3モードから選べます。素材・音源が短い場合はループや速度変更をせず失敗にします。
- 設定変更は、これから取り込むジョブと「現在の設定で新しく編集」に適用します。処理待ちのジョブや「同じプランで再試行」は、取り込み時の設定と保存済みプランを使います。
- 同じバイト列の別名動画を再アップロードしても自動ジョブは重複作成しません。同じ素材で次のショートを作るときは「現在の設定で新しく編集」を使います。
- 詳細画面で段階・エラー・警告・イベント履歴を確認できます。MP4がローカル完成済みなら、後続が失敗していてもプレビューできます。表示上の「失敗」と「完成」を混同しないでください。

正常終了後、`OUTPUT/<job-id>/`に次を置きます。

```text
final.mp4
timeline.xml
edit_plan.json
audio-analysis.json
manifest.json
```

`manifest.json`はローカル転送のハッシュ検証記録です。クラウド側の同期完了や、Premiereでの読み込み成功を保証しません。**Drive for desktopの同期表示を確認し、スマホでのMP4表示も別に確認してください。** コピーがローカルで完了していても、スマホへの反映は遅れたり失敗したりします。

XMLはMacのローカル素材を参照します。別端末で編集するには素材とパスの再リンクが必要です。

## 安全性・ジョブ復旧

Phase 1の安定待ち・動画検査・安全な取り込み、Phase 2の音声解析、Phase 3の映像評価とレンダリング、Phase 4のXML、Phase 5の使用履歴を再利用します。既存の単独CLIの既定動作は維持しています。

- 原本は`INBOX`に残し、ローカルの`originals`へSHA-256照合付きで保存します。原本・ローカル素材・完成MP4・プランを自動削除しません。
- サイズ等が一定時間変わらないことを安定判定に使います。Google Driveの同期完了そのものの判定ではありません。オンライン専用プレースホルダーは避けてください。
- 取り込み、BGMコピー、解析、レンダリング、出力転送の前に空き容量を確認します。既定の予約は5GBで、入力サイズ・予定尺・抽出音声の推定容量も考慮します。あらゆる素材の最悪容量を保証するものではなく、途中の容量不足もエラーとして扱います。
- 一時ファイルはローカル`jobs/<id>/tmp/`とOUTPUT内のジョブ別転送ステージに分けます。失敗したジョブの一時ファイルは診断用に保持します。完全成功後だけローカルのジョブ専用`tmp`を削除します。
- OUTPUTは新しい専用ステージへコピーし、各ファイルのSHA-256を確認してからジョブフォルダをリネーム公開します。Drive側ではハードリンクを要求せず、同じ保存先内のリネームを使います。**リモート側の原子的な表示順序は保証しません。** `.lnzard-staging`は処理中・失敗時の一時領域で、完成動画として扱わないでください。
- 以前の失敗で残ったDrive転送ステージは自動削除しません。対象ジョブの完全成功・素材と成果物の存在を確認し、必要なら利用者が該当する一時ステージだけを整理してください。容量を増やさず無制限に再試行しないでください。
- `FAILED`にはエラー情報のJSONだけを保存します。原動画は移動しません。FAILEDへ書けなくても、ローカルのジョブDBとログにエラーを残します。

MP4だけ完成してXML生成が失敗した場合も、OUTPUT転送失敗も、ジョブは失敗です。再試行では保存済みの解析・プラン・MP4を検証して再利用し、カットを選び直しません。成果物が変更・破損していれば上書きせずエラーにします。プラン未生成の失敗では、同じ設定で解析・計画を再試行します。

**Phase 6では、MP4・XML・OUTPUT転送の検証後にSMART REUSEを確定します。** 単独のPhase 5 CLIでの「ローカルMP4成功時」とは確定時点が異なります。確定後・ジョブ完了記録前に停止しても、同じ編集IDでの記録は冪等なので二重計上しません。出力フォルダが先に公開されて履歴確定が失敗した場合はジョブを失敗扱いにし、再試行で既存フォルダを照合して履歴確定をやり直します。マニフェストの`local_copy_complete`はジョブDBの完全成功を意味しません。

ログイン後の再起動時、排他ロックを取得できたプロセスだけが処理中ジョブを待機へ戻します。保存済み成果物を利用して再開します。失敗ジョブは自動で無制限再試行せず、UIから再試行してください。内容が変わった新しいアップロードは別のSHAとして新規検出します。

ファイルシステムと2つのSQLite DBを1回の原子操作にはできません。通常の例外と段階ごとの中断はチェックポイント・ハッシュ・一意制約で復旧しますが、強制電源断による任意のディスク破損まで保証しません。DBのバックアップはSQLiteのバックアップ機能を使ってください。

## 自動起動・停止・再起動

Phase 1の独立した監視LaunchAgentが起動中なら先に停止します。Phase 6自身が取り込みを行うため、両方を常駐させる必要はありません。

```bash
# Phase 1のAgentを導入済みの場合だけ実行
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lnzard.ingest.plist"

# リポジトリ内・仮想環境を有効にした状態で生成（既存出力は上書きしません）
python scripts/install_launchd.py --service pipeline \
  --config "$PWD/pipeline.yaml" --output /tmp/com.lnzard.pipeline.plist
mkdir -p "$HOME/Library/LaunchAgents"
cp -i /tmp/com.lnzard.pipeline.plist "$HOME/Library/LaunchAgents/com.lnzard.pipeline.plist"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lnzard.pipeline.plist"
launchctl print "gui/$(id -u)/com.lnzard.pipeline"
```

```bash
# 自動起動を解除して停止
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lnzard.pipeline.plist"
# 再度開始
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.lnzard.pipeline.plist"
# 強制再起動が必要な場合（処理中なら復旧の対象になる）
launchctl kickstart -k "gui/$(id -u)/com.lnzard.pipeline"
```

ログイン時起動・KeepAlive・30秒の再起動抑制を設定します。未ログイン中の起動は対象外です。スリープ中は処理せず復帰後に再開します。長い処理の停止では最長10秒待ち、まだ稼働中のワーカーのロックを先に解放しません。OS終了でプロセスが停止した場合、次の起動で中断状態を復旧します。

ログ・DBは`<local_root>/state/`、ジョブ成果物は`<local_root>/jobs/<id>/`です。

- `pipeline.log`：5MB×現行と過去3世代
- `launchd.out.log` / `launchd.err.log`：launchd側の出力。自動ローテーション対象ではありません。
- `jobs.sqlite3`：ジョブ・設定・イベント
- `ingest/ingest.sqlite3`：取り込み履歴
- `smart_reuse.sqlite3`：使用区間履歴

Macのプライバシー設定でPython・ターミナルやDriveへのアクセス許可が必要になる場合があります。リポジトリ・仮想環境を移動したらplistを再生成してください。

## 既知の制約・実機確認が必要な項目

- 処理は単一ワーカーです。無制限並列処理・ジョブの強制キャンセル・複数動画の自動グループ化は実装しません。
- Phase 4のXML制限は継続します。VFR・回転メタデータ・非正方形ピクセル・大きな音声開始オフセットなどでは、MP4生成後にXMLで失敗する場合があります。**スマホ撮影動画をすべて処理できると保証していません。** 原本を上書きせず、必要なら別名のCFR・回転適用済み素材を用意して新規ジョブにしてください。
- Premiere Proのインポート互換性、中央クロップの見え方・ステレオ配置、HDR色管理、実DJ素材の精度は未検証です。
- MacBook M1上のインストール・性能・launchd実起動・スリープ復帰・実Driveのコピー/リネーム/fsync・クラウド同期完了は未検証です。Cloudではローカル疑似Driveでテストします。
- DriveへXMLだけ置いても元素材をスマホや別PCで再編集できるわけではありません。XMLはMacのローカル保管庫を参照します。
- データの自動削除・保管期限管理はしません。素材・ジョブ・失敗時の一時ファイル・イベントDBは増えるため、定期的に空き容量を確認してください。

## 追加・変更した主なファイル

| ファイル | 役割 |
| --- | --- |
| `pipeline_config.py` / `pipeline.example.yaml` | Drive・ローカルパスと既定値 |
| `jobs.py` | ジョブ・設定・イベント・復旧状態 |
| `pipeline.py` | 監視と各Phaseの実行・再試行 |
| `transfers.py` | ハッシュ確認・転送ステージ・公開 |
| `dashboard.py` / `web/*` | ローカルAPIとダークテーマUI |
| `pipeline_cli.py` | 起動・事前確認 |
| `ingest.py` / `audio.py` / `render.py` | 既定動作を維持したままジョブ専用一時領域・履歴遅延確定の引数を追加 |
| `reuse_history.py` | 検証済み出力の冪等な履歴確定 |
| `scripts/install_launchd.py` | 既存ingestに加えてpipelineを生成 |
| `tests/test_pipeline.py` | 疑似Drive・実動画・障害復旧・API・launchdテスト |
| `pyproject.toml` / `requirements*.txt` / `.gitignore` / README | 導入・配布・ローカル設定保護 |

Phase 7へ進まず、PRは未マージのままレビューを待ちます。

Drive for desktop自身の同期・オフラインダウンロードが使う容量は、このアプリでは制御しません。Google Drive側の設定とディスク使用量も別途管理してください。

## 管理画面の例

Cloudの疑似フォルダ・ジョブなしの表示例です。実Mac・実Google Driveの稼働画面ではありません。

![デスクトップ幅](images/phase6-desktop.png)

[スマホ幅の画面](images/phase6-mobile.png)
