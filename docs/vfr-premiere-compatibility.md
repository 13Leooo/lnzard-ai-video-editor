# 非標準FPS・VFR素材とPremiere用互換メディア

## 原因と変換方式

`2610000/89897` は約29.03fpsの平均レートです。この値だけでは、撮影中の可変FPSか、一定FPSでコンテナ末尾の長さが異なるだけかは断定できません。対象の `20260926_014323.mp4` はクラウドにないため、その実ファイルのタイムスタンプは未確認です。

従来のFCP7 XML出力は整数FPSまたは1000/1001系のCFRだけに対応し、非標準レートとフレーム間隔が変化する素材を安全のため拒否していました。MP4側ではFFmpegが書き出せるため、XML段階で失敗していました。

パイプラインは保存済みプランを検査し、必要な素材のみ次のように準備します。

1. ffprobeの平均FPSに加え、全フレームの `best_effort_timestamp_time` を逐次確認します。平均がちょうど30fpsのVFRも検出します。
2. 原本とは別のローカルジョブ領域に30fps CFRのH.264 MOVを作ります。入力に`-r 30`を付けて速度を読み替える処理ではありません。元のPTSからコンテナ開始時刻を引き、実時間に沿って近いフレームを選択・複製・間引きします。
3. 音声も同じコンテナ開始時刻を基準に配置します。正の開始差には無音を入れ、負の位置は先頭で切り、内部の時刻差はFFmpegでリサンプルします。互換音声は48kHz・16bit PCMです。動画と音声を別々にゼロ起点へずらして開始差を消す処理はしません。
4. 元プランの30fps整数ソースIN/OUT・タイムライン位置・カット順・尺を維持し、各素材に`compatibility_media`を追加します。原本のパス・SHA-256はそのままなので、SMART REUSEの過去履歴を引き継ぎます。
5. MP4レンダラーとXML出力の両方が、この共通プランの同じ検証済み互換パスを参照します。XML内だけでFPSの数字を変更しません。

標準の30fps・29.97fps等のCFRで開始差がない素材は変換しません。動画の尺は既存プランと同じ `floor(秒数 × 30)` フレームで管理し、末尾の1フレーム未満の端数は切り捨てます。速度変更・フレーム補間・生成映像は行いません。

生成後に30fps・フレーム数・音声の開始/長さを検証します。原本と互換素材のハッシュ・サイズ・更新日時を記録し、変更や欠損を検出した場合は停止します。変換は一時フォルダで行い、素材と受領情報を揃えてからフォルダを公開します。失敗データは原本に上書きせず残し、次回は別の一時領域で再試行します。

## 失敗したPhase 6ジョブの再試行

更新前に監視サービスを停止し、修正ブランチを取り込んでから起動し直してください。設定・原本・DB・旧ジョブは削除しません。

```bash
# launchdで稼働している場合だけ実行。ターミナル起動ならCtrl+Cで停止します。
launchctl bootout "gui/$(id -u)/com.lnzard.pipeline"

git fetch origin
git switch fix/vfr-premiere-compatible-media
git pull --ff-only origin fix/vfr-premiere-compatible-media
source .venv/bin/activate
python -m pip install -e ".[test]"
python -m pip check
python -m pytest -v --junitxml=test-results.xml

# まず手動起動でログと画面を確認します。
lnzard-pipeline --config pipeline.yaml --check
lnzard-pipeline --config pipeline.yaml
```

管理画面で該当の**失敗ジョブの「再試行」**を選びます。「再編集」は新しいカットを選ぶ別操作です。

- 旧 `edit_plan.json`・`final.mp4`・受領情報を変更せず、同じジョブの `compatibility-v1/` 内に共通プラン・互換素材・新MP4・XMLを保存します。
- 元プランのハッシュを親情報として記録し、途中で元プランが変わった場合は停止します。
- 旧MP4をそのまま異なる互換素材のXMLと組み合わせません。初回は新プランからMP4も生成し直します。
- 新MP4の後に再びXML/転送が失敗した場合は、再試行で新MP4を検証して再利用します。
- 全成果物のOUTPUT転送が確認されるまでSMART REUSE履歴は確定しません。履歴は原本のSHA-256へ冪等に記録します。
- OUTPUTのXMLはMacローカルの互換素材を参照します。`compatibility-v1/media/` はPremiereで再編集する間保持してください。互換メディア本体はDriveのOUTPUTへ複製しません。

launchdへ戻す場合は手動プロセスをCtrl+Cで停止し、[既存の起動手順](phase6-operations.md)でbootstrapしてください。二重起動は拒否されます。クラウドへのDrive同期完了は別途Drive for desktopで確認します。

## 単独CLIで既存プランを修復

パイプライン以外でも、原プランを変更せず別名の共通プランを作れます。出力名・メディア用ディレクトリは空き容量のある同期対象外ローカル領域へ指定してください。

```bash
lnzard-prepare --plan edit_plan.json \
  --output edit_plan.compatible.json --media-dir ./compatible-media
lnzard-edit render --plan edit_plan.compatible.json --output compatible-final.mp4
lnzard-premiere --plan edit_plan.compatible.json --output compatible-timeline.xml
```

MP4とXMLは必ず同じ互換プランから両方を新規生成します。元のMP4に対して互換XMLだけを後付けする使い方ではありません。単独MP4 CLIの使用履歴確定タイミングは従来どおりMP4成功時です。全工程成功後に確定したい場合はPhase 6パイプラインを使ってください。

## 回帰検証と制約

新規テストでは、人工音とFFmpeg生成動画で以下を検証します。

- `2610000/89897`、29.97fps、30fps、30/20fps混在VFR、平均が正確に30fpsでもフレーム間隔が変わるVFR
- 元時刻12秒の白フラッシュと音声パルス、0.2秒の音声開始差が互換素材で保持されること
- 450フレームの実MP4、同じプランのXML、独立したOTIO読み戻し、カットIN/OUT・尺・原本ハッシュ
- 元のSHA-256での履歴確定と重複防止、変換失敗・容量不足・互換素材の破損検出
- 旧XML失敗ジョブを模擬し、旧ファイルを保持した再試行、後続XML失敗からの再開、プレビュー

既存110件も含め、最終件数とLinux/macOS・Python 3.11/3.12のCI結果はPRと完了報告に記載します。追加のPython依存はありません。既存のFFmpeg/ffprobe、OpenTimelineIOテスト依存を使います。

全長素材の変換には追加のCPU時間とディスク容量が必要です。2スレッドで処理し、全動画をRAMへ読み込みません。開始前に保守的な容量見積もりと既存の予約容量を確認しますが、他アプリによる消費は防げません。H.264の再圧縮、PCM化・リサンプルのためビット単位の同一画質・波形は保証しません。HDR・色管理・回転メタデータ・非正方形ピクセル・3ch以上など、今回検証していない条件には既存制限が残ります。

VFRの見た目は30fpsへ丸められ、元の全フレームを保存する形式ではありません。映像カットを並べ替えても音声は連続する従来仕様なので、DJの手元と曲の一致は別問題です。クラウドのパルス検証だけで、実撮影時の音声と映像のずれやPremiere固有のサンプリングを保証しません。

対象動画、MacBook Pro M1/8GB・Sonoma 14.2.1・FFmpeg 9.0.2、Premiere Pro実インポートは未検証です。実機では編集冒頭・各カット境界・末尾のフラッシュ/動きと音声、450フレーム等のシーケンス尺、素材再リンクを比較してください。
