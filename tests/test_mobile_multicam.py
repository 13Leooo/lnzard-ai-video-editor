"""In-process 3-upload integration, real local FFmpeg, no server connections."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import numpy as np
import pytest

from lnzard.dashboard import create_app
from lnzard.ingest import digest
from lnzard.mobile import MobileOptions
from lnzard.pipeline_config import PipelineConfig
from lnzard.reuse_history import list_usage
from test_multicam import clips, decode_pcm

ORIGIN = 'https://studio.example.ts.net'
TOKEN = 'test-only-' + 'a' * 48


@pytest.fixture
def studio(tmp_path):
    drive = tmp_path / 'drive'
    for name in ('INBOX','MUSIC','OUTPUT','FAILED'): (drive/name).mkdir(parents=True)
    config = PipelineConfig(drive, tmp_path/'local', seconds=15, min_free_gb=0)
    app = create_app(config, start_worker=False, mobile_options=MobileOptions(TOKEN,ORIGIN))
    with TestClient(app,base_url=ORIGIN) as client:
        response=client.post('/mobile/api/login',json={'token':TOKEN},headers={'Origin':ORIGIN,'X-LNzard-Login':'1'})
        headers={'Origin':ORIGIN,'X-LNzard-Token':response.json()['csrf_token']}
        yield app,client,headers


def upload(client,headers,path):
    response=client.post('/mobile/api/uploads',content=path.read_bytes(),headers={**headers,'X-Upload-Name':path.name,'Content-Type':'video/mp4'})
    assert response.status_code==201,response.text
    return response.json()['upload_id']


def submit(client,headers,ids,**extra):
    return client.post('/mobile/api/multicam',headers=headers,json={'upload_ids':ids,'simultaneous':True,**extra})


def test_authenticated_exact_three_and_no_fallback(studio,clips):
    app,client,h=studio
    ids=[upload(client,h,path) for path in clips[0]]
    assert submit(client,{},ids).status_code==403
    assert submit(client,{**h,'Origin':'https://evil.example'},ids).status_code==403
    for values in (ids[:2],ids+[ids[0]],[ids[0]]*3,['../escape']*3):
        assert submit(client,h,values).status_code==422
    assert submit(client,h,ids,simultaneous=False).status_code==422
    assert submit(client,h,ids,offsets=[0,0,0]).status_code==422
    assert client.post('/mobile/api/multicam',content=b'x'*2049,headers=h).status_code==413
    assert app.state.pipeline.store.list()==[]
    client.post('/mobile/api/logout',headers=h)
    assert submit(client,h,ids).status_code==401


def test_same_video_duplicate_refused(studio,clips):
    app,client,h=studio
    ids=[upload(client,h,clips[0][0]) for _ in range(3)]
    assert submit(client,h,ids).status_code==409
    assert app.state.pipeline.store.list()==[]


def test_atomic_materials_and_idempotent_group(studio,clips):
    app,client,h=studio; engine=app.state.pipeline
    ids=[upload(client,h,path) for path in clips[0]]
    settings=engine.store.settings()
    before={p:digest(p) for p in clips[0]}
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(lambda _:submit(client,h,ids),range(2)))
    assert all(r.status_code==200 for r in results)
    assert results[0].json()['id']==results[1].json()['id']
    job=engine.store.get(results[0].json()['id'])
    assert job['settings']['multicam']['mobile_auto'] is True
    assert len(engine.store.list())==4
    assert len(client.get('/mobile/api/jobs').json())==1
    assert len(client.get('/api/jobs').json())==1
    assert sum(r['status']=='material' for r in engine.store.list())==3
    claimed=engine.store.claim()
    assert claimed['id']==job['id']  # No unintended 3 single-camera renders.
    assert engine.store.claim() is None
    assert engine.store.settings()==settings
    assert {p:digest(p) for p in before}==before
    # The original single-video API still creates a separate, normal waiting job.
    single=client.post(f'/mobile/api/uploads/{ids[0]}/jobs',headers=h)
    assert single.status_code==200 and single.json()['kind']=='single'
    assert single.json()['status']=='waiting'


@pytest.mark.parametrize('bad',['silent','mismatch'])
def test_audio_failure_stops_with_japanese_reason(studio,clips,bad):
    app,client,h=studio; engine=app.state.pipeline
    files=[*clips[0][:2],clips[1] if bad=='silent' else clips[2]]
    ids=[upload(client,h,path) for path in files]
    group=submit(client,h,ids).json(); engine.acquire()
    try:
        engine.process(engine.store.get(group['id']))
        job=engine.store.get(group['id'])
        assert job['status']=='failed'
        assert ('音声' in job['error']) if bad=='silent' else ('信頼度' in job['error'] or '曖昧' in job['error'])
        assert not list(engine.jobdir(job['id']).glob('*.mp4'))
        assert client.get(f"/mobile/api/jobs/{job['id']}/xml").status_code==409
        assert all(path.is_file() for path in files)
    finally: engine.close()


def test_three_upload_sync_auto_render_mp4_xml_and_audio(studio,clips):
    app,client,h=studio; engine=app.state.pipeline
    ids=[upload(client,h,path) for path in clips[0]]
    response=submit(client,h,ids); assert response.status_code==200,response.text
    key=response.json()['id']; before={p:digest(p) for p in clips[0]}; engine.acquire()
    try:
        engine.process(engine.store.get(key))
        job=engine.store.get(key)
        assert job['status']=='waiting',job['error']
        assert job['settings']['multicam_approved'] is True
        assert len(job['settings']['multicam_sync_sha256'])==64
        sync=client.get(f'/mobile/api/jobs/{key}/sync').json()
        assert [c['offset_frames'] for c in sync['cameras']]==[0,60,120]
        assert all(c['confidence']>.8 for c in sync['cameras'][1:])
        assert 'path' not in sync['cameras'][0]
        engine.process(job)
        job=engine.store.get(key)
        assert job['status']=='completed',job['error']
        folder=engine.artifacts(key)
        data=json.loads(subprocess.run(['ffprobe','-v','error','-show_streams','-of','json',str(folder/'final.mp4')],capture_output=True,check=True).stdout)
        video=next(s for s in data['streams'] if s['codec_type']=='video')
        assert video['width']*16==video['height']*9
        plan=json.loads((folder/'edit_plan.json').read_text())
        assert len({s['source_id'] for s in plan['segments']})>=2
        actual=decode_pcm(folder/'final.mp4'); expected=decode_pcm(plan['audio']['path'])
        start=plan['audio']['source_in_frame']*1600
        assert len(actual)>=15*48000
        for second in (0,3,6,9,12):
            part=slice(second*48000,(second+2)*48000)
            assert np.corrcoef(actual[:15*48000][part],expected[start:start+15*48000][part])[0,1]>.9
        assert client.get(f'/mobile/api/jobs/{key}/preview').status_code==200
        xml=client.get(f'/mobile/api/jobs/{key}/xml')
        assert xml.status_code==200 and '<xmeml' in xml.text
        assert 'attachment' in xml.headers['content-disposition']
        assert submit(client,h,ids).json()['id']==key
        assert len(engine.store.list())==4
        assert {p:digest(p) for p in before}==before
        client.post('/mobile/api/logout',headers=h)
        for kind in ('preview','xml','sync'):
            assert client.get(f'/mobile/api/jobs/{key}/{kind}').status_code==401
    finally: engine.close()


    history = list_usage(engine.config.history_db)
    events = engine.store.events(key)
    settings = engine.store.settings()
    bundle_hashes = {p.name:digest(p) for p in folder.iterdir() if p.is_file()}
    assert history
    reopened = create_app(engine.config, start_worker=False, mobile_options=MobileOptions(TOKEN,ORIGIN))
    with TestClient(reopened,base_url=ORIGIN) as c:
        assert c.get('/mobile/api/jobs').status_code==401
        login=c.post('/mobile/api/login',json={'token':TOKEN},headers={'Origin':ORIGIN,'X-LNzard-Login':'1'})
        h={'Origin':ORIGIN,'X-LNzard-Token':login.json()['csrf_token']}
        assert submit(c,h,ids).json()['id']==key
        assert len(c.get('/mobile/api/jobs').json())==1
        assert c.get(f'/mobile/api/jobs/{key}/preview').status_code==200
        assert c.get(f'/mobile/api/jobs/{key}/xml').status_code==200
        assert reopened.state.pipeline.store.get(key)==job
        assert reopened.state.pipeline.store.events(key)==events
        assert reopened.state.pipeline.store.settings()==settings
        assert reopened.state.pipeline.store.claim() is None
        assert list_usage(engine.config.history_db)==history
        assert {p.name:digest(p) for p in folder.iterdir() if p.is_file()}==bundle_hashes
        assert {p:digest(p) for p in before}==before
