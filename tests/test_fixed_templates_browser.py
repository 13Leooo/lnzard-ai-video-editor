"""Reuse the offline Japanese UI harness; no server or external connection."""
import pytest
from playwright.sync_api import expect

from test_mobile_simple_browser import browser, setup


@pytest.mark.parametrize('width',[360,412])
@pytest.mark.parametrize('kind',['single','multicam'])
def test_save_reload_select_and_submit_template(browser,width,kind):
    context,page,calls,errors=setup(browser,width)
    saved=[]; submitted=[]; uploads=[]
    template={'id':'e'*32,'name':'L-Nzard DJ MIX V1','version':1,'seconds':15}

    def listing(route):
        assert route.request.headers['x-lnzard-token']=='mobile-csrf'
        route.fulfill(json=saved)

    def save(route):
        req=route.request
        assert req.method=='POST' and req.headers['x-lnzard-token']=='mobile-csrf'
        assert req.post_data_json=={'name':template['name']}
        saved.append(template)
        route.fulfill(status=201,json=template)

    def single(route):
        assert route.request.method=='POST'
        assert route.request.url.endswith('&template_id='+'e'*32)
        submitted.append('single');route.fulfill(json={'id':'b'*32})

    def upload(route):
        uploads.append(1);route.fulfill(status=201,json={'upload_id':str(len(uploads))*32})

    def multi(route):
        assert route.request.post_data_json=={'upload_ids':['1'*32,'2'*32,'3'*32], 'simultaneous':True,'smart_reuse':True,'template_id':'e'*32}
        submitted.append('multicam');route.fulfill(json={'id':'b'*32})

    page.route('**/mobile/api/templates',listing)
    page.route('**/mobile/api/jobs/'+'a'*32+'/templates',save)
    page.route('**/mobile/api/uploads/*/jobs?*template_id=*',single)
    page.route('**/mobile/api/multicam',multi)
    if kind=='multicam': page.route('**/mobile/api/uploads',upload)
    try:
        page.locator('.studio-nav').get_by_role('link',name='作った動画',exact=True).click()
        page.get_by_text('この編集をテンプレート保存',exact=True).click()
        page.get_by_label('テンプレート名',exact=True).fill(template['name'])
        page.get_by_role('button',name='新しい版として保存',exact=True).click()
        expect(page.locator('#jobs')).to_contain_text('v1 を保存しました')
        assert len(saved)==1
        page.reload()
        page.locator('#workspace').wait_for(state='visible')
        page.locator('.studio-nav').get_by_role('link',name='編集する',exact=True).click()
        page.get_by_role('button',name='いつもの編集で作る',exact=False).click()
        expect(page.locator('#template-select option')).to_have_count(2)
        page.get_by_label('使うテンプレート（1本・3本編集）').select_option('e'*32)
        expect(page.locator('#template-description')).to_contain_text('v1・15秒')
        expect(page.locator('#template-description')).to_contain_text('未対応')
        page.get_by_role('button',name='新しい編集を作る',exact=True).click()
        expect(page.locator('#template-select')).to_have_value('')
        page.get_by_label('使うテンプレート（1本・3本編集）').select_option('e'*32)
        file={'name':'cam.mp4','mimeType':'video/mp4','buffer':b'offline mock'}
        if kind=='single':
            page.locator('#file').set_input_files(file)
            page.get_by_role('button',name='この動画を送る',exact=True).click()
            page.get_by_role('button',name='この動画で編集をはじめる',exact=True).click()
        else:
            page.get_by_role('button',name='3本で作る',exact=False).click()
            for i in range(1,4): page.locator(f'#cam{i}').set_input_files(file)
            page.locator('#simultaneous').check()
            page.get_by_role('button',name='AIで動画を作る',exact=True).click()
        expect(page.locator('[data-view=projects]')).to_be_visible()
        assert submitted==[kind]
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        assert not errors
    finally: context.close()
