# L-Nzard AI VIDEO EDITOR

V1.0の機能包含確認・CIの確認状況・元データを保護するMac M1起動／最小テストは [Mac実機準備](docs/mac-v1-smoke.md) を参照してください。

スマホから10本以上を逐次生成する手順・部分失敗の扱いは [まとめて動画を作る](docs/batch-generation.md) を参照してください。

保存素材の選択と、同じ実時間帯の別アングルも避けるスマホ向けSMART REUSEは [操作・履歴・制約](docs/smart-reuse.md) を参照してください。

名前付き固定編集テンプレートの保存・版選択・1本／3本編集への適用は [固定テンプレートV1](docs/fixed-edit-templates.md) を参照してください。ズーム・テロップ・ドロップ映像演出は未対応です。

既存PRの依存関係・統合順序とMac M1での最短確認手順は [統合確認ガイド](docs/studio-integration.md) を参照してください。

日本語UIからの3本編集は [操作・制約・Mac確認手順](docs/mobile-three-camera.md) を参照してください。

## Mobile PWA — Phase 1

`/mobile/` は統合ホームになりました。AI VIDEO EDITOR・AI VIRAL ANALYZER・AI MULTICAM・MY PROJECTSへの入口、利用条件、画面例は[統合ランチャー](docs/studio-launcher.md)を参照してください。

Galaxyから操作する `/mobile` 画面を追加しました。認証付き素材アップロード・AI編集登録・進捗確認・完成動画の再生／ダウンロードに対応します。既定のlocalhost起動を維持し、遠隔利用は明示的な認証とTailscale内HTTPS設定が必要です。[セットアップ・安全な接続・制約](docs/mobile-pwa.md)を参照してください。実Mac M1・Galaxy・Tailscale接続は未検証です。

DJ動画を安全に取り込むPythonアプリです。現在は **Phase 1（素材のローカル保存）・Phase 2（音楽解析）・Phase 3（縦動画の自動編集）・Phase 4（Premiere用XML）・Phase 5（SMART REUSE履歴）・Phase 6（Drive自動処理・管理UI）** を実装しています。Premiere用XMLの読み込み互換性は実機未検証です。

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
python -m pip install -e ".[test]"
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

`config.yaml`、`.env`、動画、DB、認証情報はコミットしないでください。以降の機能追加は、確認をいただいてから進めます。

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

## Phase 3：DJ動画の通常速度ハードカット編集

取り込んだ動画とPhase 2の音楽解析JSONから、フレーム単位の`edit_plan.json`と1080×1920・30fps・H.264の縦MP4を作成します。フェード等のトランジション、速度変更、生成映像、トレンド解析は行いません。

```bash
python -m pip install -r requirements.txt -e .
# 先に、実際に使用する音源の解析JSONを作成
lnzard-analyze /path/to/DJ.mov --output /path/to/audio-analysis.json
# 同じ動画の音声を連続使用し、15秒の縦動画を生成
lnzard-edit create /path/to/DJ.mov \
  --analysis /path/to/audio-analysis.json --seconds 15 \
  --plan /path/to/edit_plan.json --output /path/to/vertical.mp4
```

`--seconds`は **15・30・45・60・75・90** から選べます。保存先の親フォルダを先に作成してください。元動画・既存MP4・既存JSONは上書きしません。

複数動画や別の音源を使う場合：

```bash
lnzard-analyze /path/to/music.wav --output /path/to/music-analysis.json
lnzard-edit create /path/to/camera1.mov /path/to/camera2.mp4 \
  --music /path/to/music.wav --analysis /path/to/music-analysis.json \
  --seconds 30 --rights /path/to/rights.json \
  --plan /path/to/edit_plan.json --output /path/to/vertical.mp4
```

著作権情報は任意のJSONオブジェクトとして保存できます。未指定なら権利者等はnullです。権利の自動確認や楽曲の取得は行いません。自分の演奏映像でも使用楽曲の公開許諾が必要か確認してください。

```json
{"owner": "権利者名", "license": "利用条件", "permission_note": "許諾の記録・参照先"}
```

### 編集ルール

- OpenCVで約0.5秒ごとに動き・明るさ・照明変化・シャープさ・露出を測定し、PySceneDetectでシーン変化を検出します。暗すぎる・白飛び・ぼけた候補を減点します。
- 冒頭のクリップには利用可能な候補の中で評価の高い場面を配置します。音楽解析のビートに近い時刻を30fpsのフレームへ丸めてカットします。通常は約4拍、ビルドアップでは約2拍の長さを目安にします。
- ドロップ付近のクリップでは動きと照明変化の評価を強めます。直前と同じ素材・同じシーンの連続選択には減点を加えます。同じ素材区間は再利用しません。
- シーン境界を越えない素材区間から選択します。細切れの素材しか残らない場合は短いカットにし、ビートに一致できない箇所を計画の警告へ記録します。検出できなかった元動画内のカットは残る可能性があります。
- 画角は**中央クロップ**で9:16にします。顔・人物・DJ機材の追跡はなく、端にある被写体は切れることがあります。黒帯は付けません。回転情報はFFmpegの標準処理に任せます。
- 音声は最初の動画（`--music`指定時はその音源）の先頭から連続使用し、並べ替えたクリップの元音声は混ぜません。ビートと映像カットは同期しますが、DJの手元や口元と元の演奏音が一致する保証はありません。別カメラの時刻合わせや音声照合は未実装です。

### 編集計画と再出力

`lnzard.edit.v1`形式の計画に、元ファイル、サイズ・更新時刻、映像特徴、音源と権利情報、警告を保存します。時刻単位は`timebase = 1/30`秒で、すべての映像区間は整数の開始・終了フレーム（終了は含まない）です。元動画のFPSにかかわらず、`source_in_frame / 30`秒へシークして30fpsに変換します。速度は常に1です。この同じ形式をPhase 4のPremiere用XML生成にも使用します。

```bash
# 計画だけを作成（MP4はまだ作らない）
lnzard-edit create /path/to/DJ.mov --analysis /path/to/audio-analysis.json \
  --seconds 15 --plan /path/to/edit_plan.json --output /path/to/vertical.mp4 --plan-only
# 保存した同じ計画からMP4を生成
lnzard-edit render --plan /path/to/edit_plan.json --output /path/to/vertical.mp4
```

保存後に素材のサイズ・更新時刻が変わっていたらレンダリングを拒否します。この確認はファイルハッシュの代わりではなく、同じサイズ・更新時刻を保った変更までは検出しません。Phase 2 JSONの音源パスは一致確認しますが、解析後の音源の変更を完全には検出できないため、変更した素材は再解析・再計画してください。

### エラーとフォールバック

- JSON未指定・破損・別音源・音楽解析失敗：警告付きで定間隔カットへフォールバックします。
- シーン検出や映像特徴解析の失敗：警告付きで先頭からの通常カットを使用します。素材そのものをデコードできない場合は出力を中止します。
- 映像の総尺または音源の長さ不足：エラー。自動ループ・速度変更・音源の繰り返しはしません。
- 音声なし：既定ではエラー。明示的な`--allow-silent`指定時だけ無音MP4を生成します。音声ストリームはあっても無音の動画はその無音を維持します。
- 素材・出力はローカルディスクを推奨します。各クリップを一時MP4へ変換してから結合するため、元素材以外に一時動画の空き容量が必要です。通常の成功・失敗時に削除しますが、強制終了・電源断では`.lnzard-render-*`が残る場合があります。
- 計画はレンダリングより先に保存します。MP4生成に失敗しても計画は残るので、原因解消後に`render`で再試行できます。途中のMP4は最終出力として公開しません。

### FPS・同期・性能の限界

異なるFPSの動画は30fpsのCFRへ変換します。通常速度を保つため必要に応じてフレームを間引き・複製します。音声は開始オフセットを考慮して48kHzへリサンプルし、出力の長さ・映像フレーム数を検証します。VFR素材や特殊なタイムスタンプ、スマホのHDR、回転情報を持つ全形式での正確さは保証していません。HDR色管理・音量マスタリングは未実装です。

OpenCVの特徴抽出は縮小フレーム、レンダリングはCPU版libx264を使います。M1のハードウェアエンコーダーは使用しません。解析スコアは見せ場を保証するものではなく、照明フラッシュが高評価になる場合があります。元動画自体の解像度や画質を改善する処理ではありません。

MacBook M1実機での処理速度、実DJ素材での見栄え、Drive監視からの自動編集連携は未検証・未実装です。Cloudの検証記録は`docs/phase3-validation.md`を参照してください。

## Phase 4：Premiere Pro用FCP7 XML

非標準FPS・VFRでXML生成に失敗する場合は [互換メディアと安全な再試行](docs/vfr-premiere-compatibility.md) を参照してください。Phase 6では必要な素材を30fpsへ実変換し、MP4/XML共通の互換プランを使います。原本は保持します。

Phase 3で保存した **同じ`edit_plan.json`** から、MP4とPremiere用XMLを個別に生成します。XML生成時に解析・素材選び・カット位置の再計算は行いません。OpenTimelineIOは独立した読み戻しテストに使用し、通常のXML出力に追加のOTIOインストールは不要です。

### MacBook M1での導入と出力（実機未検証）

Python 3.11以降、FFmpeg、ローカルに保存した元素材が必要です。Homebrewが導入済みの場合：

```bash
brew install python@3.11 ffmpeg
cd /path/to/lnzard-ai-video-editor
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -e .
# 同じ保存済みプランから両方を出力
lnzard-edit render --plan /path/to/edit_plan.json --output /path/to/final.mp4
lnzard-premiere --plan /path/to/edit_plan.json --output /path/to/final.xml --name "L-Nzard 30s"
```

出力先の親フォルダは先に作成してください。既存MP4・XMLは上書きしません。原本と編集プランを変更・削除しません。音声なしのプラン（`audio: null`）では音声クリップを作りません。

外部BGMを指定したい場合は、**XML出力時ではなくPhase 3のプラン作成時**に`--music /path/to/BGM.wav`またはMP3を指定してください。これによりMP4とXMLで音源が変わるのを防ぎます。詳細はPhase 3の例を参照してください。

XML内の素材パスはローカル絶対パスをエンコードした`file:///...`です。日本語・空白・`&`もエスケープします。Google DriveのWeb URLは受け付けません。実運用ではMacBookの同期対象外の保存フォルダを参照してください。Cloudで生成したXMLの`/workspace`や`/tmp`はMacには存在しないため、そのままの読み込み用ではありません。素材をMacに置き、Mac上の正しいパスを持つプランから出力してください。パスを変える場合はMP4とXMLの共通プランとして一度だけ修正し、両方ともその同じプランから生成します。

### 再現する内容

- FCP7互換の`xmeml version="5"`（Final Cut Pro Xの`.fcpxml`とは別形式）
- 1080×1920・30fps・NDF・開始タイムコード00:00:00:00のシーケンス
- 映像1トラックのクリップ順、ハードカット、タイムラインIN/OUT、ソースIN/OUT
- 30fpsの整数クリップ時計と元ファイル本来のFPSメタデータを分けて記録。秒数への往復や区間ごとの丸め加算は行いません。24fps・60fps・29.97fps（30000/1001）の素材で構造を検証しています。
- Phase 3の連続音声を独立した音声トラックに配置。素材動画の音声は`embedded_source_audio`、プラン内の動画以外の音源は`external_bgm`として名前・ログ情報に記録します。並べ替えた映像各カットの付属音声を重ねることはありません。
- モノラルは1トラック、ステレオは左右それぞれのソースチャンネルを参照する2トラック。外部WAV/MP3と権利情報のログ記録に対応します。
- `Basic Motion`のScale・Center・Rotationで中央寄せと画面を埋める拡大を記録。倍率は`max(1080/素材幅, 1920/素材高) × 100%`です。シーケンス境界で左右を切り落とす想定です。

クリップの30fps時計とファイルのネイティブFPSの区別はOpenTimelineIOで読み戻して検証していますが、**Premiere側のFPS解釈・実フレームの選ばれ方は未検証**です。24fps等にはそもそも1/30秒ごとの実フレームがなく、MP4の間引き・複製とNLEのサンプリングは完全一致を保証できません。ソースIN/OUTは30fpsに正規化したプランのフレーム位置であり、元動画の「24fpsで数えたフレーム番号」を直接書いたものではありません。

### 対応しない内容・明示的なエラー

- 未準備のVFR・非標準FPS・1ms超の音声開始差は、直接のXML出力では拒否します。Phase 6パイプラインは必要な素材を互換コピーへ変換し、カットを保った共通プランからMP4とXMLを生成します。単独CLIでは先に`lnzard-prepare`を使ってください。回転メタデータ・非正方形ピクセル・3チャンネル以上など未検証条件の制限は残り、すべての素材のXML化を保証するものではありません。
- FFmpegの正確なスケーラー・クロップのピクセル丸め、フレーム複製、リサンプラー、AACエンコーダー、HDR色変換をXMLで再現しません。Basic Motionは幾何学的な近似であり、見た目のピクセル一致は未検証です。
- 音声は元ファイル参照です。MP4での48kHzリサンプルやAAC圧縮後の波形そのものを埋め込みません。元動画との手元・口元同期が保証されない点はPhase 3と同じです。
- トランジション、速度変更、タイトル、音量マスタリング、人物追跡などを追加しません。

### 安全性と検証の範囲

XML生成前に素材の存在・ローカルパス・サイズ・更新時刻・FFprobeメタデータ・フレーム時刻を確認します。ファイルサイズと更新時刻の比較は内容ハッシュによる完全性保証ではありません。XMLを書き出す前に構文とプランのカット数・位置・素材参照・音声配置・中央クロップ指定を検証します。原本が見つからない、プランが不正、既存出力がある場合はエラーにし、途中XMLを公開しません。

これはXML構文・編集データの整合性検証であり、AppleのDTDによる妥当性検証やAdobeによる互換認証ではありません。**Premiere Pro実機はないため、読み込み互換性は未検証です。** Premiere Pro 2024・2025・2026を含め、特定バージョンでの動作保証はしていません。FCP7インポーター、Basic Motion、ステレオトラック、スケールの解釈、環境設定やコーデックの挙動にはバージョン依存性があります。

MacでPremiere Proの「ファイル→読み込み」からXMLを選び、シーケンス寸法・カット位置・素材IN/OUT・中央クロップ・左右音声・同期をMP4と比較してください。素材がオフラインになった場合はMacのローカル素材へ再リンクします。Cloud上の構文検証だけで読み込み成功とは判断しないでください。

開発用テストには `.[test]` でpytest・httpx・OpenTimelineIO 0.18.1・otio-fcp-adapter 1.0.0をまとめて導入します。OTIO単体には `fcp_xml` が含まれず、`opentimelineio[adapters]` というextraもありません。FCP7アダプターは別パッケージのインストールで自動登録され、通常は環境変数やプラグインの手動登録は不要です。

Mac実機で `Could not find plugin: 'fcp_xml'` が発生した場合の原因・再テスト手順は [OTIO修正手順](docs/otio-fcp7-testing.md) を参照してください。

```bash
python -m pip install -e ".[test]"
python -m pytest -v --junitxml=test-results.xml
```

検証記録は`docs/phase4-validation.md`を参照してください。Phase 5には進んでいません。

## Phase 5：SMART REUSE素材使用履歴

同じ動画から繰り返し編集するとき、過去の完成MP4で使った場面をSQLiteへ記録し、次の編集で未使用区間を優先します。素材はSHA-256で識別するため、別名・別フォルダへのコピーでも同一内容なら同じ素材として扱います。同じ内容の動画を1つのプランに重複指定するとエラーにします。再エンコードなどでバイト列が変わった動画の同一映像判定は行いません。

### 通常の使い方

既存の仮想環境で更新し、履歴DBはMacの同期対象外のローカルフォルダに置いてください。素材・プラン・完成MP4とDBの保存先を別にします。Phase 1の取り込みDBとは別の専用DBです。

```bash
source .venv/bin/activate
python -m pip install -r requirements.txt -e .
# 毎回同じDBを指定するため、シェルの起動設定等にも設定しておくと便利です。
export LNZARD_HISTORY_DB="$HOME/LNzardLocal/state/smart_reuse.sqlite3"

lnzard-edit create /path/to/DJ.mov --analysis /path/to/audio-analysis.json \
  --seconds 30 --reuse-mode prefer_unused \
  --plan /path/to/edit-01.json --output /path/to/short-01.mp4
# 同じ素材・同じDBで別のプランを作成すると、前回の使用区間を考慮します。
lnzard-edit create /path/to/DJ.mov --analysis /path/to/audio-analysis.json \
  --seconds 30 --plan /path/to/edit-02.json --output /path/to/short-02.mp4
```

DBの指定優先順は、作成時は`--history-db` → `LNZARD_HISTORY_DB` → **現在の作業フォルダの`.lnzard/reuse.sqlite3`** です。新しいプランには解決済みの絶対DBパスを記録します。作業フォルダが変わっても同じ履歴を使うため、実運用は環境変数か絶対パスでの明示指定を推奨します。`.env`を自動で読み込む機能はありません。

### 編集モードとスコア

| モード | 動作 |
| --- | --- |
| `prefer_unused`（既定） | 元の映像・ドロップ・連続シーンの評価に、履歴重複率×0.40を減点 |
| `allow_reuse` | 履歴重複率×0.12の弱い減点で再利用を許容 |
| `ignore_history` | 履歴による選択の減点をしない。完成したMP4の履歴は記録する |

未使用を強制する仕組みではありません。低品質な未使用区間より評価の高い使用済み区間が勝つことがあります。全区間使用済みでも編集でき、従来の1プラン内での同一区間の重複禁止は維持します。使用済み区間の境界も候補に加えますが、ビートに合わせるカット尺は元の編集ロジックで決定します。

区間は30fpsに正規化した整数フレームの`[IN, OUT)`（OUTを含まない）です。重複率は「候補区間のうち、過去に一度以上使用したフレーム数 ÷ 候補フレーム数」。過去の履歴が重なっていても和集合として計算し、二重計上しません。

各カットの`history_overlap_ratio`は**プラン作成時点**の履歴に対する値です。`ignore_history`では履歴を参照しないためnullです。`smart_reuse`に選択モード・DBパス・減点係数を保存し、元素材には`sha256`を記録します。

### 完成時だけ履歴を確定

- プランだけの生成・`--plan-only`・XML出力では使用済みにしません。
- MP4の映像・音声・フレーム数を検証した後、SQLiteトランザクション内で使用履歴を準備し、既存ファイルを上書きしないMP4公開に成功してからDBをコミットします。
- FFmpeg失敗、SQLエラー、出力名の衝突では履歴をロールバックします。公開後にDB確定が失敗した場合は、その処理自身が新しく公開した出力だけを取り消します。原本・既存の完成動画は変更・削除しません。
- 同じ映像編集内容の再レンダリングは重複登録しません。編集IDは素材ハッシュ・ソース区間・タイムライン位置・出力設定から決定し、出力名や素材の別名に依存しません。音源だけが異なる同じ映像編集も1つの使用履歴として数えます。履歴には最初の出力パスを記録します。
- 既存のPhase 3/4プランも`lnzard-edit render`から出力すれば記録できます。新プランの再出力ではプランに保存したDBを使い、`render --history-db ...`で変更できます。Python APIの古いプランには自動DB指定がないため、`render_plan(plan, output, history_db=...)`と明示してください。

SQLiteとファイル公開をOS全体で完全に1つの原子操作にはできません。通常の例外ではロールバックしますが、MP4公開とDBコミットの間の強制終了・電源断では、完成ファイルだけが残る可能性があります。その場合は同じ保存済みプランを**別の未使用出力名**へ再レンダリングし、履歴を確定してください。元の完成ファイルは自動削除しません。

同時に複数のプランを作ると同じ履歴スナップショットを参照して同じ未使用場面を選ぶ場合があります。DBへの書き込み・重複登録はトランザクションと一意制約で保護しますが、場面の事前予約は行いません。

### 一覧・重複率・確認付きリセット

```bash
lnzard-history list
lnzard-history list --json
# 30fps時計のソース区間について、現時点の重複率を調べる
lnzard-history overlap /path/to/DJ.mov --in-frame 300 --out-frame 600
# 特定DBを参照する場合、--dbはサブコマンドより前に置く
lnzard-history --db /path/to/smart_reuse.sqlite3 list
```

一覧は編集ID・素材SHA-256・ソースとタイムラインのフレーム区間・記録時刻（UTC）・最初の出力パスを持ちます。通常表示は素材・ソース区間・時刻・出力パスを表示し、全項目は`--json`で取得できます。

```bash
# 対話環境ではRESETの入力を求める。非対話環境で確認指定がなければ中止。
lnzard-history reset
# 自動化では、この明示的な確認指定が必須
lnzard-history reset --confirm RESET
# 特定の素材だけをリセット（SHA256はlistで確認）
lnzard-history reset --sha256 <64桁のSHA256> --confirm RESET
```

リセットは履歴だけを消し、素材・MP4・編集プラン・XMLは削除しません。リセット後はその場面を未使用として再び選べます。履歴DBの紛失・別DBへの切り替えでも過去の選択を参照できなくなるため、バックアップを推奨します。使用中のDBをコピーする場合はSQLiteのバックアップ機能を使い、WALファイルを無視して単体コピーしないでください。

### MP4とXML・性能・未検証項目

```bash
# すでに保存した同じプランを両方へ使用（再計画しない）
lnzard-edit render --plan /path/to/edit-01.json --output /path/to/short-copy.mp4
lnzard-premiere --plan /path/to/edit-01.json --output /path/to/short-01.xml
```

XML生成時に履歴でカットを変更することはありません。元素材のハッシュはメモリへ全体を読み込まず1MiBずつ計算しますが、大容量動画ではプラン作成・レンダリング前の読み取り時間が増えます。ハッシュ一致はバイト列の同一性であり、映像の見た目の類似検索ではありません。

MacBook M1実機・実DJ素材での長期運用、強制電源断の復旧は未検証です。Premiereの読み込み未検証とPhase 4の制限も継続します。テストは利用者の実DBに触れない一時DBで実行します。検証記録は`docs/phase5-validation.md`を参照してください。Phase 6には進みません。


## Phase 6：Drive自動処理・管理UI

Google Drive for desktopのINBOXから原本をローカルへ取り込み、音楽解析→SMART REUSE編集→MP4/XML→OUTPUTへの転送を自動処理します。ブラウザのローカル管理UIでジョブ・設定・エラー・プレビューを確認できます。

```bash
python -m pip install -r requirements.txt -e .
cp pipeline.example.yaml pipeline.yaml
# drive_root / local_rootを実際のパスへ変更し、Driveの4フォルダを先に作成
lnzard-pipeline --config pipeline.yaml --check
lnzard-pipeline --config pipeline.yaml
```

Macのブラウザで`http://127.0.0.1:8765`を開きます。外部公開はしません。設定、Drive同期手順、launchdの起動・停止、障害復旧、変更ファイル一覧は [Phase 6運用手順](docs/phase6-operations.md) を参照してください。検証結果は [Phase 6検証記録](docs/phase6-validation.md) にまとめています。

**OUTPUTへのローカルコピー完了とDriveのクラウド同期完了は別です。** Phase 6のSMART REUSEはMP4・XML・OUTPUTの検証後に確定します。XML失敗や転送失敗を完全成功とは扱いません。

MacBook M1・実Google Drive・launchd・Premiere実機は未検証です。非標準FPS/VFRには互換メディア準備を追加しましたが、回転情報・色管理などの未検証条件は残り、あらゆるスマホ動画の自動処理を保証するものではありません。

## AI MULTICAM EDITOR（初版）

取り込み済みの3〜16カメラをStudioでグループ化し、音声同期の結果を確認してから、自動切り替えした縦MP4とPremiere XMLを生成できます。単一動画モードは維持します。

[調査結果・3本でのMac確認手順・同期仕様・制限](docs/ai-multicam-editor.md)を参照してください。初版はルールベースで、音響同期が曖昧な場合は手動オフセットを使います。高度な人物認識やトレンド解析は行いません。

### AI VIRAL ANALYZER（参考動画解析）

正当に利用できるローカル参考動画を解析し、カット・映像特徴・音楽との関係をJSONに保存します。Studioの「参考動画解析」から登録・比較・編集スタイル保存ができます。既存の監視ジョブと使用履歴には影響しません。URL取得・自動OCR・投稿・自己学習は実装していません。

[導入・CLI・文字注釈・スタイル適用・制限](docs/viral-analyzer.md)
