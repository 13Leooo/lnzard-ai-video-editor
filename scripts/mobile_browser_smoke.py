"""Optional real Chromium smoke; only disposable local media/DBs are used.

Install playwright in the active virtualenv, then install its Chromium or set
LNZARD_TEST_CHROMIUM=/usr/bin/chromium. Run from the checkout root.
"""
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
import uvicorn

from lnzard.dashboard import create_app
from lnzard.mobile import MobileOptions
from lnzard.pipeline_config import PipelineConfig


def main():
    with tempfile.TemporaryDirectory(prefix='lnzard-browser-') as root:
        root = Path(root)
        drive = root / 'drive'
        for name in ('INBOX', 'MUSIC', 'OUTPUT', 'FAILED'):
            (drive / name).mkdir(parents=True)
        source = root / 'Galaxy.mp4'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=64x36:r=30:d=20',
                        '-c:v','mpeg4','-threads','2',str(source)],check=True)
        token = secrets.token_urlsafe(48)
        cfg = PipelineConfig(drive,root/'local',stable_seconds=.1,scan_interval=.1,min_free_gb=0,seconds=15)
        app = create_app(cfg,mobile_options=MobileOptions(token))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,access_log=False,log_level='warning',proxy_headers=False))
        thread=threading.Thread(target=server.run,daemon=True)
        thread.start()
        try:
            deadline=time.monotonic()+15
            while not server.started:
                if not thread.is_alive() or time.monotonic()>deadline:
                    raise RuntimeError('Test server did not start')
                time.sleep(.05)
            with sync_playwright() as p:
                kwargs={'headless':True}
                if os.environ.get('LNZARD_TEST_CHROMIUM'):
                    kwargs['executable_path']=os.environ['LNZARD_TEST_CHROMIUM']
                browser=p.chromium.launch(**kwargs)
                try:
                    context=browser.new_context(viewport={'width':360,'height':800},device_scale_factor=3,is_mobile=True,has_touch=True,
                                                user_agent='Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36',accept_downloads=True)
                    page=context.new_page()
                    errors=[]
                    page.on('pageerror',lambda error: errors.append(str(error)))
                    base=f'http://127.0.0.1:{port}'
                    page.goto(base+'/mobile')
                    page.locator('#login').wait_for(state='visible')
                    assert page.request.get(base+'/mobile/api/jobs').status==401
                    page.locator('#token').fill(token)
                    page.get_by_role('button',name='接続する').click()
                    page.locator('#workspace').wait_for(state='visible')
                    assert page.locator('#token').input_value()==''
                    page.locator('#file').set_input_files(source)
                    page.get_by_role('button',name='素材をアップロード',exact=True).click()
                    page.locator('#start').wait_for(state='visible',timeout=30000)
                    page.locator('#start').click()
                    page.get_by_role('link',name='MP4をダウンロード').wait_for(state='visible',timeout=120000)
                    assert page.locator('video').count()==1
                    page.locator('video').evaluate('(video) => video.play()')
                    page.wait_for_function('document.querySelector("video").currentTime > 0 && document.querySelector("video").readyState >= 2',timeout=30000)
                    page.locator('video').evaluate('(video) => video.pause()')
                    with page.expect_download() as download:
                        page.get_by_role('link',name='MP4をダウンロード').click()
                    item=download.value
                    assert item.failure() is None
                    assert Path(item.path()).stat().st_size>0
                    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    assert page.evaluate('localStorage.length === 0 && sessionStorage.length === 0')
                    page.wait_for_function("navigator.serviceWorker.controller !== null",timeout=15000)
                    assert len(page.evaluate('caches.keys()'))==0
                    for width in (360,412):
                        page.set_viewport_size({'width':width,'height':915})
                        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                    screenshot=os.environ.get('LNZARD_TEST_SCREENSHOT')
                    if screenshot:
                        page.screenshot(path=screenshot,full_page=True)
                    page.get_by_role('button',name='ログアウト').click()
                    page.locator('#login').wait_for(state='visible')
                    assert page.request.get(base+'/mobile/api/jobs').status==401
                    assert not errors,errors
                    assert source.is_file()
                    print('PASS: Chromium Android 360/412px, login, upload, worker render/XML, video playback, download, service worker (no caches), logout; no JS errors/overflow')
                finally:
                    browser.close()
        finally:
            server.should_exit=True
            thread.join(timeout=30)
            if thread.is_alive():
                raise RuntimeError('Test server failed to stop')


if __name__=='__main__':
    main()
