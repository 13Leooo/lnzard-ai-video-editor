"""All browser requests intercepted; no HTTP server or remote access."""
from pathlib import Path
import shutil
from urllib.parse import urlsplit
import pytest
from playwright.sync_api import sync_playwright, expect

WEB=Path(__file__).resolve().parents[1]/'src/lnzard/web/mobile'


@pytest.mark.parametrize('width',[360,412,768,1440])
def test_three_camera_explicit_selection_upload_and_outputs(width):
    with sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=shutil.which('chromium'),headless=True,
                                  args=['--disable-background-networking','--disable-sync'])
        context=browser.new_context(viewport={'width':width,'height':900},service_workers='block',accept_downloads=False)
        page=context.new_page(); calls=[]; errors=[]; state={'group':False,'uploads':0}
        page.on('pageerror',lambda error:errors.append(str(error)))
        def handle(route):
            req=route.request; url=urlsplit(req.url); assert url.netloc=='studio.invalid'
            path=url.path; calls.append((req.method,path))
            if path.startswith('/mobile/api/'):
                if path=='/mobile/api/session': return route.fulfill(json={'csrf_token':'test-csrf','max_upload_bytes':1000000})
                assert req.headers.get('x-lnzard-token')=='test-csrf'
                if path=='/mobile/api/status': return route.fulfill(json={'worker_alive':True,'last_error':None})
                if path=='/mobile/api/jobs':
                    jobs=[{'id':'f'*32,'kind':'multicam','status':'completed','stage':'completed','error':None,'created_at':'2026-11-09'}] if state['group'] else []
                    return route.fulfill(json=jobs)
                if path=='/mobile/api/uploads':
                    state['uploads']+=1
                    return route.fulfill(status=201,json={'upload_id':str(state['uploads'])*32})
                if path=='/mobile/api/multicam':
                    assert req.post_data_json=={'upload_ids':['1'*32,'2'*32,'3'*32],'simultaneous':True,'smart_reuse':True}
                    state['group']=True
                    return route.fulfill(json={'id':'f'*32})
                if path.endswith('/sync'):
                    return route.fulfill(json={'cameras':[{'id':'camera-2','offset_seconds':2.0,'confidence':.98,'competing_score':.10,'quantization_error_ms':0.0}],
                                              'warnings':['音声同期は推定です。'],'analysis_limit_seconds':600})
                raise AssertionError(path)
            name='index.html' if path=='/mobile/' else path.removeprefix('/mobile/')
            assert name in ('index.html','app.js','client.js','style.css','manifest.webmanifest','icon-192.png','icon-512.png')
            mime={'html':'text/html; charset=utf-8','js':'text/javascript; charset=utf-8','css':'text/css','webmanifest':'application/manifest+json','png':'image/png'}
            route.fulfill(body=(WEB/name).read_bytes(),content_type=mime[name.rsplit('.',1)[1]])
        page.route('**/*',handle)
        try:
            page.goto('https://studio.invalid/mobile/')
            page.locator('#workspace').wait_for(state='visible')
            page.locator('.studio-nav').get_by_role('link',name='編集する',exact=True).click()
            page.get_by_role('button',name='3本で作る',exact=False).click()
            panel=page.locator('#multicam-panel'); expect(panel).to_be_visible()
            expect(panel).to_contain_text('別撮り')
            submit=page.get_by_role('button',name='AIで動画を作る',exact=True)
            for i,name in enumerate(['CAM 1：正面','CAM 2：手元','CAM 3：斜め横'],1):
                page.get_by_label(name,exact=True).set_input_files({'name':f'cam{i}.mp4','mimeType':'video/mp4','buffer':f'fixture {i}'.encode()})
            expect(submit).to_be_disabled()
            assert state['uploads']==0
            page.locator('#simultaneous').check()
            expect(submit).to_be_enabled()
            submit.evaluate('(el)=>{el.click();el.click()}')
            page.locator('[data-view=projects]').wait_for(state='visible')
            assert state['uploads']==3
            assert sum(path=='/mobile/api/multicam' for _,path in calls)==1
            assert not any(path.endswith('/jobs') and method=='POST' for method,path in calls)
            expect(page.get_by_role('link',name='スマホに保存（MP4）',exact=True)).to_have_attribute('href','/mobile/api/jobs/'+'f'*32+'/download')
            expect(page.get_by_role('link',name='Premiere Pro用XMLを保存',exact=True)).to_have_attribute('href','/mobile/api/jobs/'+'f'*32+'/xml')
            page.get_by_role('button',name='同期の推定結果を確認',exact=True).click()
            expect(page.locator('#jobs')).to_contain_text('相関 0.980')
            expect(page.locator('#jobs')).to_contain_text('音声同期は推定')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            assert not errors
        finally:
            context.close(); browser.close()
