# PR #9 音声同期テストの調査とMacでの取り込み

## 現時点の結論

**Macで報告された相関0.0032767は、クラウドでは再現していません。原因確定・Mac実機での修正完了とは扱えません。** MacのFFmpegバージョン、マージ中の `render.py` 等の差分、以下の診断結果が追加で必要です。

PR #9の `cc9acb3` を調査しました。

- `multicam.py`: 共通開始120フレーム、基準マスターの音声INも120フレーム（4秒）。15秒の出力はマスターの4〜19秒に対応します。CAM2をマスターにすると、そのカメラの開始差2秒を引いてINは60フレームです。
- `render.py`: カットごとは映像のみ。最後にマスター音声を1回だけ読み、48kHzへ変換→容器原点に対する開始オフセットを復元→`source_in_frame * 1600` サンプルから切り出し→PTSを0に戻します。カメラ切り替えで音声を継ぎ直す処理はありません。
- `video.py`: `audio_offset_seconds` は音声開始時刻とコンテナ開始時刻の差。`compatibility.py` は変換済み素材の時刻を同じ原点へ正規化します。今回の合成マスターは開始差0で、VFR変換対象は別のカメラです。
- 既存テストの参照音声には入力側 `-ss 4` を使っています。AACのシークにはプリロールやedit listの処理が関係するため、参照時計をこの操作に依存させないようにしました。ただし、**これが報告されたMacの失敗原因だという証拠はまだありません**。

本変更は参照音声を先頭から復号してサンプルで切り出し、エンコード前の独立したPCMとも比較します。閾値 `> 0.9`、カット前後の5区間、映像フラッシュ／音声パルスの時刻検証は維持しています。出力をずらして合格させる処理はありません。CAM2マスターと外部音源の非整数秒INを、48kHzの厳密なサンプル時計で実レンダリングする回帰テストも追加しました。

**ランタイム、モバイル認証、Tailscale設定、pipeline.yaml、トークン、既存動画は変更しません。** 根拠なく出力時刻を補正する変更は加えていません。スマホの実Tailscale接続は未検証です。

## クラウドで得た証拠

Linux / Python 3.12 / FFmpeg 7.1.5で、元の失敗対象テストは変更前から成功しました。8kHzでの出力とマスターの順次復号区間の相関は約0.988、エンコード前PCMとの相関も各区間約0.985です。

公式FFmpegの `n8.0.3`（commit `8ae0b34901ba60a802f183ee75a250a9fc3e09a5`）を別の一時領域に最小構成でビルドし、同じ入力・音声フィルター・AAC mux処理・参照復号を比較しました。5区間とも相関0.98以上で成功しました。これはLinuxでの音声経路の比較であり、Mac ARMやFFmpeg 8の全機能テストではありません。

追加の診断では48kHzでマスターの4秒目＝192000サンプルに一致し、開始差は0サンプル、各区間の相関は0.9998以上でした。意図的にマスターの0秒目から出力した負例では診断が終了コード1になり、位置ずれを正しく拒否しました。

## 統合回帰の検証結果

クラウド内でPR #9とスマホ版を含むmainを一時統合し、全148件（既存120＋マルチカメラ14＋モバイル14）が成功しました（282.32秒、失敗・エラー・スキップなし、Starlette/AnyIO非推奨警告1件）。マルチカメラAPIの認証・CSRF拒否、Chromium Android相当360/412pxでのログイン→アップロード→実動画生成・再生→ダウンロード→ログアウトも成功しました。一時統合は検証後に元へ戻し、このPRにモバイルのコードやdashboard.pyの解決結果は含めません。実Macで手動解決されたファイル自体を検証した結果ではありません。

## Macのマージ途中状態に適用する手順

**先に `git status` を確認してください。現在の `integration/pr9-pr10-mobile` に留まり、`git reset`、`git checkout --ours .`、`git add -A`、mergeの中断は行いません。** `dashboard.py` の手動解決はそのまま保持します。マージ途中の `cherry-pick` は使わず、対象3ファイルだけのパッチを適用します。

```bash
git status
git fetch origin refs/heads/fix/multicam-audio-reference:refs/remotes/origin/fix/multicam-audio-reference
LNZARD_AUDIO_PATCH=$(mktemp /tmp/lnzard-audio-patch.XXXXXX)
git diff origin/fix/multicam-audio-reference^ origin/fix/multicam-audio-reference -- tests/test_multicam.py scripts/diagnose_multicam_audio.py docs/multicam-audio-investigation.md > "$LNZARD_AUDIO_PATCH"
git apply --check "$LNZARD_AUDIO_PATCH" && git apply --index "$LNZARD_AUDIO_PATCH"
```

パッチ確認に失敗したら、ローカル変更との衝突を調べてください。強制適用やファイルの丸ごとの置き換えはしません。上のブランチの先頭は修正コミット1件で、PR #9の先頭を親とします。

`dashboard.py` に競合マーカーが残っていないことと、MobileOptions/install_mobileの統合、モバイルの安全性ミドルウェア、マルチカメラの各APIが両方残っていることをレビューします。解決済みなのにGit上で未解決なら、そのファイルだけを明示的にstageしてください。

```bash
git diff -- src/lnzard/dashboard.py
git add src/lnzard/dashboard.py
git diff --name-only --diff-filter=U
git diff --cached --check
```

未解決ファイルの一覧が空であることを確認します。まだマージコミットはしません。

### テストだけ環境変数を解除

既存のlocalhost APIテストはモバイル遠隔モードを想定していません。以下の `env -u` は**テスト子プロセスだけ**に作用し、Macの設定ファイル・起動済みサーバー・親シェルのトークンを変更しません。モバイルの認証テストは明示的な設定で認証と拒否を引き続き検証します。

```bash
source .venv/bin/activate
ffmpeg -version | head -1
LNZARD_AUDIO_TEST_ROOT=$(mktemp -d /tmp/lnzard-audio-tests.XXXXXX)
env -u LNZARD_MOBILE_ORIGIN -u LNZARD_MOBILE_TOKEN python -m pytest tests/test_multicam.py tests/test_mobile.py -v --basetemp "$LNZARD_AUDIO_TEST_ROOT/pytest" --junitxml "$LNZARD_AUDIO_TEST_ROOT/results.xml"
```

PR #9の12件＋追加2件＋モバイル14件の組み合わせでは28件です。PR #10等の取り込み状況で全体の件数は異なります。

成功しても実機動画の同期まで保証されません。全回帰テストも実行し、その後に利用者が現在のマージコミットを判断してください。mainへのマージ・pushはこの手順には含みません。

```bash
env -u LNZARD_MOBILE_ORIGIN -u LNZARD_MOBILE_TOKEN python -m pytest -q --junitxml "$LNZARD_AUDIO_TEST_ROOT/all-results.xml"
```

### 同じテストが失敗した場合

上のテスト生成物を保持したまま、次を実行します。原本やアプリ設定は読み替えません。pytestの出力に別の一時ディレクトリ名が出た場合は、そのテスト生成ファイルのパスに合わせてください。

```bash
python scripts/diagnose_multicam_audio.py --source "$LNZARD_AUDIO_TEST_ROOT/pytest/multicam0/camera0.mp4" --output "$LNZARD_AUDIO_TEST_ROOT/pytest/test_real_multicam_mp4_xml_aud0/final.mp4" --start-frame 120 --duration-frames 450

git diff origin/feature/ai-multicam-editor -- src/lnzard/render.py src/lnzard/video.py src/lnzard/multicam.py
```

診断はトークン・設定ファイル・環境変数を読み出さず、入力音声を読むだけです。`passed_without_alignment` がfalseなら不合格のままです。

- `diagnostic_only_best_source_second` が0付近：マスターINが反映されていない可能性。マージ後のrendererとPR #9の差分を確認します。
- 開始誤差が一定で小さい：AAC priming、PTS、オフセット処理の差を調査します。
- `input_seek_vs_sequential_correlation` だけ低く、未補正の出力相関は高い：旧テストの入力シークによる参照音声を疑います。
- 区間ごとに出力相関が悪化：時刻ドリフトや素材の相違を疑います。

いずれも値を見ずに補正量を決めたり、相関閾値を下げたりしません。FFmpegの先頭行、診断JSON、失敗traceback、上の対象ファイル差分を共有すると、次の修正を絞り込めます。接続トークンや環境変数の値は共有不要です。
