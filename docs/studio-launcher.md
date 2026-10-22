# L-Nzard Studio 統合PWAランチャー

`integration/pr9-pr10-mobile`（`2f514782`）を基準に、既存機能の入口を `/mobile/` へ統合しました。黒背景とライムグリーンの配色を維持し、狭いスマホでは1列、700px以上では2列でツールを表示します。動画編集処理・保存先・設定・トークンは変更しません。

## 画面と操作

| メニュー | 遷移先 | 利用できる内容・条件 |
| --- | --- | --- |
| AI VIDEO EDITOR | `/mobile/#editor` | 既存の素材送信、明示的な編集登録。登録後はMY PROJECTSへ移動 |
| AI VIRAL ANALYZER | `/mobile/viral` | 既存の参考動画解析、レポート、比較、editing_style.json保存。Macのreferencesフォルダへの配置が必要 |
| AI MULTICAM | `/mobile/multicam#multicam-panel` | 既存のPC/レスポンシブ編集画面。取り込み済み3〜16素材を選び、同期を確認して開始。BETA・実機未検証 |
| MY PROJECTS | `/mobile/#projects` | 既存ジョブと処理状態・エラー・完成動画・MP4ダウンロード。同期確認待ちは既存Multicam画面へ移動 |

ホーム・編集・プロジェクトは同じDOM内で切り替えるため、移動やFold相当の幅変更でファイル選択を作り直しません。Viral/Multicamに移動すると別ページになるので、送信途中の移動は避けてください。各画面に統合ホームへ戻るリンクがあります。

Viralの正規ルート `/viral`、PC編集画面 `/` も維持します。追加した2つのHTMLルートは同じ既存ファイルを返し、API・解析・マルチカメラ処理を複製していません。PWAの既存scope `/mobile/` 内に収め、アプリ内の通常リンクで移動します。Viralの詳細JSONは折りたたんで表示でき、狭い画面ではフォームと結果が縦に並びます。

## 認証・Tailscale・保存データ

既存の[モバイル設定手順](mobile-pwa.md)をそのまま使用します。Tailscale ServeのHTTPS URLで `/mobile/` を開き、既存の接続トークンでログインしてください。新しいトークン、環境変数、Serve設定は不要です。

遠隔モードでは同じセッションCookieとCSRFトークンを使用し、Viral・Multicamを含む既存 `/api/*` の未認証拒否、Origin/Host検証を維持します。期限切れのViral画面には統合ホームでの再ログインを案内します。localhost専用モードの従来PC API動作も変更しません。

動画アップロードは既存の上限・ストリーミング保存・検証をそのまま使用します。service workerは変更せず、動画・API・認証情報をキャッシュしません。パイプラインのbind先、CORS、Cookie、ネットワーク公開範囲も変更していません。

## 状態・未対応事項

- **参考動画のスマホアップロードは未対応**。Mac側の `<local_root>/viral/references` に正当に利用できる素材を配置してください。URLからの動画取得・自動OCRは既存機能でも未実装です。
- Viralのスタイル保存は既存のJSON保存。自動編集への適用には既存CLIでの明示指定が必要です。
- Multicamは既存画面への導線です。モバイル専用の同期レビュー画面や、実機音声同期不具合の修正はこの変更に含みません。実素材の開始位置・音声を事前確認してください。
- Macエンジンの稼働表示は既存worker状態です。Viralは独立した解析処理で、worker停止表示だけでViralが利用不能とは判断しません。
- Galaxy Z Fold7実機、Mac M1実機、実Tailscale接続、実端末でのPWAインストールは未検証です。画面幅のエミュレーションを実機検証として扱いません。hinge固有APIや画面分割位置の制御は追加していません。

## テストとスクリーンショット

通常の回帰テストは一時素材・DBで実行します。既存localhost APIのテストには遠隔設定を引き継がず、モバイル認証テストは明示的に遠隔モードを検証します。以下の解除はテスト子プロセスだけに作用します。

```bash
env -u LNZARD_MOBILE_ORIGIN -u LNZARD_MOBILE_TOKEN python -m pytest -q --junitxml=/tmp/studio-launcher-results.xml
```

任意のブラウザテスト:

```bash
python -m pip install -e '.[test,browser-test]'
python -m playwright install chromium
LNZARD_LAUNCHER_SHOTS=/tmp/studio-launcher-shots python scripts/mobile_browser_smoke.py
# 既存のChromiumを使う場合:
LNZARD_TEST_CHROMIUM=/usr/bin/chromium LNZARD_LAUNCHER_SHOTS=/tmp/studio-launcher-shots python scripts/mobile_browser_smoke.py
```

360×800（通常スマホ）、412×915（Foldカバー相当）、768×960（Fold展開相当）、1440×1000（PC幅）でランチャーと既存ツールへの移動を検証します。Viralの実解析→比較→スタイルダウンロード、詳細JSONの開閉、動画送信→編集登録→実MP4/XML生成→再生・ダウンロード、ログアウト、service workerのキャッシュ未作成も確認します。幅変更後のファイル選択維持も検証します。

画像はすべてクラウドの疑似Drive・合成素材で作成しました。所有者の動画・接続トークン・Mac実機画面ではありません。

- [通常スマホ 360px](images/studio-launcher/phone.png)
- [Foldカバー相当 412px](images/studio-launcher/fold-cover.png)
- [Fold展開相当 768px](images/studio-launcher/fold-open.png)
- [PC幅 1440px](images/studio-launcher/desktop.png)
- [参考動画解析](images/studio-launcher/viral-cover.png)
- [既存Multicamへの導線](images/studio-launcher/multicam-cover.png)

### クラウド実行結果（2026-10-22）

Linux / Python 3.12 / FFmpeg 7.1.5で **165 passed、失敗・エラー・スキップなし**（301.30秒）。既存のモバイル・API・認証・CSRF・Multicam・Viral・動画編集の回帰を含みます。Starlette/AnyIOの非推奨警告が1件あります。追加したランチャー・遠隔API認証／CSRF・実Viral解析／比較／スタイルのテスト2件も成功しました。

Chromiumでは上記4幅すべてで横はみ出しなし。ランチャー全導線、Viralの実解析・比較・JSON保存／詳細開閉、既存Multicam画面、動画アップロード・実レンダリング・再生・MP4ダウンロード・ログアウトを確認し、JavaScriptエラーはありませんでした。`pip check`、JavaScript構文チェック、差分チェックも成功しました。実機検証や実Tailscale接続の成功を主張するものではありません。
