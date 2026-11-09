import copy
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

import numpy as np
import pytest
from fastapi.testclient import TestClient

from lnzard.dashboard import create_app
from lnzard.edit_plan import build_plan
from lnzard.ingest import digest
from lnzard.mobile import MobileOptions
from lnzard.multicam import synchronize, build_multicam_plan
from lnzard.premiere_xml import validate_xml
from lnzard.templates import TemplateStore, capture, layout, validate_template
from test_multicam import clips, decode_pcm
from test_mobile_multicam import studio, upload, submit, ORIGIN, TOKEN


@pytest.fixture(scope='module')
def plans(clips, tmp_path_factory):
    root=tmp_path_factory.mktemp('template-plans')
    analysis=root/'analysis.json'
    analysis.write_text(json.dumps({'schema_version':'lnzard.audio.v1','status':'ok',
        'source':str(clips[0][0]),'bpm':120,'beats_seconds':[i/2 for i in range(56)],
        'buildups':[{'start_seconds':4,'end_seconds':6}], 'drops':[{'time_seconds':6}]}))
    single=build_plan([clips[0][0]],analysis,seconds=15,reuse_mode='ignore_history',history_db=root/'history.sqlite3')
    multi=build_multicam_plan(synchronize(clips[0]),seconds=15,analysis_file=analysis,reuse_mode='ignore_history')
    return single,multi


def test_append_only_versions_restart_concurrency_and_path_free(plans,tmp_path):
    store=TemplateStore(tmp_path)
    first=store.save('L-Nzard DJ MIX V1',plans[1])
    frozen=copy.deepcopy(first)
    with ThreadPoolExecutor(3) as pool:
        versions=list(pool.map(lambda _:store.save(first['name'],plans[0]),range(3)))
    assert sorted(t['version'] for t in versions)==[2,3,4]
    reopened=TemplateStore(tmp_path)
    assert reopened.get(first['id'])==frozen
    assert len(reopened.list())==4
    assert all(v['id']!=first['id'] for v in versions)
    assert all(x['status']=='unsupported' and x['value'] is None for x in first['effects'].values())
    encoded=json.dumps(first)
    assert 'path' not in encoded and str(tmp_path) not in encoded
    for name in ('',' ','x'*81,'bad\nname','bad\x00name'):
        with pytest.raises(ValueError): store.save(name,plans[0])
    with pytest.raises(ValueError): reopened.get('../private')
    bad=copy.deepcopy(first);bad['cuts'][0]['beats']=float('nan')
    with pytest.raises(ValueError): validate_template(bad)


def test_unrelated_database_is_not_modified(tmp_path):
    path=tmp_path/'fixed-templates.sqlite3'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE existing (value TEXT)')
        db.execute("INSERT INTO existing VALUES ('preserve')")
    before=path.read_bytes()
    with pytest.raises(ValueError,match='専用DB'):
        TemplateStore(tmp_path)
    assert path.read_bytes()==before


def test_tempo_beat_and_section_layout_not_fixed_seconds(plans):
    template=capture(plans[0])
    template['cuts']=[{'beats':4,'camera':None,'section':'normal'}, {'beats':4,'camera':None,'section':'drop'}]
    slow,_=layout(template,{'bpm':120},450)
    fast,notes=layout(template,{'bpm':240},450)
    assert slow[0]['out']==60 and fast[0]['out']==30
    assert fast[-1]['out']==slow[-1]['out']==450
    assert len(fast)>len(slow) and any('繰り返し' in n for n in notes)
    section,_=layout(template,{'bpm':120,'drops':[{'time_seconds':2.3}], 'beats_seconds':[2]},450)
    assert section[0]['out']==69  # New drop boundary takes priority over the ordinary beat.
    shifted,_=layout(template,{'bpm':120,'drops':[{'time_seconds':6.3}]},450,audio_in=120)
    assert shifted[0]['out']==69
    snap,_=layout(template,{'bpm':120,'beats_seconds':[2.1]},450)
    assert snap[0]['out']==63
    template['reference_bpm']=None
    assert any('BPM未検出' in n for n in layout(template,{},450)[1])


def test_cross_camera_count_and_fixed_cut_order(plans,clips,tmp_path):
    original=capture(plans[1])
    single=build_plan([clips[0][0]],seconds=15,reuse_mode='ignore_history',
                      history_db=tmp_path/'reuse.sqlite3',fixed_template=original)
    assert single['fixed_template']==original
    assert all(c['source_id']=='video-0' for c in single['segments'])
    assert any('カメラ順は使わず' in w for w in single['warnings'])
    # A single-camera template also drives a 3-camera timeline.
    template=capture(plans[0])
    template['reference_bpm']=120
    template['cuts']=[{'beats':4,'camera':None,'section':'normal'}]
    multi=build_multicam_plan(synchronize(clips[0]),seconds=15,fixed_template=template,reuse_mode='ignore_history')
    assert multi['fixed_template']==template
    assert multi['segments'][0]['timeline_out_frame']==60
    # Explicit camera order is used when those synchronized camera intervals exist.
    template['cuts']=[{'beats':2,'camera':1,'section':'normal'}, {'beats':2,'camera':0,'section':'normal'}]
    ordered=build_multicam_plan(synchronize(clips[0]),seconds=15,fixed_template=template,reuse_mode='ignore_history')
    assert [c['source_id'] for c in ordered['segments'][:4]]==['camera-2','camera-1','camera-2','camera-1']


def test_template_api_security_snapshot_and_idempotency(studio,plans,clips):
    app,c,h=studio;engine=app.state.pipeline
    job=engine.store.enqueue('a'*64,'completed.mp4')
    endpoint=f"/mobile/api/jobs/{job['id']}/templates"
    assert c.post(endpoint,headers=h,json={'name':'DJ'}).status_code==409
    engine.store.change(job['id'],status='completed')
    path=engine.jobdir(job['id'])/'edit_plan.json';path.write_text(json.dumps(plans[0]))
    before=digest(path);settings=engine.store.settings()
    assert c.post(endpoint,json={'name':'DJ'}).status_code==403
    assert c.post(endpoint,headers={**h,'Origin':'https://evil.invalid'},json={'name':'DJ'}).status_code==403
    assert c.post(endpoint,headers=h,json={'name':'DJ','path':'/private'}).status_code==422
    assert c.post(endpoint,headers=h,content=b'x'*1025).status_code==413
    assert c.post(endpoint,headers=h,json={'name':'bad\nname'}).status_code==409
    first=c.post(endpoint,headers=h,json={'name':'DJ'});assert first.status_code==201,first.text
    first=first.json();second=c.post(endpoint,headers=h,json={'name':'DJ'}).json()
    assert (first['version'],second['version'])==(1,2)
    assert first['source_job_id']==job['id']
    assert digest(path)==before
    ids=[upload(c,h,p) for p in clips[0]]
    url=f'/mobile/api/uploads/{ids[0]}/jobs?template_id={first["id"]}'
    result=c.post(url,headers=h);assert result.status_code==200,result.text
    single=result.json()['id']
    assert c.post(url,headers=h).json()['id']==single
    assert engine.store.get(single)['settings']['fixed_template']==first
    listed=next(j for j in c.get('/mobile/api/jobs').json() if j['id']==single)
    assert listed['template']=={k:first[k] for k in ('id','name','version','source_job_id')}
    group=submit(c,h,ids,template_id=first['id']).json()['id']
    assert submit(c,h,ids,template_id=first['id']).json()['id']==group
    assert submit(c,h,ids,template_id=second['id']).json()['id']!=group
    assert engine.store.get(group)['settings']['fixed_template']==first
    assert engine.store.settings()==settings
    path.unlink();path.symlink_to(clips[0][0])
    assert c.post(endpoint,headers=h,json={'name':'DJ'}).status_code==409
    c.post('/mobile/api/logout',headers=h)
    assert c.get('/mobile/api/templates').status_code==401
    assert c.post(endpoint,headers=h,json={'name':'DJ'}).status_code==401
    reopened=create_app(engine.config,start_worker=False,mobile_options=MobileOptions(TOKEN,ORIGIN))
    assert reopened.state.mobile.templates.get(first['id'])==first
    assert reopened.state.pipeline.store.get(single)['settings']['fixed_template']==first


@pytest.mark.parametrize('kind',['single','multicam'])
def test_real_template_mp4_xml_audio_and_unchanged_originals(studio,plans,clips,kind):
    app,c,h=studio;engine=app.state.pipeline
    template=app.state.mobile.templates.save('DJ MIX',plans[kind=='multicam'])
    before={p:digest(p) for p in clips[0]}
    ids=[upload(c,h,p) for p in (clips[0] if kind=='multicam' else clips[0][:1])]
    if kind=='multicam':
        key=submit(c,h,ids,template_id=template['id']).json()['id']
    else:
        key=c.post(f'/mobile/api/uploads/{ids[0]}/jobs?template_id={template["id"]}',headers=h).json()['id']
    engine.acquire()
    try:
        engine.process(engine.store.get(key))
        if kind=='multicam': engine.process(engine.store.get(key))
        job=engine.store.get(key);assert job['status']=='completed',job['error']
        folder=engine.artifacts(key);plan=json.loads((folder/'edit_plan.json').read_text())
        assert plan['fixed_template']==template
        validate_xml((folder/'timeline.xml').read_bytes(),plan)
        assert c.get(f'/mobile/api/jobs/{key}/preview').status_code==200
        assert c.get(f'/mobile/api/jobs/{key}/xml').status_code==200
        actual=decode_pcm(folder/'final.mp4');expected=decode_pcm(plan['audio']['path'])
        start=plan['audio']['source_in_frame']*1600
        for second in (0,3,6,9,12):
            i=second*48000;n=2*48000
            assert np.corrcoef(actual[i:i+n],expected[start+i:start+i+n])[0,1]>.9
        assert {p:digest(p) for p in before}==before
    finally: engine.close()
