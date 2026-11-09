"""Cloud Chromium + intercepted in-memory responses; no HTTP server is started."""
from pathlib import Path
import shutil
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
import pytest

WEB = Path(__file__).resolve().parents[1] / 'src/lnzard/web/mobile'
ORIGIN = 'https://studio.invalid'


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which('chromium'), headless=True,
                                     args=['--disable-background-networking', '--disable-component-update', '--disable-sync'])
        yield browser
        browser.close()


def setup(browser, width):
    context = browser.new_context(viewport={'width': width, 'height': 900}, service_workers='block', accept_downloads=False)
    page = context.new_page()
    calls, errors = [], []
    state = {'logged_in': False}
    jobs = [{'id': 'a' * 32, 'status': 'completed', 'stage': 'completed', 'error': None, 'created_at': '2026-11-09T00:00:00Z'}]
    page.on('pageerror', lambda error: errors.append(str(error)))
    def handle(route):
        request = route.request
        url = urlsplit(request.url)
        calls.append((request.method, url.path))
        assert url.netloc == 'studio.invalid', 'No external requests allowed'
        path = url.path
        if path.startswith('/mobile/api/') or path.startswith('/api/'):
            if path == '/mobile/api/session':
                return route.fulfill(status=200 if state['logged_in'] else 401, json={'csrf_token': 'mobile-csrf', 'max_upload_bytes': 1024 * 1024})
            if path == '/mobile/api/login':
                assert request.headers['x-lnzard-login'] == '1'
                state['logged_in'] = True
                return route.fulfill(json={'csrf_token': 'mobile-csrf', 'max_upload_bytes': 1024 * 1024})
            if path == '/mobile/api/status': return route.fulfill(json={'worker_alive': True, 'last_error': None})
            if path == '/mobile/api/jobs': return route.fulfill(json=jobs)
            if path == '/mobile/api/materials':
                return route.fulfill(json=[{'id':'a'*32,'kind':'single','name':'保存したDJ動画','used_seconds':15,'used_ranges':[[0,15]]}])
            if path == '/mobile/api/reuse':
                assert request.headers['x-lnzard-token'] == 'mobile-csrf'
                assert request.post_data_json['material_id'] == 'a'*32
                return route.fulfill(json={'id':'c'*32})
            if path == '/mobile/api/templates':
                assert request.headers['x-lnzard-token'] == 'mobile-csrf'
                return route.fulfill(json=[])
            if path == '/mobile/api/uploads':
                assert request.headers['x-lnzard-token'] == 'mobile-csrf'
                return route.fulfill(status=201, json={'upload_id': 'fixture-upload'})
            if path == '/mobile/api/uploads/fixture-upload/jobs':
                assert request.headers['x-lnzard-token'] == 'mobile-csrf'
                return route.fulfill(json={'id': 'b' * 32})
            if path == '/api/session': return route.fulfill(json={'csrf_token': 'legacy-csrf'})
            if path == '/api/jobs/' + 'a' * 32 + '/reedit':
                assert request.headers['x-lnzard-token'] == 'legacy-csrf'
                return route.fulfill(json={'id': 'c' * 32})
            if path == '/mobile/api/logout':
                state['logged_in'] = False
                return route.fulfill(json={'logged_out': True})
            raise AssertionError('Unexpected API: ' + path)
        name = 'index.html' if path == '/mobile/' else path.removeprefix('/mobile/')
        assert name in ('index.html', 'app.js', 'client.js', 'style.css', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png')
        mime = {'html': 'text/html; charset=utf-8', 'js': 'text/javascript; charset=utf-8', 'css': 'text/css', 'json': 'application/json', 'webmanifest': 'application/manifest+json', 'png': 'image/png'}
        route.fulfill(body=(WEB / name).read_bytes(), content_type=mime[name.rsplit('.', 1)[1]])
    page.route('**/*', handle)
    page.goto(ORIGIN + '/mobile/')
    page.get_by_label('接続トークン', exact=True).fill('test-only-' + 'a' * 48)
    page.get_by_role('button', name='接続する', exact=True).click()
    page.locator('#workspace').wait_for(state='visible')
    page.locator('#project-count').filter(has_text='1').wait_for()
    return context, page, calls, errors


@pytest.mark.parametrize('width', [360, 412, 768, 1440])
def test_simple_routes_upload_and_no_unsupported_api(browser, width):
    context, page, calls, errors = setup(browser, width)
    try:
        home = page.locator('.home-grid')
        assert home.get_by_role('heading').all_text_contents() == ['編集する', 'TikTok動画を分析する', '作った動画を見る']
        home.get_by_role('link', name='TikTok動画を分析する', exact=False).click()
        page.locator('[data-view=analyze]').wait_for(state='visible')
        assert '準備中' in page.locator('[data-view=analyze]').inner_text()
        page.get_by_role('link', name='動画編集へ戻る', exact=True).click()
        assert page.get_by_role('button', name='3本で作る', exact=False).is_enabled()
        page.get_by_role('button', name='いつもの編集で作る', exact=False).click()
        assert '保存済み' in page.locator('#mode-note').inner_text()
        page.locator('#file').set_input_files({'name': 'clip.mp4', 'mimeType': 'video/mp4', 'buffer': b'local mocked video'})
        page.get_by_role('button', name='この動画を送る', exact=True).click()
        page.locator('#start').wait_for(state='visible')
        assert not any(path.endswith('/jobs') and method == 'POST' for method, path in calls)
        # Navigation preserves the selected file and does not restart an upload.
        page.locator('.studio-nav').get_by_role('link', name='ホーム', exact=True).click()
        page.locator('.studio-nav').get_by_role('link', name='編集する', exact=True).click()
        assert 'clip.mp4' in page.locator('#selected').inner_text()
        page.locator('#start').evaluate('(button) => { button.click(); button.click(); }')
        page.locator('[data-view=projects]').wait_for(state='visible')
        assert sum(path == '/mobile/api/uploads/fixture-upload/jobs' for _, path in calls) == 1
        assert page.get_by_role('link', name='スマホに保存（MP4）', exact=True).get_attribute('href').endswith('/download')
        assert page.locator('video').get_attribute('preload') == 'none'
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        assert all('viral' not in path and 'multicam' not in path and 'tiktok' not in path and 'settings' not in path for _, path in calls)
        assert not errors
    finally:
        context.close()


def test_reuse_explicit_confirmation_and_logout(browser):
    context, page, calls, errors = setup(browser, 360)
    try:
        page.locator('.studio-nav').get_by_role('link', name='編集する', exact=True).click()
        page.get_by_role('button', name='前に送った動画を使う', exact=False).click()
        page.get_by_label('使いたい動画素材',exact=True).select_option('a'*32)
        button = page.get_by_role('button', name='この素材で編集する', exact=True)
        page.once('dialog', lambda dialog: dialog.dismiss())
        button.click()
        assert not any(path.endswith('/reuse') for _, path in calls)
        page.once('dialog', lambda dialog: dialog.accept())
        button.click()
        page.locator('[data-view=projects]').wait_for(state='visible')
        assert sum(path.endswith('/reuse') for _, path in calls) == 1
        page.locator('.studio-nav').get_by_role('link', name='編集する', exact=True).click()
        assert button.is_disabled()
        page.get_by_role('button', name='ログアウト', exact=True).click()
        page.locator('#login').wait_for(state='visible')
        assert page.locator('#workspace').is_hidden() and page.locator('#jobs').inner_text() == ''
        assert not errors
    finally:
        context.close()
