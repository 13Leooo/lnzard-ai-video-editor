import re

from playwright.sync_api import expect
import pytest

from test_mobile_simple_browser import browser, setup


@pytest.mark.parametrize('width',[360,412])
@pytest.mark.parametrize('kind',['single','multicam'])
def test_phone_batch_confirmation_progress_and_reload(browser,width,kind):
    context,page,calls,errors=setup(browser,width)
    sent=[];state={'created':False}
    items=[{'id':f'{i:032x}','position':i,'status':'completed' if i<=10 else 'failed' if i==11 else 'stopped',
            'error':None if i<=10 else '素材不足の確認テスト'} for i in range(1,13)]
    result={'id':'b'*32,'total':12,'completed':10,'failed':1,'stopped':1,'pending':0,'items':items}
    def route_request(route):
        req=route.request;assert req.headers['x-lnzard-token']=='mobile-csrf'
        if req.url.endswith('/materials'):
            return route.fulfill(json=[{'id':'f'*32,'kind':kind,'name':'保存DJ素材','used_seconds':0}])
        if req.url.endswith('/templates'):
            return route.fulfill(json=[{'id':'e'*32,'name':'DJ MIX','version':2,'seconds':15}])
        if req.url.endswith('/music'): return route.fulfill(json=['DJ MIX.wav'])
        if req.method=='POST':
            data=req.post_data_json
            assert data['count']==12 and data['seconds']==30
            assert data['material_id']=='f'*32 and data['template_id']=='e'*32
            assert data['music']=='DJ MIX.wav' and data['simultaneous']==(kind=='multicam')
            assert data['music_start_seconds']==(2.5 if kind=='multicam' else 0)
            assert re.fullmatch('[a-f0-9]{32}',data['request_id'])
            sent.append(data);state['created']=True
            return route.fulfill(status=201,json={**result,'completed':0,'failed':0,'stopped':0,'pending':12,'items':[]})
        return route.fulfill(json=[result] if state['created'] else [])
    for path in ('materials','templates','music','batches'):
        page.route('**/mobile/api/'+path,route_request)
    def jobs(route):
        route.fulfill(json=[{'id':f'{1:032x}','kind':kind,'status':'completed','stage':'completed','error':None,'created_at':'2026-11-09',
            **({'batch':{'batch_id':'b'*32,'batch_index':1,'batch_count':12}} if state['created'] else {})}])
    page.route('**/mobile/api/jobs',jobs)
    try:
        page.locator('.studio-nav').get_by_role('link',name='編集する',exact=True).click()
        page.get_by_role('button',name='まとめて動画を作る',exact=True).click()
        expect(page.locator('#batch-material option')).to_have_count(2)
        page.locator('#batch-material').select_option('f'*32)
        page.locator('#batch-music').select_option('DJ MIX.wav')
        if kind=='multicam':
            expect(page.locator('#batch-submit')).to_be_disabled()
            page.locator('#batch-sync').check()
            page.locator('#batch-music-start').fill('2.5')
        page.locator('#batch-template').select_option('e'*32)
        page.locator('#batch-count').fill('12')
        page.locator('#batch-seconds').select_option('30')
        page.once('dialog',lambda dialog:dialog.dismiss())
        page.locator('#batch-submit').click();assert not sent
        page.once('dialog',lambda dialog:dialog.accept())
        page.locator('#batch-submit').evaluate('(b)=>{b.click();b.click()}')
        expect(page.locator('[data-view=projects]')).to_be_visible()
        expect(page.locator('#batch-history')).to_contain_text('完了 10/12本・失敗 1本・停止 1本')
        page.locator('#batch-history summary').click()
        expect(page.locator('#batch-history')).to_contain_text('素材不足の確認テスト')
        expect(page.locator('#batch-history').get_by_role('link',name='1本目 Premiere XMLを保存',exact=True)).to_have_attribute('href','/mobile/api/jobs/'+f'{1:032x}'+'/xml')
        assert len(sent)==1
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        page.reload();page.locator('#workspace').wait_for(state='visible')
        expect(page.locator('#batch-history')).to_contain_text('完了 10/12本')
        page.locator('.studio-nav').get_by_role('link',name='編集する',exact=True).click()
        page.get_by_role('button',name='まとめて動画を作る',exact=True).click()
        expect(page.locator('#batch-history')).to_contain_text('完了 10/12本')
        assert len(sent)==1 and not errors
    finally: context.close()
