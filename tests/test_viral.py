"""Synthetic references only: no network or copyrighted test downloads."""
import json
import shutil
import subprocess

from fastapi.testclient import TestClient
import pytest

from lnzard.dashboard import create_app
from lnzard.edit_plan import build_plan
from lnzard.pipeline_config import PipelineConfig
from lnzard.viral import analyze_reference, compare_reports, digest, make_style, text_checked, validate_style
from lnzard.viral_store import ViralStore


@pytest.fixture(scope='module')
def references(tmp_path_factory):
    root = tmp_path_factory.mktemp('viral-media')
    result = {}
    for name, size, rate, length in [('portrait','36x64','30',4),('landscape','64x36','30000/1001',4),('short','36x64','30',.1),('long','36x64','30',16)]:
        p = root / (name+'.mp4')
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i',f'testsrc2=s={size}:r={rate}:d={length}','-c:v','mpeg4','-threads','2',str(p)],check=True)
        result[name]=p
    p=root/'cuts.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=black:s=36x64:r=30:d=1','-f','lavfi','-i','color=white:s=36x64:r=30:d=1','-filter_complex','[0:v][1:v]concat=n=2:v=1:a=0[v]','-map','[v]','-c:v','mpeg4','-threads','2',str(p)],check=True)
    result['cuts']=p
    p=root/'vfr.mp4'
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=36x64:r=30:d=4','-vf',"select='if(lt(t,2),not(mod(n,2)),1)'",'-fps_mode','vfr','-c:v','mpeg4','-threads','2',str(p)],check=True)
    result['vfr']=p
    p=root/'audio.mkv'
    subprocess.run(['ffmpeg','-v','error','-i',str(result['portrait']),'-f','lavfi','-i','sine=frequency=440:duration=4','-c:v','copy','-c:a','pcm_s16le',str(p)],check=True)
    result['audio']=p
    return result


@pytest.mark.parametrize('name',['portrait','landscape','vfr','cuts','audio'])
def test_reference_formats_readonly(references,name):
    source=references[name]
    before=digest(source)
    r=analyze_reference(source)
    assert digest(source)==before
    assert r['schema_version']=='lnzard.viral.v1'
    assert r['video']['average_cut_seconds']>0
    assert r['text']['events_per_second'] is None
    assert r['metadata']=={}
    assert r['visual']['zoom']['status']=='unknown'
    assert r['audio']['status'] in ('ok','silent','no_audio')
    assert json.loads(json.dumps(r,allow_nan=False))==r
    if name=='landscape': assert r['video']['aspect_ratio']>1
    if name=='portrait': assert r['video']['aspect_ratio']<1
    if name=='cuts': assert len(r['video']['cuts_seconds'])>=1


def test_short_invalid(references,tmp_path):
    with pytest.raises(ValueError): analyze_reference(references['short'])
    invalid=tmp_path/'bad.mp4'; invalid.write_text('not video')
    with pytest.raises(subprocess.CalledProcessError): analyze_reference(invalid)
    with pytest.raises(FileNotFoundError): analyze_reference(tmp_path/'missing.mp4')


def test_cache_metadata_text_history_unchanged(references,tmp_path,monkeypatch):
    store=ViralStore(tmp_path/'viral')
    original=digest(references['portrait'])
    a=store.analyze(references['portrait'])
    monkeypatch.setattr('lnzard.viral_store.analyze_reference',lambda *a,**k: pytest.fail('cache not reused'))
    renamed=tmp_path/'renamed.mp4'; shutil.copyfile(references['portrait'],renamed)
    b=store.analyze(renamed,{'views':100,'likes':5,'url':'https://example.invalid/no-fetch'},[{'start_seconds':0,'end_seconds':1,'box':[0,.1,1,.2]}])
    assert b['report']['cache_reused']
    assert a['report']['reference_id']==b['report']['reference_id']
    assert store.get(a['id'])['metadata']=={}
    assert store.get(b['id'])['text']['in_opening']
    assert len(store.list())==2
    assert digest(references['portrait'])==original
    assert not (tmp_path/'reuse.sqlite3').exists()
    assert (store.root/b['id']/'editing_style.json').exists()
    compare=compare_reports([b['report']])
    assert compare['rows'][0]['like_rate']==.05
    assert compare_reports([a['report'],b['report']])['sample_count']==1


def test_comparison_style_and_optin(references,tmp_path):
    a=analyze_reference(references['portrait'])
    b=analyze_reference(references['landscape'],metadata={'likes':10})
    comparison=compare_reports([a,b])
    assert comparison['sample_count']==2
    assert comparison['confidence']=='low'
    assert all(r['like_rate'] is None for r in comparison['rows'])
    style=make_style([a,b]); style['supported']['cut_interval_seconds']=1
    plan=build_plan([references['long']],seconds=30,allow_silent=True,editing_style=style)
    assert plan['output']['duration_frames']==450
    assert plan['editing_style']['applied']['cut_interval_seconds']==1
    assert len(plan['segments'])>=15
    normal=build_plan([references['long']],seconds=15,allow_silent=True)
    assert 'editing_style' not in normal
    assert len(normal['segments'])<len(plan['segments'])
    style['supported']['cut_interval_seconds']=float('nan')
    with pytest.raises(ValueError): validate_style(style)
    with pytest.raises(ValueError): compare_reports([])


@pytest.mark.parametrize('annotations',[[{'start_seconds':2,'end_seconds':1}],[{'start_seconds':0,'end_seconds':1,'box':[.9,0,.5,1]}],[{'start_seconds':float('nan'),'end_seconds':1}]])
def test_invalid_annotations(annotations):
    with pytest.raises(ValueError): text_checked(annotations,4)


def test_failures_lock_and_performance(references,tmp_path,monkeypatch):
    import fcntl
    store=ViralStore(tmp_path/'viral')
    with (store.root/'analysis.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(ValueError,match='解析中'): store.analyze(references['portrait'])
    monkeypatch.setattr('lnzard.viral_store.analyze_reference',lambda *a,**k: (_ for _ in ()).throw(ValueError('synthetic failure')))
    with pytest.raises(ValueError,match='synthetic failure'): store.analyze(references['portrait'])
    assert store.list()[0]['status']=='failed'
    with pytest.raises(ValueError): store.performance({})
    key=store.performance({'output_id':'job1','style_id':'style1','engine_version':'v1','edit_plan_sha256':'a'*64,'metrics':{'views':None},'cut_count':10,'average_cut_seconds':2,'opening':{},'drop_positions_seconds':[],'platform':'TikTok','posted_at':None,'url':None})
    assert key


def test_ui_api_security_and_report(references,tmp_path):
    cfg=PipelineConfig(tmp_path/'drive',tmp_path/'local',min_free_gb=0)
    app=create_app(cfg,start_worker=False)
    folder=cfg.local_root/'viral'/'references'
    shutil.copyfile(references['portrait'],folder/'ref.mp4')
    with TestClient(app,base_url='http://localhost') as c:
        assert c.get('/viral').status_code==200
        assert c.get('/static/viral.js').status_code==200
        assert c.post('/api/viral/analyze',json={'filename':'ref.mp4'}).status_code==403
        headers={'x-lnzard-token':c.get('/api/session').json()['csrf_token']}
        assert c.post('/api/viral/analyze',headers=headers,json={'filename':'../../original.mp4'}).status_code==400
        assert c.get('/api/viral').json()['files']==['ref.mp4']
        r=c.post('/api/viral/analyze',headers=headers,json={'filename':'ref.mp4'})
        assert r.status_code==200,r.text
        key=r.json()['id']
        assert c.get('/api/viral/'+key).json()['reference_id']
        assert c.post('/api/viral/compare',headers=headers,json={'ids':[key]}).json()['sample_count']==1
        assert c.post('/api/viral/style',headers=headers,json={'ids':[key]}).json()['supported']['seconds']==15
        assert c.get('/api/jobs').json()==[]
        assert c.post('/api/viral/analyze',headers=headers,json={'filename':'ref.mp4','metadata':{'views':-1}}).status_code==409


def test_style_shared_mp4_xml_timeline(references,tmp_path):
    import xml.etree.ElementTree as ET
    from lnzard.render import render_plan, inspect_output
    from lnzard.premiere_xml import export_xml
    from lnzard.compatibility import prepare_plan
    style=make_style([analyze_reference(references['portrait'])])
    style['supported']['cut_interval_seconds']=3
    plan=build_plan([references['long']],allow_silent=True,editing_style=style)
    plan=prepare_plan(plan,tmp_path/'compatibility')
    mp4=tmp_path/'final.mp4'
    xml=tmp_path/'final.xml'
    render_plan(plan,mp4,record_history=False)
    export_xml(plan,xml)
    root=ET.parse(xml).getroot()
    clips=root.findall('./sequence/media/video/track/clipitem')
    assert len(clips)==len(plan['segments'])
    assert [(int(c.findtext('start')),int(c.findtext('end'))) for c in clips]==[(s['timeline_in_frame'],s['timeline_out_frame']) for s in plan['segments']]
    info=inspect_output(mp4)
    video=next(s for s in info['streams'] if s['codec_type']=='video')
    assert int(video['nb_frames'])==plan['output']['duration_frames']==450


def test_storage_full_and_interrupted_job(references,tmp_path,monkeypatch):
    from collections import namedtuple
    store=ViralStore(tmp_path/'viral')
    with store.connect() as db:
        db.execute("INSERT INTO reports(id,source,status) VALUES ('interrupted','unused','analyzing')")
    source_hash=digest(references['portrait'])
    original_usage=shutil.disk_usage
    Usage=namedtuple('Usage','total used free')
    monkeypatch.setattr('lnzard.viral_store.shutil.disk_usage',lambda p:Usage(1000,999,1))
    with pytest.raises(ValueError,match='空き容量'): store.analyze(references['portrait'])
    monkeypatch.setattr('lnzard.viral_store.shutil.disk_usage',original_usage)
    store.analyze(references['portrait'])
    assert any(r['id']=='interrupted' and r['status']=='failed' for r in store.list())
    assert digest(references['portrait'])==source_hash
