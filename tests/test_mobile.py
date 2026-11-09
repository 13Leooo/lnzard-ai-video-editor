"""Private PWA boundary and real local upload -> existing worker integration."""
from concurrent.futures import ThreadPoolExecutor
import errno
import hashlib
from pathlib import Path
import subprocess
import time
from urllib.parse import quote

from fastapi.testclient import TestClient
import pytest

from lnzard.dashboard import create_app
from lnzard.mobile import COOKIE, MobileOptions
from lnzard.pipeline_config import PipelineConfig
from lnzard.reuse_history import list_usage

TOKEN = 'test-only-' + 'a' * 48
REMOTE = 'https://studio.example-tailnet.ts.net'


@pytest.fixture
def config(tmp_path):
    drive = tmp_path / 'drive'
    for folder in ('INBOX', 'MUSIC', 'OUTPUT', 'FAILED'):
        (drive / folder).mkdir(parents=True)
    return PipelineConfig(drive, tmp_path / 'vault', stable_seconds=.1, scan_interval=.1, seconds=15, min_free_gb=0)


@pytest.fixture(scope='module')
def video(tmp_path_factory):
    p = tmp_path_factory.mktemp('mobile-media') / 'input.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x36:r=30:d=20',
                    '-c:v', 'mpeg4', '-threads', '2', str(p)], check=True)
    return p.read_bytes()


def login(client, origin='http://127.0.0.1', token=TOKEN):
    result = client.post('/mobile/api/login', json={'token': token},
                         headers={'Origin': origin, 'X-LNzard-Login': '1'})
    assert result.status_code == 200, result.text
    return {'Origin': origin, 'X-LNzard-Token': result.json()['csrf_token']}


def upload(client, headers, video, name='Galaxy.mp4'):
    return client.post('/mobile/api/uploads', content=video,
                       headers={**headers, 'X-Upload-Name': quote(name), 'Content-Type': 'video/mp4'})


def test_auth_remote_protects_mobile_and_legacy_routes(config):
    app = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN, REMOTE))
    with TestClient(app, base_url=REMOTE) as c:
        for path in ('/mobile/api/session', '/mobile/api/jobs', '/mobile/api/status', '/api/session',
                     '/api/jobs', '/api/settings', '/api/jobs/anything/preview', '/mobile/api/jobs/anything/preview',
                     '/mobile/api/jobs/anything/download'):
            assert c.get(path).status_code == 401, path
        assert c.post('/mobile/api/uploads').status_code == 401
        assert c.get('/mobile').status_code == 200
        assert c.get('/mobile/manifest.webmanifest').json()['start_url'] == '/mobile/'
        assert c.get('/mobile/icon-192.png').content.startswith(b'\x89PNG')
        assert c.post('/mobile/api/login', json={'token': TOKEN}).status_code == 403
        assert c.post('/mobile/api/login', json={'token': TOKEN}, headers={'Origin': 'https://evil.test', 'X-LNzard-Login':'1'}).status_code == 403
        assert c.post('/mobile/api/login', json={'token':'wrong'}, headers={'Origin':REMOTE,'X-LNzard-Login':'1'}).status_code == 401
        headers = login(c, REMOTE)
        cookie = c.cookies.get(COOKIE)
        assert cookie and TOKEN not in cookie
        assert c.get('/mobile/api/session').json()['csrf_token'] == headers['X-LNzard-Token']
        assert c.get('/api/session').json()['csrf_token'] == headers['X-LNzard-Token']
        assert c.get('/api/jobs').status_code == 200
        assert c.get('/api/jobs').headers['cache-control'] == 'no-store'
        assert 'access-control-allow-origin' not in c.get('/mobile').headers
        assert c.post('/api/rescan', headers=headers).status_code == 200
        assert c.post('/api/rescan').status_code == 403
        assert c.post('/api/rescan', headers={**headers, 'Origin':'https://evil.test'}).status_code == 403
        assert c.get('/api/jobs', headers={'Host':'evil.test'}).status_code == 400
        assert c.post('/mobile/api/logout', headers=headers).status_code == 200
        assert c.get('/api/jobs').status_code == 401
        c.cookies.set(COOKIE, cookie, domain='studio.example-tailnet.ts.net', path='/')
        assert c.get('/api/jobs').status_code == 401


def test_session_cookie_expiry_rate_limit_and_disabled(config):
    app = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN, REMOTE))
    with TestClient(app, base_url=REMOTE) as c:
        r = c.post('/mobile/api/login', json={'token':TOKEN}, headers={'Origin':REMOTE,'X-LNzard-Login':'1'})
        cookie = r.headers['set-cookie'].lower()
        assert 'httponly' in cookie and 'secure' in cookie and 'samesite=strict' in cookie and 'path=/' in cookie
        m = app.state.mobile
        m.sessions = {k:(time.monotonic()-1,v[1]) for k,v in m.sessions.items()}
        assert c.get('/mobile/api/jobs').status_code == 401
        for _ in range(9):
            assert c.post('/mobile/api/login', json={'token':'no'},headers={'Origin':REMOTE,'X-LNzard-Login':'1'}).status_code == 401
        assert c.post('/mobile/api/login', json={'token':TOKEN},headers={'Origin':REMOTE,'X-LNzard-Login':'1'}).status_code == 429
    disabled = create_app(config, start_worker=False, mobile_options=MobileOptions())
    with TestClient(disabled, base_url='http://127.0.0.1') as c:
        assert c.get('/api/jobs').status_code == 200  # Legacy local-only PC behavior.
        assert c.get('/mobile/api/jobs').status_code == 401
        assert c.post('/mobile/api/login', json={'token':TOKEN},headers={'Origin':'http://127.0.0.1','X-LNzard-Login':'1'}).status_code == 503


@pytest.mark.parametrize('origin', ['http://studio.example.ts.net', 'https://public.example.com', 'https://studio.example.ts.net/path',
                                    'https://studio.example.ts.net:444', 'https://user:pass@studio.example.ts.net'])
def test_remote_fails_closed(origin):
    with pytest.raises(ValueError):
        MobileOptions(TOKEN, origin)
    with pytest.raises(ValueError):
        MobileOptions('', REMOTE)


def test_upload_validation_limits_cleanup_and_no_overwrite(config, video, monkeypatch):
    app = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN, max_upload_bytes=len(video)+1))
    m = app.state.mobile
    with TestClient(app, base_url='http://127.0.0.1') as c:
        headers = login(c)
        for name in ('../private.mp4', '..\\private.MOV', '/etc/passwd.mp4', 'bad\n.mp4', 'bad.mkv', 'bad.mp4/secret.mov'):
            assert upload(c, headers, video, name).status_code == 400
        assert upload(c, headers, video, 'test.mp4').status_code == 201
        assert upload(c, headers, video, 'test.mp4').status_code == 201
        assert len(list(m.directory.glob('*.mp4'))) == 2
        assert app.state.pipeline.store.list() == []  # Upload never auto-starts.
        assert list(config.inbox.iterdir()) == []
        assert upload(c, headers, b'broken', 'broken.mp4').status_code == 422
        assert upload(c, headers, b'', 'empty.mp4').status_code == 400
        assert upload(c, headers, video*2).status_code == 413
        assert c.post('/mobile/api/uploads', content=iter([video,video]),headers={**headers,'X-Upload-Name':'large.mp4','Content-Type':'video/mp4','Transfer-Encoding':'chunked'}).status_code == 413
        assert c.post('/mobile/api/uploads', content=video,headers={**headers,'X-Upload-Name':'mime.mp4','Content-Type':'text/html'}).status_code == 415
        def no_space(*args, **kwargs):
            raise OSError(errno.ENOSPC,'full')
        monkeypatch.setattr(app.state.pipeline,'ensure_space',no_space)
        assert upload(c, headers, video).status_code == 507
        assert not list(m.directory.glob('*.part')) and not list(m.directory.glob('.*.part'))
        assert len(list(m.directory.glob('*.mp4'))) == 2


def test_upload_register_duplicate_and_existing_worker_end_to_end(config, video):
    app = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN))
    engine = app.state.pipeline
    with TestClient(app, base_url='http://127.0.0.1') as c:
        headers = login(c)
        item = upload(c, headers, video).json()
        key = item['upload_id']
        assert c.post(f'/mobile/api/uploads/{key}/jobs').status_code == 403
        first = c.post(f'/mobile/api/uploads/{key}/jobs',headers=headers)
        assert first.status_code == 200, first.text
        job = first.json()
        assert job['status'] == 'waiting'
        assert c.post(f'/mobile/api/uploads/{key}/jobs',headers=headers).json()['id'] == job['id']
        other = upload(c, headers, video, 'copy.MOV').json()['upload_id']
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs = list(pool.map(app.state.mobile.register, [key,other,key,other]))
        assert {j['id'] for j in jobs} == {job['id']}
        assert len(engine.store.list()) == 1
        assert c.get(f"/mobile/api/jobs/{job['id']}/preview").status_code == 409
        before = {p:p.read_bytes() for p in app.state.mobile.directory.glob('*.mp4')}
        engine.acquire()
        try:
            engine.tick()  # The existing single-worker path performs the actual render/export.
        finally:
            engine.close()
        done = engine.store.get(job['id'])
        assert done['status'] == 'completed', done['error']
        bundle = Path(done['output_path'])
        assert {p.name for p in bundle.iterdir()} == {'final.mp4','timeline.xml','edit_plan.json','audio-analysis.json','manifest.json'}
        assert all(p.read_bytes() == data for p,data in before.items())
        assert c.get(f"/mobile/api/jobs/{job['id']}/preview",headers={'Range':'bytes=0-127'}).status_code == 206
        download = c.get(f"/mobile/api/jobs/{job['id']}/download")
        assert download.status_code == 200 and 'attachment' in download.headers['content-disposition']
        assert download.headers['cache-control'] == 'no-store'
        assert download.content == (bundle/'final.mp4').read_bytes()
        assert c.get('/mobile/api/jobs').json()[0]['status'] == 'completed'
        assert 'local_path' not in c.get('/mobile/api/jobs').json()[0]
        c.post('/mobile/api/logout',headers=headers)
        for suffix in ('preview','download'):
            assert c.get(f"/mobile/api/jobs/{job['id']}/{suffix}").status_code == 401


    # Reopening must preserve jobs, settings, originals, outputs and reuse history.
    settings = engine.store.settings()
    events = engine.store.events(job['id'])
    history = list_usage(config.history_db)
    assert history
    reopened = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN))
    with TestClient(reopened, base_url='http://127.0.0.1') as c:
        assert c.get('/mobile/api/jobs').status_code == 401
        h = login(c)
        assert c.get('/mobile/api/jobs').json()[0]['id'] == job['id']
        assert c.post(f'/mobile/api/uploads/{key}/jobs', headers=h).json()['id'] == job['id']
        assert c.get(f"/mobile/api/jobs/{job['id']}/xml").content == (bundle/'timeline.xml').read_bytes()
        assert reopened.state.pipeline.store.get(job['id']) == done
        assert reopened.state.pipeline.store.settings() == settings
        assert reopened.state.pipeline.store.events(job['id']) == events
        assert list_usage(config.history_db) == history
        assert all(p.read_bytes() == data for p,data in before.items())


def test_preview_symlink_rejected(config, tmp_path):
    app = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN))
    engine = app.state.pipeline
    job = engine.store.enqueue('b'*64, 'test.mp4')
    engine.store.change(job['id'],status='completed')
    private = tmp_path/'private.mp4'; private.write_bytes(b'private')
    (engine.artifacts(job['id'])/'final.mp4').symlink_to(private)
    with TestClient(app,base_url='http://127.0.0.1') as c:
        login(c)
        assert c.get(f"/mobile/api/jobs/{job['id']}/preview").status_code == 404


def test_service_worker_never_stores_private_data(config):
    with TestClient(create_app(config,start_worker=False,mobile_options=MobileOptions(TOKEN)),base_url='http://127.0.0.1') as c:
        js=c.get('/mobile/sw.js').text
        assert "addEventListener('fetch'" not in js
        assert 'caches.open' not in js and 'indexedDB.open' not in js
        assert 'localStorage' not in c.get('/mobile/app.js').text
        assert c.get('/mobile/manifest.webmanifest').json()['display']=='standalone'


def test_disconnect_and_midstream_disk_failure_clean_only_owned_part(config, video, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from starlette.requests import ClientDisconnect
    app = create_app(config,start_worker=False,mobile_options=MobileOptions(TOKEN))
    m = app.state.mobile
    preserved=m.directory/'user-note.txt';preserved.write_text('preserve')
    async def interrupted():
        yield video[:100]
        raise ClientDisconnect()
    request=SimpleNamespace(headers={'x-upload-name':'clip.mp4','content-type':'video/mp4'},stream=interrupted)
    with pytest.raises(ClientDisconnect):
        asyncio.run(m.upload(request))
    calls=[]
    def no_space(*args,**kwargs):
        calls.append(1)
        if len(calls)>1:
            raise OSError(errno.ENOSPC,'disk full during upload')
    monkeypatch.setattr(app.state.pipeline,'ensure_space',no_space)
    with pytest.raises(Exception) as error:
        asyncio.run(m.upload(request))
    assert error.value.status_code==507
    assert preserved.read_text()=='preserve'
    assert not list(m.directory.glob('.*.part'))
    assert not list(m.directory.glob('*.mp4'))
    with m.db() as db:
        assert db.execute('SELECT COUNT(*) FROM uploads').fetchone()[0]==0


def test_registration_tampering_and_vault_collision_never_overwrite(config, video):
    app=create_app(config,start_worker=False,mobile_options=MobileOptions(TOKEN))
    with TestClient(app,base_url='http://127.0.0.1') as c:
        headers=login(c)
        item=upload(c,headers,video).json()
        sha=hashlib.sha256(video).hexdigest()
        existing=config.vault/(sha+'.mp4');existing.write_bytes(b'existing unrelated data')
        r=c.post(f"/mobile/api/uploads/{item['upload_id']}/jobs",headers=headers)
        assert r.status_code==409
        assert existing.read_bytes()==b'existing unrelated data'
        assert app.state.pipeline.store.list()==[]
        assert not list(app.state.mobile.directory.glob('.register-*'))
        assert c.post('/mobile/api/uploads/not-an-id/jobs',headers=headers).status_code==404


def test_registration_capacity_failure_is_retryable(config, video, monkeypatch):
    app=create_app(config,start_worker=False,mobile_options=MobileOptions(TOKEN))
    with TestClient(app,base_url='http://127.0.0.1') as c:
        headers=login(c)
        item=upload(c,headers,video).json()
        original=app.state.pipeline.ensure_space
        def full(*args,**kwargs):
            raise OSError(errno.ENOSPC,'full')
        monkeypatch.setattr(app.state.pipeline,'ensure_space',full)
        endpoint=f"/mobile/api/uploads/{item['upload_id']}/jobs"
        assert c.post(endpoint,headers=headers).status_code==507
        assert app.state.pipeline.store.list()==[]
        assert len(list(app.state.mobile.directory.glob('*.mp4')))==1
        monkeypatch.setattr(app.state.pipeline,'ensure_space',original)
        assert c.post(endpoint,headers=headers).status_code==200
