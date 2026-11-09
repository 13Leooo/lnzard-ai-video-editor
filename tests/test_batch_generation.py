from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

from lnzard.dashboard import create_app
from lnzard.edit_plan import build_plan
from lnzard.ingest import digest, fingerprint
from lnzard.mobile import MobileOptions
from lnzard.multicam import build_multicam_plan
from lnzard.reuse_history import history_snapshot, list_usage, merge_intervals
from lnzard.video import probe_media
from test_multicam import clips
from test_fixed_templates import plans
from test_mobile_multicam import studio, upload, submit, ORIGIN, TOKEN


def batch(c,h,material,request='b'*32,count=10,seconds=15,**extra):
    return c.post('/mobile/api/batches',headers=h,json={'material_id':material,'request_id':request,
        'count':count,'seconds':seconds,**extra})


def test_batch_registration_auth_atomicity_snapshot_and_dependencies(studio,clips,plans):
    app,c,h=studio;engine=app.state.pipeline
    item=upload(c,h,clips[0][0])
    assert c.get('/mobile/api/batches').status_code==200
    assert batch(c,{},item).status_code==403
    assert batch(c,{**h,'Origin':'https://evil.invalid'},item).status_code==403
    for n in (0,51,True,10.5): assert batch(c,h,item,count=n).status_code==422
    assert batch(c,h,item,seconds=20).status_code==422
    assert batch(c,h,item,music='../private.wav').status_code==409
    assert c.post('/mobile/api/batches',headers=h,content=b'x'*4097).status_code==413
    assert engine.store.batches()==[]
    template=app.state.mobile.templates.save('DJ MIX',plans[0])
    before=engine.store.settings()
    with ThreadPoolExecutor(2) as pool:
        replies=list(pool.map(lambda _:batch(c,h,item,count=12,seconds=30,template_id=template['id']),range(2)))
    assert all(r.status_code==201 for r in replies)
    key=replies[0].json()['id'];assert replies[1].json()['id']==key
    result=engine.store.batch(key)
    assert result['total']==12 and result['pending']==12
    assert len(result['items'])==len({i['id'] for i in result['items']})==12
    assert engine.store.settings()==before
    for child in result['items']:
        settings=engine.store.get(child['id'])['settings']
        assert settings['seconds']==30 and settings['fixed_template']==template
        assert settings['reuse_mode']=='unused_only'
    assert batch(c,h,item,count=11,seconds=30,template_id=template['id']).status_code==409
    first=engine.store.claim();assert first['id']==result['items'][0]['id']
    assert engine.store.claim() is None  # No later child while the first is active.
    engine.store.recover()
    assert engine.store.claim()['id']==first['id']
    engine.store.change(first['id'],status='failed',error='素材不足テスト',stop_batch=True)
    stopped=engine.store.batch(key)
    assert (stopped['completed'],stopped['failed'],stopped['stopped'],stopped['pending'])==(0,1,11,0)
    assert engine.store.claim() is None
    c.post('/mobile/api/logout',headers=h)
    assert c.get('/mobile/api/batches').status_code==401
    assert c.get('/mobile/api/music').status_code==401
    assert batch(c,h,item).status_code==401


def test_batch_duration_is_separate_from_saved_template(plans,clips,tmp_path):
    template=dict(plans[0])
    from lnzard.templates import capture
    fixed={**capture(template),'seconds':30}
    single=build_plan([clips[0][0]],seconds=15,allow_silent=True,reuse_mode='unused_only',
        history_db=tmp_path/'usage.sqlite3',fixed_template=fixed,output_seconds=15)
    assert single['fixed_template']['seconds']==30 and single['output']['duration_frames']==450
    changed={**fixed,'seconds':30}
    multi=build_multicam_plan(plans[1]['multicam']['sync'],seconds=30,fixed_template=changed,
        output_seconds=15,reuse_mode='unused_only')
    assert multi['fixed_template']['seconds']==30 and multi['output']['duration_frames']==450


def test_music_selection_snapshot_and_change_stops_batch(studio,clips):
    app,c,h=studio;engine=app.state.pipeline
    music=engine.config.music/'DJ.wav';music.write_bytes(b'original sound')
    assert c.get('/mobile/api/music').json()==['DJ.wav']
    item=upload(c,h,clips[0][0])
    created=batch(c,h,item,music='DJ.wav');assert created.status_code==201
    key=created.json()['id'];first=created.json()['items'][0]['id']
    assert engine.store.get(first)['settings']['batch_music_sha256']==digest(music)
    music.write_bytes(b'changed sound')
    engine.seen[music]=(fingerprint(music),0);engine.clock=lambda:100
    engine.acquire()
    try: engine.process(engine.store.claim())
    finally: engine.close()
    result=engine.store.batch(key)
    assert result['failed']==1 and result['stopped']==9 and result['pending']==0
    assert '音楽が登録時から変更' in result['items'][0]['error']
    assert history_snapshot(engine.config.history_db)=={}


def fast_analysis(monkeypatch):
    # Only analysis is controlled. MP4 encoding, XML export, validation, history
    # transactions and OUTPUT publication below use the real production pipeline.
    def audio(path,**kwargs):
        media=probe_media(path);duration=media['audio_duration_seconds']
        return {'schema_version':'lnzard.audio.v1','status':'ok','source':str(Path(path).resolve()),
                'bpm':120,'beats_seconds':[i/2 for i in range(int(duration*2))],
                'buildups':[],'drops':[],'warnings':[]}
    def visual(media):
        return {'scene_starts':[0],'samples':[{'frame':0,'score':1,'motion':0,'quality':1,'lighting_change':0,'brightness':.5}],'warnings':[]}
    monkeypatch.setattr('lnzard.pipeline.analyze_audio',audio)
    monkeypatch.setattr('lnzard.edit_plan.analyze_video',visual)
    monkeypatch.setattr('lnzard.multicam.analyze_video',visual)


def test_twelve_real_jobs_partial_failure_restart_and_no_overlap(studio,tmp_path,monkeypatch):
    app,c,h=studio;config=app.state.pipeline.config;engine=app.state.pipeline
    source=tmp_path/'long.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=red:s=64x36:r=30:d=210',
        '-f','lavfi','-i','sine=frequency=330:sample_rate=8000:duration=210','-c:v','mpeg4','-c:a','aac','-threads','2',str(source)],check=True)
    original=digest(source);item=upload(c,h,source)
    fast_analysis(monkeypatch)
    from lnzard.templates import capture
    plan=build_plan([source],seconds=15,allow_silent=True,reuse_mode='ignore_history',history_db=config.history_db)
    template=app.state.mobile.templates.save('12本用 DJ MIX',plan)
    result=batch(c,h,item,count=12,template_id=template['id'])
    assert result.status_code==201,result.text
    key=result.json()['id']
    import lnzard.pipeline as pipeline
    exporter=pipeline.export_xml;calls=[]
    def fail_once(*args,**kwargs):
        calls.append(1)
        if len(calls)==1: raise ValueError('意図的なXML失敗')
        return exporter(*args,**kwargs)
    monkeypatch.setattr(pipeline,'export_xml',fail_once)
    engine.acquire()
    try:
        for _ in range(3): assert engine.tick() is not None
        partial=engine.store.batch(key)
        assert (partial['completed'],partial['failed'],partial['pending'])==(2,1,9)
        retained={i['id']:digest(engine.artifacts(i['id'])/'final.mp4') for i in partial['items'] if i['status']=='completed'}
        interrupted=engine.store.claim();assert interrupted is not None
    finally: engine.close()
    reopened=create_app(config,start_worker=False,mobile_options=MobileOptions(TOKEN,ORIGIN))
    engine=reopened.state.pipeline
    assert engine.store.batch(key)['completed']==2
    engine.acquire()
    try:
        assert engine.store.get(interrupted['id'])['status']=='waiting'
        for _ in range(9): assert engine.tick() is not None
        assert engine.tick() is None
    finally: engine.close()
    done=engine.store.batch(key)
    assert (done['total'],done['completed'],done['failed'],done['stopped'],done['pending'])==(12,11,1,0,0)
    ranges=[]
    for child in done['items']:
        job=engine.store.get(child['id'])
        if job['status']!='completed':
            assert '意図的なXML失敗' in job['error'];continue
        folder=Path(job['output_path'])
        assert (folder/'final.mp4').is_file() and (folder/'timeline.xml').is_file()
        saved=json.loads((folder/'edit_plan.json').read_text())
        assert saved['fixed_template']['id']==template['id']
        ranges.extend((s['source_in_frame'],s['source_out_frame']) for s in saved['segments'])
    assert sum(hi-lo for lo,hi in ranges)==11*450
    assert sum(hi-lo for lo,hi in merge_intervals(ranges))==11*450
    assert sum(r['source_out_frame']-r['source_in_frame'] for r in list_usage(config.history_db))==11*450
    assert digest(source)==original
    assert all(digest(engine.artifacts(i)/'final.mp4')==sha for i,sha in retained.items())
    with TestClient(reopened,base_url=ORIGIN) as client:
        assert client.get('/mobile/api/batches').status_code==401
        auth=client.post('/mobile/api/login',json={'token':TOKEN},headers={'Origin':ORIGIN,'X-LNzard-Login':'1'})
        assert auth.status_code==200
        assert client.get('/mobile/api/batches').json()[0]['completed']==11


def test_multicam_batch_exhaustion_keeps_success_and_stops_pending(studio,clips,plans,monkeypatch):
    app,c,h=studio;engine=app.state.pipeline
    ids=[upload(c,h,p) for p in clips[0]]
    group=submit(c,h,ids).json()['id']
    fast_analysis(monkeypatch)
    engine.acquire()
    try:
        engine.process(engine.store.get(group))
        engine.store.change(group,status='completed')  # Fixture synchronization only; not a render/history record.
        template=app.state.mobile.templates.save('3カメラ MIX',plans[1])
        created=batch(c,h,group,simultaneous=True,template_id=template['id'])
        assert created.status_code==201,created.text
        key=created.json()['id']
        for _ in range(4): assert engine.tick() is not None  # sync/render first, then sync/exhaustion second
        result=engine.store.batch(key)
        assert (result['completed'],result['failed'],result['stopped'],result['pending'])==(1,1,8,0)
        assert '不足' in result['items'][1]['error']
        assert (Path(engine.store.get(result['items'][0]['id'])['output_path'])/'final.mp4').is_file()
        assert (Path(engine.store.get(result['items'][0]['id'])['output_path'])/'timeline.xml').is_file()
        assert len(history_snapshot(engine.config.history_db))==3
    finally: engine.close()
