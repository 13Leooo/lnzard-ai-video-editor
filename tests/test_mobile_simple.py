"""In-process API checks only. No listening server or remote connection."""
from fastapi.testclient import TestClient
from lnzard.dashboard import create_app
from lnzard.mobile import MobileOptions
from lnzard.pipeline_config import PipelineConfig

ORIGIN = 'https://studio.example.ts.net'
TOKEN = 'test-only-' + 'a' * 48


def test_simple_page_existing_api_and_reedit_security(tmp_path):
    drive = tmp_path / 'drive'
    for name in ('INBOX', 'MUSIC', 'OUTPUT', 'FAILED'):
        (drive / name).mkdir(parents=True)
    config = PipelineConfig(drive, tmp_path / 'local', min_free_gb=0)
    app = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN, ORIGIN))
    source = tmp_path / 'original.mp4'
    source.write_bytes(b'untouched source fixture')
    original = app.state.pipeline.store.enqueue('a' * 64, source, local=source)
    app.state.pipeline.store.change(original['id'], status='completed')
    before = app.state.pipeline.store.settings()
    with TestClient(app, base_url=ORIGIN) as client:
        page = client.get('/mobile/'); assert page.status_code == 200
        for label in ('編集する', 'TikTok動画を分析する', '作った動画を見る',
                      '1本で作る', '3本で作る', '前に送った動画を使う', 'いつもの編集で作る'):
            assert label in page.text
        assert '準備中' in page.text and 'type="module"' in page.text
        assert '/mobile/viral' not in page.text and '/mobile/multicam' not in page.text
        assert client.get('/mobile/client.js').status_code == 200
        assert client.get('/mobile/client.js').headers['cache-control'] == 'no-store'
        path = f"/api/jobs/{original['id']}/reedit"
        assert client.post(path).status_code == 401
        response = client.post('/mobile/api/login', json={'token': TOKEN}, headers={'Origin': ORIGIN, 'X-LNzard-Login': '1'})
        headers = {'Origin': ORIGIN, 'X-LNzard-Token': response.json()['csrf_token']}
        assert client.post(path).status_code == 403
        assert client.post(path, headers={**headers, 'Origin': 'https://evil.example'}).status_code == 403
        assert client.get('/api/session').json()['csrf_token'] == headers['X-LNzard-Token']
        result = client.post(path, headers=headers)
        assert result.status_code == 200
        child = result.json()
        assert child['parent_id'] == original['id'] and child['settings'] == before
        assert source.read_bytes() == b'untouched source fixture'
        assert app.state.pipeline.store.get(original['id'])['status'] == 'completed'
        assert app.state.pipeline.store.settings() == before
        assert client.post('/api/jobs/multicam', headers=headers, json={}).status_code == 405
        assert client.get('/viral').status_code == 404
        assert client.get('/').status_code == 200  # Existing PC UI is still served.
        assert client.get('/mobile/manifest.webmanifest').json()['scope'] == '/mobile/'
