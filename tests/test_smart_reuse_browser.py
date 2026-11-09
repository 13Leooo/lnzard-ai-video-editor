import re

import pytest
from playwright.sync_api import expect

from test_mobile_simple_browser import browser, setup


@pytest.mark.parametrize('width',[360,412])
@pytest.mark.parametrize('kind',['single','multicam'])
def test_choose_saved_material_template_and_no_upload(browser,width,kind):
    context,page,calls,errors=setup(browser,width)
    sent=[]
    material='f'*32
    def listing(route):
        assert route.request.headers['x-lnzard-token']=='mobile-csrf'
        route.fulfill(json=[{'id':material,'kind':kind,'name':'保存したDJ動画','used_seconds':15,'used_ranges':[[0,15]]}])
    def templates(route):
        route.fulfill(json=[{'id':'e'*32,'name':'DJ MIX','version':2,'seconds':15}])
    def submit(route):
        data=route.request.post_data_json
        assert data['material_id']==material and data['template_id']=='e'*32
        assert data['simultaneous']==(kind=='multicam')
        assert re.fullmatch('[a-f0-9]{32}',data['request_id'])
        assert route.request.headers['x-lnzard-token']=='mobile-csrf'
        sent.append(data)
        route.fulfill(json={'id':'b'*32})
    page.route('**/mobile/api/materials',listing)
    page.route('**/mobile/api/templates',templates)
    page.route('**/mobile/api/reuse',submit)
    try:
        page.locator('.studio-nav').get_by_role('link',name='編集する',exact=True).click()
        if kind=='multicam': page.get_by_role('button',name='3本で作る',exact=False).click()
        page.get_by_label('使う素材',exact=True).select_option('saved')
        expect(page.locator('#reuse-panel')).to_be_visible()
        page.get_by_label('使いたい動画素材',exact=True).select_option(material)
        if kind=='multicam':
            expect(page.locator('#saved-start')).to_be_disabled()
            page.locator('#saved-simultaneous').check()
        else:
            expect(page.locator('#material-note')).to_contain_text('使用済み 15.0秒')
        page.get_by_role('button',name='保存したテンプレートを読み込む').click()
        expect(page.locator('#template-select option')).to_have_count(2)
        page.locator('#template-select').select_option('e'*32)
        page.once('dialog',lambda dialog:dialog.dismiss())
        page.locator('#saved-start').click()
        assert not sent
        page.once('dialog',lambda dialog:dialog.accept())
        page.locator('#saved-start').evaluate('(b)=>{b.click();b.click()}')
        expect(page.locator('[data-view=projects]')).to_be_visible()
        assert len(sent)==1
        assert not any(method=='POST' and '/uploads' in path for method,path in calls)
        page.locator('.studio-nav').get_by_role('link',name='編集する',exact=True).click()
        expect(page.locator('#saved-start')).to_be_disabled()
        page.get_by_label('使う素材',exact=True).select_option('new')
        expect(page.locator('#reuse-panel')).to_be_hidden()
        expect(page.locator('#multicam-panel' if kind=='multicam' else '#upload-panel')).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
        assert not errors
    finally: context.close()
