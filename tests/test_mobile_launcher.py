"""Launcher aliases reuse the same APIs and security policy as the existing UI."""
from pathlib import Path
import secrets
import subprocess

from fastapi.testclient import TestClient
import pytest

from lnzard.dashboard import create_app
from lnzard.mobile import MobileOptions
from lnzard.pipeline_config import PipelineConfig

ORIGIN='https://studio.example.ts.net'


@pytest.fixture
def studio(tmp_path):
    drive=tmp_path/'drive'
    for name in ('INBOX','MUSIC','OUTPUT','FAILED'):(drive/name).mkdir(parents=True)
    config=PipelineConfig(drive,tmp_path/'local',seconds=15,min_free_gb=0)
    token=secrets.token_urlsafe(48)
    return create_app(config,start_worker=False,mobile_options=MobileOptions(token,ORIGIN)),token,config


def authenticate(c,token):
    r=c.post('/mobile/api/login',json={'token':token},headers={'Origin':ORIGIN,'X-LNzard-Login':'1'})
    assert r.status_code==200
    return {'Origin':ORIGIN,'X-LNzard-Token':r.json()['csrf_token']}


def test_launcher_routes_and_pwa_scope(studio):
    app,token,_=studio
    with TestClient(app,base_url=ORIGIN) as c:
        page=c.get('/mobile/');assert page.status_code==200
        for name in ('編集する','TikTok動画を分析する','作った動画を見る','3本で作る'):
            assert name in page.text
        assert '実機未検証' in page.text and '参考動画送信は未対応' in page.text
        assert c.get('/mobile/viral').text==c.get('/viral').text
        assert c.get('/mobile/multicam').text==c.get('/').text
        assert 'id="multicam"' in c.get('/mobile/multicam').text
        assert 'href="/mobile/"' in c.get('/mobile/viral').text
        assert c.get('/mobile/manifest.webmanifest').json()['scope']=='/mobile/'
        assert c.get('/mobile/viral').headers['cache-control']=='no-store'
        assert c.get('/mobile/multicam').headers['cache-control']=='no-store'
        for path in ('/api/viral','/api/materials','/api/jobs','/mobile/api/jobs'):
            assert c.get(path).status_code==401
        assert c.post('/api/viral/compare',json={'ids':['missing']}).status_code==401
        assert c.post('/api/jobs/multicam',json={}).status_code==401
        h=authenticate(c,token)
        assert c.get('/api/viral').status_code==200
        assert c.get('/api/materials').status_code==200
        assert c.post('/api/viral/style',json={'ids':['missing']}).status_code==403
        assert c.post('/api/jobs/multicam',json={}).status_code==403
        assert c.post('/api/viral/compare',json={'ids':['missing']},headers={**h,'Origin':'https://evil.example'}).status_code==403
        assert c.post('/api/jobs/multicam',json={},headers=h).status_code==422
        assert c.get('/api/viral',headers={'Host':'evil.example'}).status_code==400
        assert 'access-control-allow-origin' not in page.headers
        c.post('/mobile/api/logout',headers=h)
        assert c.get('/api/viral').status_code==401
        assert c.get('/api/materials').status_code==401


def test_viral_real_analysis_comparison_and_style_with_mobile_session(studio):
    app,token,config=studio
    source=config.local_root/'viral'/'references'/'reference.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=64x36:r=30:d=4',
                    '-c:v','mpeg4','-threads','2',str(source)],check=True)
    before=source.read_bytes()
    with TestClient(app,base_url=ORIGIN) as c:
        h=authenticate(c,token)
        assert 'reference.mp4' in c.get('/api/viral').json()['files']
        r=c.post('/api/viral/analyze',headers=h,json={'filename':'reference.mp4'})
        assert r.status_code==200,r.text
        key=r.json()['id']
        r=c.post('/api/viral/compare',headers=h,json={'ids':[key]})
        assert r.status_code==200 and r.json()['sample_count']==1
        r=c.post('/api/viral/style',headers=h,json={'ids':[key]})
        assert r.status_code==200 and 'supported' in r.json()
        assert source.read_bytes()==before
        assert app.state.pipeline.store.list()==[]

    # Persisted analyzer reports/styles survive restart without editing jobs.
    style=r.json()
    reopened=create_app(config,start_worker=False,mobile_options=MobileOptions(token,ORIGIN))
    with TestClient(reopened,base_url=ORIGIN) as c:
        assert c.get('/api/viral').status_code==401
        h=authenticate(c,token)
        assert c.get('/api/viral').json()['reports'][0]['id']==key
        assert c.get('/api/viral/'+key).status_code==200
        assert c.post('/api/viral/style',headers=h,json={'ids':[key]}).json()==style
        assert source.read_bytes()==before
        assert reopened.state.pipeline.store.list()==[]
