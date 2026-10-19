# Mac M1：FCP7 XML読み戻しテストの依存関係修正

## 原因と対応

OpenTimelineIO（OTIO）0.18.1単体ではFCP7 XMLの `fcp_xml` アダプターは入りません。`opentimelineio[adapters]` というextraも0.18.1には定義されていません。OTIOのインストール成功と、FCP7プラグインの導入成功は別です。

公式OpenTimelineIO組織の別パッケージ **otio-fcp-adapter 1.0.0** が必要です。同バージョンの公開メタデータは `opentimelineio>=0.15.0` を要求しており、本プロジェクトでは **OTIO 0.18.1 + otio-fcp-adapter 1.0.0** をテスト用依存として固定します。OTIOのダウングレードは不要です。

アダプターの `opentimelineio.plugins` エントリーポイント（`otio_fcp_adapter`）をOTIOが自動検出し、パッケージ内の `plugin_manifest.json` が `fcp_xml` を登録します。通常は手動登録や `OTIO_PLUGIN_MANIFEST_PATH` の追加は必要ありません。

以前の構成ではOTIOとアダプターは `requirements-test.txt` にしかなく、`requirements.txt` とプロジェクト本体だけのインストールでは入りませんでした。今回、pytest・httpx・OTIO・FCP7アダプターを `pyproject.toml` の `test` extraに集約し、`requirements-test.txt` もそれを参照します。CIも `.[test]` のインストールのみで動作することを確認します。

XML出力本体は引き続きPython標準ライブラリで生成します。OTIOは生成XMLを別の実装で読み戻し、フレーム位置・素材IN/OUT・音声トラックを検証するためのテスト依存です。欠けたテストをスキップしたり、XML生成方式を変更したりはしていません。

公式参照：

- [OTIO 0.18.1（PyPI）](https://pypi.org/project/opentimelineio/0.18.1/)
- [FCP7アダプター 1.0.0（PyPI）](https://pypi.org/project/otio-fcp-adapter/1.0.0/)
- [公式アダプターのソース](https://github.com/OpenTimelineIO/otio-fcp-adapter)（mainと公開済み1.0.0のバージョンを混同しないでください）

## Macで修正ブランチを取り込んで再テスト

リポジトリのフォルダで実行します。ローカルで変更しているファイルがある場合は先に保存してください。PR未マージでも次のブランチを試せます。

```bash
git fetch origin
git switch fix/otio-fcp-xml-test-dependencies
git pull --ff-only origin fix/otio-fcp-xml-test-dependencies

# 既存のPython 3.11仮想環境を使います。未作成の場合だけ作成します。
# python3.11 -m venv .venv
source .venv/bin/activate
python --version
python -m pip install -e ".[test]"
python -m pip check

# 新しいPythonプロセスでアダプターの自動登録を確認します。
python -c "import opentimelineio as o; print(o.__version__); print(o.adapters.available_adapter_names()); assert o.adapters.from_name('fcp_xml').has_feature('read_from_string')"

# 先に失敗していたXMLテスト、その後に全Phaseを確認します。
python -m pytest tests/test_premiere_xml.py -v --junitxml=test-results-premiere.xml
python -m pytest -v --junitxml=test-results.xml
```

`requirements-test.txt` を使う場合も、リポジトリ直下で `python -m pip install -r requirements-test.txt` とすれば同じテスト依存が入ります。通常運用だけなら `python -m pip install -e .` でよく、OTIOやhttpxは必須にしていません。

まだ `fcp_xml` が見つからない場合は、`python -m pip show opentimelineio otio-fcp-adapter` で同じ仮想環境に入っていることを確認してください。インストール前から開いていたPython・Notebook等は再起動します。`OTIO_DISABLE_ENTRYPOINTS_PLUGINS` が設定されていると自動検出が無効になるため、独自のOTIO設定も確認してください。手動でパッケージのファイルをコピーしたり、テストをスキップしたりする必要はありません。

## 検証範囲

クリーンなLinux仮想環境で、OTIO 0.18.1単体では `fcp_xml` がなく、otio-fcp-adapter 1.0.0追加後に自動検出・読み取り機能が利用可能になることを再現しました。全体テストとLinux/macOS・Python 3.11/3.12のCI結果はPRのChecksおよび完了報告に記載します。

テストは一時ディレクトリの人工音・生成映像を使い、SMART REUSEのDBもテスト専用に隔離します。素材・出力・既存履歴の削除やDB移行はありません。

MacBook Pro M1・8GB・Sonoma 14.2.1・Python 3.11.17・FFmpeg 9.0.2という実機の組み合わせはクラウドで再現していません。GitHubのmacOSランナーの成功を、その実機での成功とは扱いません。Premiere Proの実インポート互換性・見た目・音声同期も引き続き実機確認が必要です。
