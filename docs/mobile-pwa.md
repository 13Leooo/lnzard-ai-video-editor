# L-Nzard Studio Mobile — Phase 1

GalaxyのChromeから素材送信・AI編集登録・進捗確認・完成MP4の再生／ダウンロードを行うPWAです。Macが解析・編集・書き出しを担当します。ネイティブAndroidアプリ、クラウド処理、インターネットへの公開は行いません。

## アーキテクチャと互換性

- 既存FastAPIに `/mobile`（`/mobile/`へリダイレクト）と `/mobile/api/*` を追加。既存PC画面・API・CLIの既定localhost動作は維持します。
- `LNZARD_MOBILE_ORIGIN` 未設定ではlocalhost利用専用。モバイルAPIはこの場合も明示的なトークン認証が必要です。従来の `/api/*` はローカル専用の従来動作です。遠隔アクセス用としてこの状態を転送しないでください。
- 遠隔モードはHTTPSの `https://<Mac名>.<tailnet>.ts.net` と32〜512文字のトークンを両方設定した場合だけ有効になります。設定不備では起動しません。バインド先は常に `127.0.0.1`、転送ヘッダーの信頼は無効、CORS全許可はありません。
- 遠隔モードでは既存 `/api/*` も含め、ジョブ・設定・動画へのアクセスは認証必須。PC画面を使う場合も、同じHTTPSホストの `/mobile/` で先にログインしてください。既存PC画面への機能追加はありません。
- 認証は共有トークンによるログイン→ランダムなサーバー側セッション（8時間、最大32件）。トークンはURL・ログ・永続Cookie・ブラウザストレージに保存しません。セッションCookieはHttpOnly、SameSite=Strict、遠隔モードはSecure、有効範囲 `/`、Domain指定なしです。セッションIDはサーバーではハッシュで保持します。
- ログインにカスタムヘッダーと一致するOriginが必要です。他の変更APIにはさらにセッション固有のCSRFヘッダーが必要です。ログイン試行は全体で10回/分に制限。HTTPS終端はTailscale Serveが担当します。
- 各認証済み利用者は同一スタジオの全ジョブを扱います。ユーザー別の権限分離はPhase 1にありません。信頼できる所有者の端末だけにアクセスを限定してください。

### アップロードと編集

ブラウザはファイル本体をストリーミング送信します（multipartではありません）。APIはMP4/MOV拡張子、動画用Content-Type、実際のMOV/MP4コンテナ・映像ストリーム・再生時間を確認します。標準上限は1 GiB、同時送信は2件。宣言サイズだけでなく受信中のバイト数も制限します。受信中と登録前に既存の空き容量予約を確認します。

ファイル名はパス要素・制御文字を拒否し、保存名にはユーザー入力を使わずUUIDを使用。既存ファイルを上書きしません。途中ファイルは成功・失敗・切断時に片付けます。成功した素材は `<local_root>/mobile-uploads/` に保持し、アップロードだけでは編集を開始しません。

「AI編集を開始」でSHA-256を再確認し、既存の検証付きコピーで `originals/` に保存して `JobStore.enqueue` へ渡します。PCで設定済みの編集尺・BGM・SMART REUSE設定を登録時に保存します。既存の単一ワーカー・プロセスロック・SQLite claimを再利用します。同じアップロードIDの再登録や同じ内容の別名アップロードは同じ自動ジョブを返します。SQLiteの重複確認と登録もトランザクションで直列化します。

入力のINBOX、既存素材、既存設定、履歴を移動・削除しません。成功済み素材や未登録アップロードは自動削除しないので容量の管理が必要です。部分失敗後の再登録でも既存のコピー・自動ジョブを照合して再利用します。完成後の既存履歴更新・OUTPUT転送は通常のパイプラインどおりです。

追加API:

| API | 用途 |
| --- | --- |
| POST `/mobile/api/login` | トークン認証、セッションCookie発行 |
| GET `/mobile/api/session` | 認証状態・CSRFトークン・サイズ上限 |
| POST `/mobile/api/logout` | セッション失効 |
| GET `/mobile/api/status` | ワーカー稼働と最終エラー |
| GET `/mobile/api/jobs` | パス等を省いたジョブ一覧 |
| POST `/mobile/api/uploads` | 動画本体、`X-Upload-Name` にURLエンコードした元名 |
| POST `/mobile/api/uploads/{id}/jobs` | 冪等なジョブ登録 |
| GET `/mobile/api/jobs/{id}/preview` | 完成動画の認証付きRange再生 |
| GET `/mobile/api/jobs/{id}/download` | 完成MP4の認証付きダウンロード |

## Mac側の起動

Python 3.11以上とFFmpegを用意し、既存の `pipeline.yaml` でDriveのINBOX/MUSIC/OUTPUT/FAILED、同期対象外のlocal_rootを設定します。既存ファイルを例から上書きしないでください。起動中の同じパイプラインを先に正常停止します。別ワーカーの追加起動は不要です。

```bash
cd /path/to/lnzard-ai-video-editor
source .venv/bin/activate
python -m pip install -e '.[test]'
lnzard-pipeline --config "$PWD/pipeline.yaml" --check
```

localhostでの開発確認は、下の起動手順で `LNZARD_MOBILE_ORIGIN` を未設定にします。遠隔利用は次のTailscale設定も必要です。

### Tailscaleを使ったプライベートHTTPS接続

1. MacとGalaxyに公式Tailscaleクライアントを入れ、同じtailnetへログインします。tailnetのアクセス制御で所有者のGalaxyからMacのHTTPSだけを許可してください。
2. TailscaleでMagicDNSとHTTPS証明書を有効にし、Macの完全な `.ts.net` ホスト名を確認します。Tailscaleのプラン・組織ポリシーに従ってください。この実装は外部サービスの契約を追加しません。
3. Macの**bash**で次を実行します。トークンはパスワード管理ソフト等で生成した十分長いランダム文字列を使い、非表示入力します。シェルのトレース（`set -x`）を無効にし、コマンド引数・URL・YAML・`.env`・Gitに書かないでください。このアプリは `.env` を自動読込しません。

```bash
export LNZARD_MOBILE_ORIGIN='https://your-mac.your-tailnet.ts.net'
read -r -s -p 'Mobile connection token: ' LNZARD_MOBILE_TOKEN
export LNZARD_MOBILE_TOKEN
# 任意。標準は1073741824バイト。許容範囲1バイト〜20 GiB。
export LNZARD_MOBILE_MAX_UPLOAD_BYTES=1073741824
lnzard-pipeline --config "$PWD/pipeline.yaml"
```

4. 別ターミナルでTailscale Serveを設定します（Tailscaleの現行CLIを使用）。

```bash
tailscale serve --bg http://127.0.0.1:8765
tailscale serve status
```

ポートは `pipeline.yaml` と合わせます。Serveの表示が意図したtailnet内HTTPSであることを確認してください。**Funnel・ルーターのポート開放・`0.0.0.0`バインド・公開トンネルは使用しません。** 信頼できない別のプロキシを重ねないでください。ホスト名の設定不一致やHTTPのままでは認証・Cookieが機能しません。

停止はパイプラインをCtrl+C、Serveは `tailscale serve reset`。このコマンドはMacの他のServe設定も消すため、他のServe用途がある場合は公式手順に従って今回のマッピングだけを解除してください。Mac起動時の秘密情報注入（Keychain等）やlaunchdの自動設定は今回追加していません。

## Galaxy側の接続とPWAインストール

1. GalaxyでTailscaleを有効にします。
2. Chromeで `https://your-mac.your-tailnet.ts.net/mobile/` を開きます。証明書エラーを無視しないでください。
3. Macで設定した接続トークンを入力し「接続する」。Macの接続状態と編集エンジンの稼働状態を別々に確認できます。
4. Chromeメニューの「アプリをインストール」または「ホーム画面に追加」を使用します。表示や名称はChromeのバージョンで異なります。manifest・192/512pxアイコン・最小service workerを提供します。インストールの促しが出ない場合でもブラウザから利用できます。
5. 「MP4 / MOV を選択」→「素材をアップロード」→送信完了後に「この素材でAI編集を開始」。ジョブは5秒間隔で更新します。完成ジョブで縦型プレビュー・MP4ダウンロードを使用します。

Macを起動・接続したままにしてください。スマホの画面を閉じても登録済みジョブはMacで継続します。送信中に画面を閉じると転送が中断する場合があります。ジョブの「完成」はOUTPUTへのローカルコピー検証までで、Driveクラウド同期の完了保証ではありません。

service workerにはfetchハンドラーを登録せず、CacheStorage/IndexedDBを使いません。動画・API・認証情報をオフライン保存せず、レスポンスは `Cache-Control: no-store`。ログアウト後は動画も取得できません。端末へ明示ダウンロードした動画は端末に残ります。オフライン編集や背景アップロードはありません。

## トラブルシューティング

- 接続不可：Macの起動、Tailscale接続・アクセスルール、Serve状態、ポート、設定したOriginと接続先の一致を確認。公開接続への切替で解決しないでください。
- 401：ログインし直します。サーバー再起動・8時間経過・ログアウトでセッションは失効します。トークン変更はMac側で設定後に再起動します。
- 403：同じHTTPSホストでページを開き直します。Origin/CSRFチェックを無効化しないでください。複数タブやサーバー再起動後は再ログインします。
- 429：ログインは1分待つか、送信中の動画が終わるまで待ちます。
- 413/415/422：サイズ上限・MP4/MOV形式・実際の動画内容を確認。拡張子変更だけでは変換できません。対応コンテナでもコーデック等の理由で後続編集が失敗する場合があります。
- 507：Macの空き容量と `min_free_gb` 予約を確認。元動画・履歴・DBを自動削除する機能はありません。失敗後に再送信・再登録できます。
- エンジン停止：同じ保管庫に別プロセスがいないかMacのログを確認します。ロックファイルを削除して多重起動しないでください。
- 編集失敗：短い素材、BGM不足、非対応動画、XML互換性等は既存の制約が適用されます。エラー詳細は一覧／PC画面とMac側ログで確認し、既存PC操作で復旧します。

## テストと制約

```bash
python -m pip check
python -m pytest -q --junitxml=test-results.xml
```

`tests/test_mobile.py` は認証、旧APIの遠隔保護、Cookie/CSRF/Origin/Host、上限、容量不足、ファイル名、安全な後片付け、同名保護、同時重複登録、実動画アップロード→既存ワーカー→MP4/XML/OUTPUT、認証付きプレビュー／ダウンロードを一時ディレクトリで検証します。利用者の本番DB・素材には触れません。

任意のChromiumブラウザテスト（FFmpegも必要）:

```bash
python -m pip install -e '.[test,browser-test]'
python -m playwright install chromium
python scripts/mobile_browser_smoke.py
# システムのChromiumを使う場合は、上のブラウザインストールの代わりに:
LNZARD_TEST_CHROMIUM=/usr/bin/chromium python scripts/mobile_browser_smoke.py
```

このスクリプトも一時保管庫とローカル専用サーバーのみを使います。Android相当の360/412px幅でログイン、素材送信、編集登録、実動画の生成・再生、ダウンロード、service workerの登録とキャッシュ未作成、ログアウト、横はみ出し・JavaScriptエラーの有無を検証します。`LNZARD_TEST_SCREENSHOT` にファイルパスを設定すると疑似素材の画面を保存できます。実Galaxyでの操作や実際のPWAインストール判定の代わりにはなりません。

Phase 1は単一素材・既存設定での編集です。PR #9のマルチカメラ同期、PR #10の参照動画解析には依存しません。再開可能な分割アップロード、途中キャンセルAPI、ユーザー別権限、編集設定のモバイル変更、プッシュ通知、オフライン利用、自動素材整理は未実装です。大きい動画の送信・ハッシュ確認・コピーには時間と一時容量が必要です。

Mac M1実機、実際のGalaxy、実Tailscale接続、PWAの実端末インストール、実Google Drive同期、Premiere実機でのインポートは未検証です。クラウドのブラウザ検証と実機確認を区別してください。

### クラウド検証記録（2026-10-22）

Linux / Python 3.12 / FFmpeg 7.1で、既存120件とモバイル追加14件の **全134件成功、失敗・スキップなし**。Starletteのテストクライアントに由来するAnyIO非推奨警告が1件あります。`pip check` も成功しました。Chromiumによる上記360/412pxの一連の操作・実動画再生は成功し、JavaScriptエラー・横はみ出し・service workerによるキャッシュ作成はありませんでした。wheel内のPWAファイル7点の同梱も確認済みです。
