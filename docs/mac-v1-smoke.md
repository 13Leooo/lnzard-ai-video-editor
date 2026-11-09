# Studio V1.0：Mac M1での最短確認

## 確認済みの範囲

実行コードの基点は `feature/mobile-batch-generation` の `45a660b` です。日本語UI・1本／3本編集・ローカル動画分析・固定テンプレート・SMART REUSE・一括生成が全て含まれます。新機能や実行コードの変更はありません。

| 機能 | 含まれる実装コミット |
|---|---|
| Multicam／動画分析 | `cc9acb3`／`f6067e4` |
| 音声診断／スマホ統合UI | `d335ebd`／`06f3a8d` |
| 日本語UI／3本接続 | `26876f7`／`a53c053` |
| 固定テンプレート／SMART REUSE／一括生成 | `53cc194`／`0c92dad`／`45a660b` |

全てGit履歴上の祖先として確認しました。同じ実行コードの直近クラウド結果はLinux／FFmpeg 7.1.5、Python 3.11.17と3.12.14で各214件成功です。Macでの成功を示す結果ではありません。

GitHub Actionsの状態取得は `api.github.com` が403となり、再試行も拒否されました。CIの成功・失敗・競合状況は未確認です。[Actions画面](https://github.com/13Leooo/lnzard-ai-video-editor/actions)で `feature/mobile-batch-generation` を選び、対象SHAとLinux/macOS × Python 3.11/3.12の4件を確認してください。ワークフローにはPlaywrightとChromiumの導入が既にあり、未確認の失敗を推測して変更していません。

## 1. 元の作業ツリーを触らず、別フォルダで準備

**帰宅後のMacで実行する手順です。会社PCでは実行しません。** Macの元リポジトリでbashを開きます。未コミットの変更やマージ途中の状態はそのまま保持します。下の新規フォルダが既にあれば別名を使ってください。reset・merge・既存設定のコピー上書きは不要です。

```bash
bash
git status
LNZARD_V1_ORIGINAL="$PWD"
git fetch origin refs/heads/feature/mobile-batch-generation
git worktree add --detach ../lnzard-studio-v1-check FETCH_HEAD
cd ../lnzard-studio-v1-check
LNZARD_V1_CHECKOUT="$PWD"
python3 -c 'import sys; assert sys.version_info >= (3,11), "Python 3.11以上が必要です"'
command -v ffmpeg
command -v ffprobe
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
```

確認済みのPythonは3.11／3.12です。python3が別バージョンなら、この手順のpython3をインストール済みのpython3.11またはpython3.12へ置き換えてください。PythonやFFmpegが見つからなければ、既存の対応環境を用意してから続行します。ここでは元の仮想環境やFFmpegを更新しません。以降も同じbashセッションで実行してください。

## 2. 設定を読み込まない最小の自動テスト

合成動画と一時DBのみを使い、元の `pipeline.yaml`、保存素材、履歴をロードしません。既存サーバーへの接続も行いません。環境変数の解除はテスト子プロセス内だけです。

```bash
LNZARD_V1_TEST_ROOT=$(mktemp -d /tmp/lnzard-v1-smoke.XXXXXX)
env -u PYTHONPATH -u LNZARD_MOBILE_ORIGIN -u LNZARD_MOBILE_TOKEN \
  .venv/bin/python -m pytest -q \
  tests/test_multicam.py::test_real_multicam_mp4_xml_audio_and_vfr \
  tests/test_mobile.py::test_upload_register_duplicate_and_existing_worker_end_to_end \
  tests/test_mobile_multicam.py::test_three_upload_sync_auto_render_mp4_xml_and_audio \
  --basetemp "$LNZARD_V1_TEST_ROOT/pytest" \
  --junitxml "$LNZARD_V1_TEST_ROOT/results.xml"
```

**未解決のMac音声問題：以前の相関0.0032767（期待値 >0.9）はクラウドでは再現せず、原因未確定です。** #12は参照音声の検証・診断を整えたもので、Mac固有の修正完了ではありません。閾値を下げたり、出力をずらして合格扱いにしたりしません。

失敗したら実素材の編集開始へ進まず、テスト生成物を保持してください。`ffmpeg -version` の先頭行、失敗内容、[既存音声診断](multicam-audio-investigation.md)を確認します。最初のテストの `final.mp4` が生成されている場合の診断例です。実際のpytest出力先が違う場合はそのパスに合わせます。

```bash
.venv/bin/python scripts/diagnose_multicam_audio.py \
  --source "$LNZARD_V1_TEST_ROOT/pytest/multicam0/camera0.mp4" \
  --output "$LNZARD_V1_TEST_ROOT/pytest/test_real_multicam_mp4_xml_aud0/final.mp4" \
  --start-frame 120 --duration-frames 450
```

診断は設定やトークンを読みません。`passed_without_alignment=false` は不合格のままです。MP4自体が未生成なら、その前段のFFmpegエラーを先に確認します。

## 3. バックアップ後に既存設定で起動

ここから実素材・ジョブDBを使用します。先に既存アプリを通常の方法で停止し、Finder等で **pipeline.yaml、local_root全体、必要なOUTPUT** をバックアップしてください。local_rootにはoriginals、state（jobs／SMART REUSE／テンプレートDB）、jobs、mobile-uploads、viralを含めます。稼働中のSQLiteファイルだけをコピーしません。

INBOXの未処理素材、既存の待機ジョブ・未完了バッチは起動時に処理され得ます。意図しない仕事がないことを確認します。元動画やジョブを勝手に削除して空にはしません。`--check`もフォルダ・DBの初期確認を行うため、バックアップ後に実行します。

元のディレクトリへ戻すことで、YAML内の相対パスの基点を従来どおりに保ちます。新しいコード・仮想環境だけを別チェックアウトから使います。

```bash
cd "$LNZARD_V1_ORIGINAL"
env -u PYTHONPATH "$LNZARD_V1_CHECKOUT/.venv/bin/python" \
  -m lnzard.pipeline_cli --config "$PWD/pipeline.yaml" --check
# 既存のOrigin・Tokenを、安全な従来の方法で注入したシェルで実行
env -u PYTHONPATH "$LNZARD_V1_CHECKOUT/.venv/bin/python" \
  -m lnzard.pipeline_cli --config "$PWD/pipeline.yaml"
```

Origin／Tokenを表示・生成し直す必要はありません。起動は従来どおりlocalhost・単一ワーカーです。既存のTailscale Serveをそのまま使い、Serve再設定や外部公開を行いません。同じ保存先を扱う旧アプリを同時起動しません。

## 4. GalaxyとPremiereでの最小チェック

1. 既存Tailscaleを有効にしたGalaxyで、従来のHTTPS URLの `/mobile/` にログイン。以前の完成動画・保存素材・履歴・テンプレートが残っていることを確認します。
2. **1本**：テスト用素材で15秒生成。縦9:16 MP4の再生・保存と、OUTPUT内のXML読み込みを確認します。1本編集の音声は従来どおり音源の先頭から使い、映像との口元一致は保証しません。
3. **3本**：同時撮影・共通音声・手拍子等がある3本で15秒生成。冒頭／中間／末尾で映像と音が一致し、カットで音声が途切れないことを確認。MP4とXMLを保存し、Premiereでカット・音声・素材リンクを確認します。素材の再リンクが必要な場合があります。
4. **分析・テンプレート・再利用**：Macの既存references内の動画を `/mobile/viral` から分析。完成動画の固定テンプレートを保存し、保存素材から再適用して、使用済み区間を避けることを確認します。自動学習や未対応演出を確認済み扱いにしません。
5. **一括**：まず2本×15秒で進捗・MP4/XML・重複回避を確認。成功後、十分な未使用尺の素材で10本へ進めます。不足時は日本語の理由と停止数を確認し、成功物が残ることを確認します。
6. Ctrl+Cで正常停止→同じ起動コマンドで再起動→再ログイン。完成物・履歴・テンプレート・バッチ進捗が残ること、ログアウト後は動画・XML・履歴APIが認証なしで取得できないことを確認します。

通常の編集テストでは新しいジョブと使用履歴が追記されます。既存データを消さず、未完了バッチはこの機能を含む同じコードで再開します。Mac M1の性能・メモリ、実Galaxy、Tailscale、Premiere、実素材の同期精度は、この手順を実施するまで未検証です。3カメラの同期推定は既存仕様どおり先頭600秒の解析に基づきます。
