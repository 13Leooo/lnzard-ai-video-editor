from concurrent.futures import ThreadPoolExecutor
import copy
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from lnzard.dashboard import create_app
from lnzard.ingest import digest
from lnzard.mobile import MobileOptions
from lnzard.multicam import build_multicam_plan
from lnzard.reuse_history import history_snapshot, project_history, verify_unused
from lnzard.templates import capture
from test_reuse_history import scene, make_plan, seed_first_half, record_unit_fixture
from test_multicam import clips
from test_mobile_multicam import studio, upload, submit, TOKEN, ORIGIN
from test_fixed_templates import plans


def test_unused_only_template_skips_used_ranges_and_refuses_exhaustion(scene,tmp_path):
    first=seed_first_half(scene,tmp_path)
    template=capture(first)
    second=make_plan(scene,reuse_mode='unused_only',fixed_template=template)
    assert second['segments'][0]['source_in_frame']==450
    assert all(c['history_overlap_ratio']==0 for c in second['segments'])
    record_unit_fixture(second,scene[1],tmp_path,'second')
    before=history_snapshot(scene[1])
    with pytest.raises(ValueError,match='未使用.*不足'):
        make_plan(scene,reuse_mode='unused_only')
    assert history_snapshot(scene[1])==before


def test_concurrent_plan_commit_and_cached_retry_cannot_reuse(scene,tmp_path):
    first=make_plan(scene,reuse_mode='unused_only')
    cached=copy.deepcopy(first)
    record_unit_fixture(first,scene[1],tmp_path,'first')
    before=history_snapshot(scene[1])
    with pytest.raises(ValueError,match='重複'):
        record_unit_fixture(cached,scene[1],tmp_path,'conflict')
    assert not (tmp_path/'conflict.mp4').exists()
    assert history_snapshot(scene[1])==before
    with pytest.raises(ValueError,match='重複'):
        verify_unused(cached,scene[1],tmp_path/'different-job.mp4')
    verify_unused(cached,scene[1],tmp_path/'first.mp4')  # Its own finalization is idempotent.


def test_all_angles_same_time_coverage_and_legacy_history(plans,tmp_path):
    plan=copy.deepcopy(plans[1]);sync=plan['multicam']['sync']
    # Deliberately show only camera 1: the other two angles must still be excluded.
    plan['segments']=[{'source_id':'camera-1','source_in_frame':120,'source_out_frame':570,
                      'timeline_in_frame':0,'timeline_out_frame':450,'speed':1}]
    db=tmp_path/'history.sqlite3'
    record_unit_fixture(plan,db,tmp_path,'group')
    snapshot=history_snapshot(db)
    assert snapshot[sync['cameras'][0]['sha256']]==[(120,570)]
    assert snapshot[sync['cameras'][1]['sha256']]==[(60,510)]
    assert snapshot[sync['cameras'][2]['sha256']]==[(0,270)]
    with pytest.raises(ValueError,match='別アングル'):
        build_multicam_plan(sync,seconds=15,history_db=db,reuse_mode='unused_only')

    # Old v1 DBs have actual shown angles only. Current sync still projects them.
    with sqlite3.connect(db) as con: con.execute('DROP TABLE sync_coverage')
    old=history_snapshot(db)
    assert sync['cameras'][1]['sha256'] not in old
    projected=project_history(old,[sync])
    assert projected[sync['cameras'][1]['sha256']]==[(60,510)]
    with pytest.raises(ValueError,match='別アングル'):
        build_multicam_plan(sync,seconds=15,history_db=db,reuse_mode='unused_only')


def test_multicam_moves_continuous_audio_to_next_unused_time(plans,clips):
    sync=plans[1]['multicam']['sync']
    past={sync['cameras'][0]['sha256']:[(120,210)]}
    plan=build_multicam_plan(sync,seconds=15,reuse_mode='unused_only',usage_snapshot=past)
    assert plan['multicam']['start_frame']==210
    assert plan['audio']['source_in_frame']==210
    assert all(c['source_in_frame']+next(s['offset_frames'] for s in sync['cameras'] if s['id']==c['source_id'])==210+c['timeline_in_frame'] for c in plan['segments'])
    external=build_multicam_plan(sync,seconds=15,reuse_mode='unused_only',usage_snapshot=past,
        external=clips[3],external_start_seconds=4.25)
    assert external['audio']['source_in_frame']==round(4.25*30)+90


def saved(c,h,material_id,request_id,template_id=None,simultaneous=False):
    data={'material_id':material_id,'request_id':request_id,'simultaneous':simultaneous}
    if template_id: data['template_id']=template_id
    return c.post('/mobile/api/reuse',headers=h,json=data)


def test_upload_only_library_and_new_upload_strict_registration(studio,clips):
    app,c,h=studio;engine=app.state.pipeline
    ids=[upload(c,h,p) for p in clips[0]]
    assert engine.store.list()==[]
    items=c.get('/mobile/api/materials').json()
    assert {i['id'] for i in items}==set(ids)
    first=saved(c,h,ids[0],'1'*32)
    assert first.status_code==200,first.text
    assert saved(c,h,ids[0],'1'*32).json()['id']==first.json()['id']
    assert engine.store.get(first.json()['id'])['settings']['reuse_mode']=='unused_only'
    direct=c.post(f'/mobile/api/uploads/{ids[1]}/jobs?smart_reuse=true',headers=h)
    assert direct.status_code==200
    assert engine.store.get(direct.json()['id'])['settings']['reuse_mode']=='unused_only'
    multi=submit(c,h,ids,smart_reuse=True)
    assert multi.status_code==200,multi.text
    assert engine.store.get(multi.json()['id'])['settings']['reuse_mode']=='unused_only'
    assert submit(c,h,ids,smart_reuse=True).json()['id']==multi.json()['id']
    assert history_snapshot(engine.config.history_db)=={}


@pytest.mark.parametrize('kind',['single','multicam'])
def test_saved_material_security_failure_restart_and_template(studio,plans,clips,monkeypatch,kind):
    app,c,h=studio;engine=app.state.pipeline
    before={p:digest(p) for p in clips[0]}
    ids=[upload(c,h,p) for p in clips[0]]
    # Existing upload paths remain backward compatible. A synchronized group makes
    # its raw materials selectable even before the first render has completed.
    group=submit(c,h,ids).json()['id']
    engine.acquire()
    try:
        engine.process(engine.store.get(group))
        items=c.get('/mobile/api/materials').json()
        assert sum(i['kind']=='single' for i in items)==3
        assert any(i['id']==group and i['kind']=='multicam' for i in items)
        assert 'local_path' not in json.dumps(items)
        material=group if kind=='multicam' else next(i['id'] for i in items if i['kind']=='single' and engine.store.get(i['id'])['sha256']==digest(clips[0][0]))
        template=app.state.mobile.templates.save('DJ MIX',plans[kind=='multicam'])
        assert saved(c,{},material,'1'*32).status_code==403
        assert saved(c,{**h,'Origin':'https://evil.invalid'},material,'1'*32).status_code==403
        assert saved(c,h,'../private','1'*32).status_code==422
        assert c.post('/mobile/api/reuse',headers=h,content=b'x'*2049).status_code==413
        if kind=='multicam': assert saved(c,h,material,'1'*32).status_code==422
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:saved(c,h,material,'1'*32,template['id'],kind=='multicam'),range(2)))
        assert all(r.status_code==200 for r in results)
        key=results[0].json()['id'];assert results[1].json()['id']==key
        job=engine.store.get(key)
        assert job['settings']['reuse_mode']=='unused_only'
        assert job['settings']['fixed_template']==template
        assert saved(c,h,material,'1'*32,template['id'],kind=='multicam').json()['id']==key
        import lnzard.pipeline as pipeline
        export=pipeline.export_xml
        def fail(*args,**kwargs): raise ValueError('XML書き出し失敗テスト')
        monkeypatch.setattr(pipeline,'export_xml',fail)
        engine.process(engine.store.get(key))
        if kind=='multicam': engine.process(engine.store.get(key))
        assert engine.store.get(key)['status']=='failed'
        assert history_snapshot(engine.config.history_db)=={}
        monkeypatch.setattr(pipeline,'export_xml',export)
        engine.process(engine.store.retry(key))
        assert engine.store.get(key)['status']=='completed'
        after=history_snapshot(engine.config.history_db)
        assert after
        plan=json.loads((engine.artifacts(key)/'edit_plan.json').read_text())
        assert plan['fixed_template']['id']==template['id']
        # No second 15-second unused window exists in these 28-second recordings.
        next_id=saved(c,h,material,'2'*32,template['id'],kind=='multicam').json()['id']
        engine.process(engine.store.get(next_id))
        if kind=='multicam': engine.process(engine.store.get(next_id))
        exhausted=engine.store.get(next_id)
        assert exhausted['status']=='failed' and '不足' in exhausted['error']
        assert history_snapshot(engine.config.history_db)==after
        report=engine.jobdir(group)/'sync.json'
        old=report.read_bytes();report.write_bytes(b'changed sync metadata')
        try:
            broken=saved(c,h,material,'3'*32,template['id'],kind=='multicam')
            if kind=='multicam':
                assert broken.status_code==409
            else:
                assert broken.status_code==200
                broken_id=broken.json()['id'];engine.process(engine.store.get(broken_id))
                assert '安全な重複判定' in engine.store.get(broken_id)['error']
            assert history_snapshot(engine.config.history_db)==after
        finally: report.write_bytes(old)
        assert {p:digest(p) for p in before}==before
        c.post('/mobile/api/logout',headers=h)
        assert c.get('/mobile/api/materials').status_code==401
        assert saved(c,h,material,'3'*32).status_code==401
    finally: engine.close()
    reopened=create_app(engine.config,start_worker=False,mobile_options=MobileOptions(TOKEN,ORIGIN))
    assert history_snapshot(engine.config.history_db)==after
    assert reopened.state.pipeline.store.get(key)['status']=='completed'
    assert reopened.state.mobile.templates.get(template['id'])==template
    assert reopened.state.mobile.saved_materials()
