"""Existing analyzer UI at phone widths; all network requests are intercepted."""
from pathlib import Path
import shutil
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'src/lnzard/web'


@pytest.mark.parametrize('width', [360, 412])
def test_existing_local_analyzer_compare_and_style_on_phone(width):
    report = {
        'source': {'duration_seconds': 15, 'width': 1080, 'height': 1920, 'source_fps': 30},
        'video': {'cuts_seconds': [3, 6], 'average_cut_seconds': 5, 'min_cut_seconds': 3,
                  'max_cut_seconds': 9, 'opening_cuts_seconds': [3]},
        'audio': {'bpm': None, 'status': 'missing'},
        'music_cut_relation': {'beat_match_ratio': None},
        'text': {'method': 'unknown', 'annotations': [], 'in_opening': None},
        'metadata': {'views': None, 'likes': None},
        'confidence': {'level': 'low'}, 'warnings': ['観測された特徴です。'],
    }
    calls = []
    state = {'analyzed': False}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which('chromium'), headless=True,
                                     args=['--disable-background-networking', '--disable-sync'])
        context = browser.new_context(viewport={'width': width, 'height': 900},
                                      service_workers='block', accept_downloads=False)
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))

        def handle(route):
            req = route.request
            url = urlsplit(req.url)
            assert url.netloc == 'studio.invalid'
            path = url.path
            calls.append((req.method, path))
            if path == '/api/session':
                return route.fulfill(json={'csrf_token': 'mock-csrf'})
            if path == '/api/viral':
                rows = [{'id': 'report1', 'status': 'completed', 'source': '/references/ref.mp4', 'error': None}] if state['analyzed'] else []
                return route.fulfill(json={'files': ['ref.mp4'], 'reference_folder': '/references', 'reports': rows})
            if req.method == 'POST':
                assert req.headers['x-lnzard-token'] == 'mock-csrf'
                if path == '/api/viral/analyze':
                    assert req.post_data_json['filename'] == 'ref.mp4'
                    state['analyzed'] = True
                    return route.fulfill(json={'id': 'report1', 'report': report})
                assert req.post_data_json == {'ids': ['report1']}
                if path == '/api/viral/compare':
                    return route.fulfill(json={'rows': [], 'sample_count': 1, 'confidence': 'low', 'caveats': ['因果は不明です。']})
                if path == '/api/viral/style':
                    return route.fulfill(json={'schema_version': 'lnzard.editing-style.v1', 'supported': {'seconds': 15}})
                raise AssertionError(path)
            name = 'viral.html' if path == '/mobile/viral' else path.removeprefix('/static/')
            assert name in ('viral.html', 'viral.js', 'viral.css', 'style.css')
            mime = {'html': 'text/html; charset=utf-8', 'js': 'text/javascript; charset=utf-8', 'css': 'text/css'}
            route.fulfill(body=(WEB / name).read_bytes(), content_type=mime[name.rsplit('.', 1)[1]])

        page.route('**/*', handle)
        try:
            page.goto('https://studio.invalid/mobile/viral')
            expect(page.locator('#filename')).to_have_value('ref.mp4')
            expect(page.get_by_text('スマホからの参考動画アップロードは未対応です。', exact=False)).to_be_visible()
            assert not any(method == 'POST' for method, _ in calls)
            page.get_by_role('button', name='解析開始', exact=True).click()
            expect(page.locator('#summary')).to_contain_text('人気の原因は断定しません')
            page.locator('#reports input').check()
            page.get_by_role('button', name='選択した動画を比較').click()
            expect(page.locator('#summary')).to_contain_text('比較対象 1本')
            with page.expect_download() as download:
                page.get_by_role('button', name='編集スタイルを保存').click()
            assert download.value.suggested_filename == 'editing_style.json'
            expect(page.locator('#message')).to_contain_text('適用はCLIで明示指定')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert len([path for method, path in calls if method == 'POST']) == 3
            assert not errors
        finally:
            context.close()
            browser.close()
