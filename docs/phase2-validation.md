# Phase 2 検証記録

## 実行環境と結果

Codex Cloud / Linux / Python 3.12.14 / librosa 0.11.0。

```text
python -m pytest -v --junitxml=/tmp/lnzard-phase2-results.xml
34 passed in 12.17s
```

Phase 1の既存18件を含めて成功しました。Phase 1のPythonコードは変更していません。`pip check`も依存関係の不整合なしです。

## Phase 2のテスト対象

- コードで生成した120 BPMのクリック音に対するBPM（許容誤差4 BPM）、ビート数と拍位置の一致率、Onset、RMS、スコア範囲
- WAV、MP3、MP4、MOV入力と実際のFFmpeg抽出
- 映像＋音声を持つMP4、音声開始オフセット補正、原本のハッシュ維持
- 無音、音声のない動画、破損・存在しない入力
- 人工的な音量上昇と急増に対するビルドアップ・ドロップ・盛り上がり候補
- 区間解析時の読み込みサイズ上限、時刻順序、JSON保存と上書き防止
- CLI終了コード、抽出タイムアウト、一時ファイル削除、設定値検査

テストの音声はNumPyで生成し、著作権のある楽曲は取得していません。メディア間の変換にはFFmpegを使用しています。

## 追加のCLI実行確認

125秒の生成クリック音（120 BPM）を既定30秒区間で解析しました。

```text
status: ok
bpm: 117.454
beats: 251
energy bins: 125
duration_seconds: 125.0
```

子プロセスの最大RSS測定値は313,212 KiB（約306 MiB）。これは当該Linux環境の測定例で、Macや任意の長さ・内容に対する上限保証ではありません。波形の読み込みは区間単位ですが、特徴配列・JSONのサイズは長さに比例します。数時間の素材の負荷測定は未実施です。

## 未検証

MacBook M1実機のインストール・処理速度・長時間運転、実DJ素材に対する推定精度、複雑なタイムスタンプを持つ全種類の動画、GitHub Actionsでの実行完了はこのCloud検証とは別です。BPMの倍/半分やビート境界のずれ、RMSによる候補検出の誤検出・見逃しがあり得ます。

Phase 2ではGoogle Drive監視から音楽解析の自動起動や`edit_plan.json`生成は行いません。Phase 3には進んでいません。
