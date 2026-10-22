# AI VIRAL ANALYZER v1

正当に利用できるローカル参考動画から編集の特徴を抽出します。投稿成績の因果分析や「バズる確率」の予測ではありません。URLは参考情報として保存するだけで、外部通信・ダウンロード・スクレイピング・投稿は実装しません。追加Python依存関係はありません。

## Mac M1での導入と確認

既存の監視サービスを停止し、リポジトリ内で実行してください。既存の設定・素材・ジョブ履歴は削除しません。

```bash
git fetch origin
git switch feature/ai-viral-analyzer
git pull --ff-only origin feature/ai-viral-analyzer
source .venv/bin/activate
python -m pip install -e '.[test]'
python -m pytest -q --junitxml=test-results.xml
lnzard-pipeline --config pipeline.yaml
```

Studioの「参考動画解析」を開き、表示される `<local_root>/viral/references/` に利用可能な参考動画をコピーします。一覧更新→動画選択→任意の投稿情報と文字情報を入力→解析開始。チェックした複数の結果を比較し、`editing_style.json`をダウンロードできます。ブラウザは解析完了まで開いたまま待ってください。解析中も別タブで一覧を確認できます。処理失敗は参考解析一覧に表示され、既存編集ジョブには伝播しません。

初期版はファイルアップロード・自動OCR・URL取得には対応しません。解析は専用ロックにより同時に1本、0.2〜600秒、512MiB以上の空き容量を必要とします。大きなプロキシ動画は生成せず、音声ありの場合のみ最大約26.5MBのモノラルWAVを一時生成し、終了時に削除します。映像解析は既存エンジンと同様に逐次デコードします。解像度・符号化方式によって実行時間とピークメモリは変わります。Mac M1での実測は未実施です。既存レンダリングとの同時実行は避けてください。

## CLI

```bash
lnzard-viral --root "$HOME/LNzardViral" analyze /path/to/reference.mp4 --metadata metadata.json --text text.json
lnzard-viral --root "$HOME/LNzardViral" list
lnzard-viral --root "$HOME/LNzardViral" compare REPORT_ID_1 REPORT_ID_2 --output comparison.json
lnzard-viral --root "$HOME/LNzardViral" style REPORT_ID_1 REPORT_ID_2 --output editing_style.json
```

出力JSONは上書きしません。UIとCLIで同じ結果を扱う場合、`--root`を`pipeline.yaml`の`local_root`配下の`viral`にしてください。既存のジョブ・SMART REUSEとは別DBです。解析結果は`<root>/<REPORT_ID>/viral_analysis.json`と`editing_style.json`に保存されます。同内容の別名動画もSHA-256と解析バージョンで特徴を再利用します。投稿情報・文字情報は登録ごとに別の記録となり、元のレポートは変更しません。失敗後は同じ動画を再登録できます。中断された解析は次回解析時に失敗として記録されます。旧バージョンの特徴キャッシュは新バージョンでは使用しません。

対応コンテナ：MP4/MOV/MKV/WebM/AVI/M4V/MPEG/MPG/TS/MTS/M2TS/3GP。実際に読み込めるコーデックはインストール済みFFmpeg/OpenCVに依存します。プレイリスト、URL、音声のみ、0.2秒未満、10分を超える参考動画は受け付けません。FFmpegの音声抽出とメタデータ確認ではネットワークプロトコルを許可しません。

`metadata.json`の例（すべて任意、欠測値は省略またはnull）：

```json
{"platform":"TikTok","url":"https://example.invalid/reference","creator":"DJ name","posted_at":"2026-10-20T12:00:00+09:00","views":1000,"likes":100,"comments":5,"shares":3,"followers":200,"genre":"house","region":"JP"}
```

`text.json`の例。位置は画面左上を原点とする0〜1の`[x,y,width,height]`。開始・終了は動画先頭からの秒数、差分が表示時間です。領域の面積はwidth×height。言語・内容は任意です。未指定は「不明」、空配列`[]`は確認済みの「文字なし」です。重なる注釈は別の文字イベントとして数えます。

```json
[{"start_seconds":0,"end_seconds":2,"text":"LIVE DJ SET","language":"en","box":[0.1,0.1,0.8,0.15]}]
```

## 編集エンジンへの適用

```bash
lnzard-edit create /path/to/your-dj.mp4 --style editing_style.json --analysis /path/to/audio-analysis.json --plan edit_plan.json --output final.mp4
```

音声のない素材では既存の`--allow-silent`を明示してください。`--style`を指定した場合だけ、推奨尺と目標カット間隔を適用します（`--seconds`よりスタイルの尺が優先）。推奨尺は既存の15/30/45/60/75/90秒に丸め、間隔は0.5〜4秒に制限します。ビートへの吸着、ビルドアップ、品質評価、SMART REUSE、素材容量による調整は既存のまま残るので、全カットが推奨間隔どおりになる保証はありません。素材が足りない場合は従来どおりエラーです。スタイルは著作権の許諾や高品質の保証ではありません。

`edit_plan.json`に使用したスタイルID・参考識別子・適用値が記録されます。MP4/XMLは同じ編集プランを利用します。VFRのPremiere互換化には従来どおり`lnzard-prepare`またはパイプラインの互換化処理を使ってください。`--style`は自動監視ジョブのグローバル設定には適用しません。UIからの自動編集への直接適用は未実装です。

スタイルの`future_only`は現時点で編集に適用しません。冒頭・ドロップ候補・ビート一致・文字頻度・カメラ切り替えの拡張データを保持し、高度な構成認識・文字生成・マルチカメラ制御は後続開発で接続します。

## 観測と限界

- シーン変化は既存PySceneDetectの閾値検出です。実際の編集カットと一致するとは限りません。最初と最後の区間も平均カット長に含めます。カット密度は内部境界数/秒です。
- 明るさ・動き・急変候補・フラッシュ候補は0.5秒間隔の既存OpenCV特徴です。短い効果は見落とします。VFRでは検出時刻に誤差があり、カットとビートの一致は100ms以内という推定です。ズームはカメラ移動と区別できないため不明です。
- BPM、盛り上がり、ドロップは既存の音楽解析による候補です。無音/音声なしは正常な解析状態として扱い、ビート同期はnullです。将来のMUSIC STRUCTURE AIは`audio`の候補とタイムスタンプを入力として、独立した解析バージョンで追加可能です。
- 冒頭3秒のカット時刻、時系列の動き/明るさ/音量から構成を確認できます。手元・観客・人物などの意味認識はありません。仮説は自動生成せず空配列です。
- 比較では同一SHAの重複を除外します。いいね率はviews>0かつlikes既知のときのみ計算します。投稿日時・フォロワー数・地域・ジャンルを並記しますが、条件調整や統計的有意性の検定はしません。信頼度は保守的にlowです。

## 将来の投稿成績追跡

`lnzard-viral --root /path/to/viral performance performance.json`で独立DBに手動記録できます。必須は`output_id`、`style_id`、`engine_version`、`edit_plan_sha256`です。`cut_count`、`average_cut_seconds`、`opening`、`drop_positions_seconds`、`platform`、`url`、`posted_at`、`metrics`を任意に登録できます。数値指標は非負整数またはnullです。スタイルIDと編集プランのハッシュで、将来のPOST PERFORMANCE TRACKERに結び付けます。外部投稿、成績取得、学習モデル更新は行いません。既存ジョブDBへの外部キーや変更はありません。

公式API等を追加する際は、認可済みの別の取得モジュールからローカル素材と同じメタデータ形式を渡してください。この解析モジュール自体にネットワーク取得は持たせません。

## PR #9との統合

最新mainを基点とし、マルチカメラブランチは含めていません。新規`viral*`モジュールと画面は独立です。共通変更はStudioルーターの登録・ナビリンク、CLI登録、`build_plan`の任意引数のみです。PR #9が同じ箇所を変更する場合は、両方のルーター・CLI登録・引数を残してください。マルチカメラの音声オフセット・共通時間範囲・カメラ選択処理には本スタイルをそのまま適用せず、統合後に明示的な対応と回帰テストが必要です。

Mac M1の速度・8GBメモリでの負荷、実際のDJ映像の検出精度、Premiere読み込みと見た目は未検証です。まず利用可能な参考動画3本で解析・比較・スタイル保存を行い、自分のDJ動画に明示適用し、冒頭・ビート位置・終端・音声同期を確認してください。
