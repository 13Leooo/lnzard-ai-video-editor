# AI MULTICAM EDITOR 検証記録

2026年10月20日。Cloud Linux / Python 3.12.14 / FFmpeg 7.1.5。

```text
python -m pytest -v --junitxml=/tmp/lnzard-multicam-release.xml
132 passed, 1 warning in 322.79s (0:05:22)
```

JUnitで132件・失敗0・エラー0・スキップ0も確認しました。最新mainの既存120件（Phase 1〜6とVFR修正）と、新規12件です。警告1件はStarlette/AnyIO間の非推奨API利用で、警告の無視やテストのスキップは追加していません。

## 合成素材と検証内容

音声はコードで生成した非周期ノイズとパルスで、外部の著作物は使っていません。3本の録画開始は0/2/4秒、長さは28/25/9秒です。

- FFTで開始差0/60/120フレームと共通区間を推定。基準の順を入れ替えた負の開始差と、基準以外のマスターも確認
- 無音カメラの検出と手動指定、不一致音声、周期的で曖昧な音声、時計ずれ、中央だけ一致する別録音の安全な拒否
- ビートに沿うカット、全アングルの使用偏り抑制、暗いカメラの回避、終了したカメラを後のカットに使わないこと
- 外部マスターの明示開始秒と、マスター音声が足りない場合の拒否
- 実VFR素材を既存互換処理で準備し、1080×1920・30fps・450フレームの実MP4、同一プランのXML、OTIOの独立読み戻し
- カメラ切り替えの前後を含む複数区間で、MP4音声とマスターの4〜19秒の相関が0.9超であること
- 同じ演奏時刻12秒の白フラッシュと音声パルスが、編集後の8秒地点に現れること。プランの数値だけでなく実映像・音声も確認
- APIの素材一覧/グループ作成/トークン/同期確認/編集開始/プレビュー、ジョブ原子的登録、無効な手動値の拒否
- 確認待ちの復旧、原本ハッシュ維持、同期失敗時のFAILED情報と履歴未確定、完了後の使用履歴
- 既存単一動画・INBOX・XML・VFR・SMART REUSE・launchdの全テスト

同期スクラッチの保存先をジョブ専用ディレクトリへ揃えた後、マルチカメラ関連12件を再実行し、12 passed（40.16秒）を確認しました。最終結果はPRにも記載します。

## 実ブラウザ

Uvicorn/FastAPIをループバックで起動し、Chromiumから実JS/APIを使用しました。3素材選択、基準/マスター選択、手動オフセット、グループ登録（ジョブ4→5）、確認後の開始ボタンを確認。1440pxと390pxで横はみ出しなし、JS例外なしです。外部マスターが一覧から消えても「未検出」の選択を保持することも再確認しました。

[画像とMacの3動画確認手順](ai-multicam-editor.md)を参照してください。画像は疑似Drive・合成素材で、Mac実機画面ではありません。テスト用サーバー/ブラウザは停止済みです。

## GitHub Actions：未実行

Linux/macOS × Python 3.11/3.12の全4ジョブを起動しましたが、アカウント側の支払い/利用上限で、ランナーステップ開始前に停止しました。

```text
The job was not started because recent account payments have failed or your spending limit needs to be increased.
Please check the 'Billing & plans' section in your settings
```

[確認した実行](https://github.com/13Leooo/lnzard-ai-video-editor/actions/runs/39382159074)のジョブAPIで`steps: []`を確認しました。CIの赤い結果をコードのテスト失敗と混同せず、CIで成功したとも報告しません。Billing & plansの問題解消後、PRのActionsを全構成で再実行する必要があります。

## 未検証

このクラウドで実行したPythonは3.12です。今回の機能はmacOS/Python 3.11/3.12のCIで未実行で、MacBook M1/8GB、実スマホ3台の録音、実Google Drive同期、Premiere Proインポート・表示・音声同期は未検証です。音響差、時計ずれ、30fps丸めの限界は[仕様書](ai-multicam-editor.md)を参照してください。
