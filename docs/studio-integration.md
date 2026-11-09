# L-Nzard Studio：既存PR統合とMac M1確認

## 調査したブランチと統合順序

GitHubのPR head参照とGit履歴を取得して確認しました。基点のmainは `0d23d8d`。PRのOpen／Draft／チェック結果はGitHub APIから取得できない場合があり、Gitの参照だけでは判定しません。

| PR | head | 内容・依存関係 | 重複・競合・残る制約 |
|---|---|---|---|
| #9 | `cc9acb3` | 同期検査、連続マスター音声、ビート切替、MP4/XML、PC API | mainのモバイル追加前から分岐。dashboard/jobs/pipeline等の統合が必要。Macの音声相関問題は未再現 |
| #10 | `f6067e4` | ローカル参考動画分析、比較、スタイル保存、CLIでの明示適用 | #9とdashboard/edit_plan/依存定義等を共有。TikTok URL取得・自動学習・UIからのスタイル適用は未実装 |
| #12 | `d335ebd` | #9を親とする音声テスト・読み取り専用診断・調査文書 | 3ファイルは既存統合版と同一。ランタイム音声補正ではなく、Mac原因確定でもない |
| #13 | `06f3a8d` | 統合版 `2f51478` の上にモバイルランチャーと解析導線 | #9/#10とmainのモバイル機能を含む。旧英語ランチャーは日本語UIで置換済み |
| #14 | `26876f7` | mainから独立した日本語かんたんUI、Playwright CI設定 | #15に内容を再利用済みだが祖先ではなかった。画面・client.js・テスト等を後から単純マージすると8ファイルで競合 |
| #15 | `a53c053` | #13を親とし、日本語UIから3本編集を接続 | #14相当を取り込み、3本同期後の自動続行と認証付きXML/同期結果APIを追加。別撮り3本は非対応 |

`integration/pr9-pr10-mobile` はmain＋#9の統合 `b51d007`（#12相当ファイルを含む）に#10を統合したブランチです。#9/#10のheadと現在mainの単純な二点差分には、分岐後のモバイル追加が削除のように見えるので、その差分をパッチとして上書きしないでください。

この `integration/studio-m1-ready` は#15を基点に、#12と#14をローカルの統合履歴へ取り込みました。#14との競合は#15の対応版を保持して解消し、両マージ後のファイル内容は#15と完全一致することを確認しています。その後の変更は確認用テストと文書だけで、ランタイム・DBスキーマ・設定・音声閾値を変更していません。既存PRのGitHubマージ／クローズは行っていません。

レビュー順は **#9と#12 → #10 → #13 → #14の日本語UI → #15の3本接続 → この統合差分** です。別々にmainへ重ねる操作を推奨する意味ではありません。最終的にmainへ取り込む場合は総監督がこの統合版全体のPRを承認し、重複するPRの扱いを判断してください。この統合PRはmainをベースにして全体を確認できます。

## 現在使える機能

- 日本語 `/mobile/`：1本編集、3本編集、アップロード、進捗、完成一覧／編集履歴、MP4の再生・保存。3本編集では同期推定値とXML保存も表示。
- 1本編集：既存のビート解析・自動カット・縦型MP4・XML出力。単一ワーカー、素材の検証コピー、SMART REUSE履歴を維持。
- 3本編集：同時撮影の共通音声を検証し、合格時だけ続行。CAM1の連続音声で編集。無音・不一致・曖昧な同期・過大なドリフトは日本語で停止。
- `/mobile/viral` または `/viral`：Macの専用references内の動画を分析・比較し、スタイルJSONを保存。適用は既存CLIの `--style` 明示指定のみ。自動学習・自動OCR・TikTokの外部取得は行いません。

認証・Origin/CSRF・Cookie・PWAの非キャッシュ方針、保存先、Tailscale設定は維持しています。既存の完成動画や履歴は消しません。参考動画のスマホアップロードは未対応です。3本グループの保存素材再利用は [SMART REUSE](smart-reuse.md) で接続しています。

## MacBook M1：最短の確認手順（帰宅後のみ）

### 1. 既存作業を保護し、別チェックアウトでテスト

Macの元リポジトリで実行します。マージ途中でも元ツリーのブランチ変更・reset・cherry-pickは不要です。下の新規フォルダが既にある場合は別名にしてください。

```bash
git status
LNZARD_STUDIO_ORIGINAL="$PWD"
git fetch origin refs/heads/integration/studio-m1-ready
git worktree add --detach ../lnzard-studio-m1-check FETCH_HEAD
cd ../lnzard-studio-m1-check
python3 --version
# Python 3.11以上、既存のffmpeg/ffprobeが必要
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
ffmpeg -version
env -u LNZARD_MOBILE_ORIGIN -u LNZARD_MOBILE_TOKEN .venv/bin/python -m pytest -q tests/test_multicam.py tests/test_mobile.py tests/test_mobile_multicam.py tests/test_mobile_launcher.py tests/test_viral.py
LNZARD_STUDIO_CHECKOUT="$PWD"
```

テストだけOrigin／Tokenを解除します。親シェルの既存値は変更しません。テストは一時領域の合成動画・DBを使い、元の `pipeline.yaml` をロードしません。既存サーバーに接続しません。

まず `test_real_multicam_mp4_xml_audio_and_vfr` の相関 `>0.9` がM1でも通ることを確認します。失敗した場合はアプリの実素材確認へ進まず、[音声診断](multicam-audio-investigation.md)の手順でFFmpeg版、開始時刻、順次PCMとの相関を確認してください。診断の最良ラグで出力をずらして合格扱いにしないでください。#12は原因の確定やMac実機修正の完了を意味しません。

### 2. 実素材による動作確認

既存アプリを通常の方法で停止し、Finder等で設定・local_root（originals/state/jobs/mobile-uploads/viralを含む）・必要なOUTPUTのバックアップを確保します。稼働中のSQLiteファイルだけをコピーしないでください。INBOXの未処理動画や既存の待機ジョブは起動時に処理され得るため、意図しない仕事が残っていないことを先に確認します。フォルダやジョブを勝手に削除して空にしません。

同じbashセッションで元ディレクトリに戻して起動すると、既存YAML内の相対パスも従来と同じ基点で解決されます。`--check`も保存ディレクトリやDBの初期確認を行うため、バックアップ後に実行します。

```bash
cd "$LNZARD_STUDIO_ORIGINAL"
"$LNZARD_STUDIO_CHECKOUT/.venv/bin/python" -m lnzard.pipeline_cli --config "$PWD/pipeline.yaml" --check
# 既存のOrigin・Tokenを既存の安全な手順で注入したシェルを使う
"$LNZARD_STUDIO_CHECKOUT/.venv/bin/python" -m lnzard.pipeline_cli --config "$PWD/pipeline.yaml"
```

同じ保存先を扱うパイプラインを2個起動しません。トークンを表示・再生成・コミットせず、既存のTailscale Serveをそのまま使います。新しいServe設定、Funnel、外部公開は不要です。

1. Galaxyで既存のHTTPS URLの `/mobile/` にログイン。従来の完成一覧が残っていることを確認。
2. 「1本で作る」で許可済みの素材を送信し、進捗→縦型MP4の再生・保存を確認。OUTPUTに `timeline.xml` がありPremiereで開けることも確認。
3. 「3本で作る」で共通の音楽と手拍子を含む同時撮影3本を送信。[3本編集の手順](mobile-three-camera.md)に従い、冒頭・中間・末尾の同期、音声の連続性、カメラ切替、MP4/XML保存を確認。
4. `/mobile/viral` で既存references内の利用許可済みローカル動画を解析・比較し、スタイル保存。適用は[既存CLI手順](viral-analyzer.md)で、未使用の出力名を指定。UIから自動適用できるとは扱わない。
5. 正常停止→同じ設定で再起動→再ログインし、完成一覧・元動画・編集／使用履歴・解析結果が残ることを確認。ログアウト後に動画・XML・解析APIへアクセスできないことを確認。

通常の編集確認では新しいジョブと履歴が追記されます。ロールバックは新プロセスを正常停止し、元のチェックアウトと元の仮想環境から従来どおり起動します。DBの削除・リセットは不要です。失敗した成果物も自動で消さず、原因を確認します。

## 自動検証と残る問題

クラウドでは外部ソケット接続を禁止し、TestClientとモックしたブラウザでテストします。既存の1本／3本の実FFmpeg MP4/XML生成に加え、再起動時のジョブ・設定・原本・成果物・履歴・解析スタイルの保持を検証します。解析画面も360/412pxで操作し、未実装表示、明示的な解析・比較・スタイル保存を確認します。既存の日本語／3本画面は360/412/768/1440pxを検証します。

GitHub ActionsはLinux/macOS × Python 3.11/3.12を維持します。APIが拒否された場合はActions結果を未確認と報告します。

未解決：Mac固有の過去の音声相関0.0032767はクラウドで再現せず、原因未確定。実Mac M1のFFmpeg/ARM動作・速度・メモリ、Galaxy/Tailscale、Premiereでの音声・素材リンクは未検証です。スマホの背景アップロード、別撮り3本、自動学習は非対応。現在の保存方式はMacローカル＋Drive前提で、Railwayへの単純移設はできません。

### 今回のクラウド結果

| 実行環境 | 結果 |
|---|---|
| Linux / Python 3.11.17 / FFmpeg 7.1.5 | 183 passed、363.94秒 |
| Linux / Python 3.12.14 / FFmpeg 7.1.5 | 183 passed、364.50秒 |

失敗・エラー・スキップなし。両環境とも既存Starlette/AnyIOの非推奨警告が1件あります。上記はMac/ARMでの結果ではありません。GitHub APIは403で拒否され、Actionsの結果とPRメタデータは取得できませんでした。
