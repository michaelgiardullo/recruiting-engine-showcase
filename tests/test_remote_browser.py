"""No LinkedIn access; synthetic tests for the server-only download workflow."""
import base64
from datetime import datetime
import shutil

import pytest
from recruiting.remote_browser import (
    export_filename, require_profile, RemoteBrowserError, linkedin_pdf_download)


def test_dated_names():
    now = datetime(2026, 12, 12)
    assert export_filename('Taro Yamada', now) == '2026-12-12-taro_yamada.pdf'
    assert export_filename('山田 太郎', now) == '2026-12-12-山田_太郎.pdf'
    assert export_filename('../', now) == '2026-12-12-candidate.pdf'


def test_reject_other_sites():
    assert require_profile('https://www.linkedin.com/in/taro/')
    for url in ('https://evil.example/in/taro/', 'http://127.0.0.1',
                'https://www.linkedin.com/company/other'):
        with pytest.raises(RemoteBrowserError):
            require_profile(url)


@pytest.mark.skipif(not (shutil.which('chromium') or shutil.which('google-chrome')),
                    reason='Local Chromium binary unavailable')
def test_synthetic_download(tmp_path):
    from playwright.sync_api import sync_playwright
    data = b'%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n%%EOF'
    b64 = base64.b64encode(data).decode()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=['--no-sandbox'],
               executable_path=shutil.which('chromium') or shutil.which('google-chrome'))
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        page.set_content(
            '<button aria-label="More" onclick="document.querySelector('
            '\'#option\').hidden=false">More</button>'
            '<div id="option" hidden role="menuitem"><a href="data:application/pdf;base64,'
            + b64 + '" download="profile.pdf">Save to PDF</a></div>')
        target = tmp_path / 'profile.pdf'
        assert linkedin_pdf_download(page, target) == data
        assert not target.exists()
        context.close()
        browser.close()


def test_remote_viewer_script_parses():
    import subprocess
    from pathlib import Path
    node = shutil.which('node')
    if node:
        subprocess.run([node, '--check',
            str(Path(__file__).resolve().parents[1] / 'static' / 'remote_browser.js')],
            check=True, capture_output=True, text=True)


def test_server_export_preserves_dated_filename(tmp_path, monkeypatch):
    from recruiting import store
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'recruiting.sqlite3'))
    jid = store.save_job({'role': {'title': 'Test job'}})
    payload = {'candidate': {'name': 'Taro Yamada', 'profile_text': 'Experience'}}
    name = '2026-12-12-taro_yamada.pdf'
    first = store.save_candidate(jid, 'candidate-1', payload, pdf_bytes=b'%PDF-1',
                                  preferred_pdf_filename=name)
    second = store.save_candidate(jid, 'candidate-2', payload, pdf_bytes=b'%PDF-2',
                                   preferred_pdf_filename=name)
    assert first['pdf_filename'] == name
    assert second['pdf_filename'] == '2026-12-12-taro_yamada-2.pdf'
    updated = store.save_candidate(jid, 'candidate-1', payload, pdf_bytes=b'%PDF-3',
                                   preferred_pdf_filename='2026-12-13-taro_yamada.pdf')
    assert updated['pdf_filename'] == name

def test_remote_page_keys_and_viewport_clicks():
    from recruiting.remote_browser import RemoteBrowser
    events = []
    class Mouse:
        def click(self, x, y): events.append(('click',x,y))
        def wheel(self, x, y): events.append(('wheel',x,y))
    class Keyboard:
        def press(self, key): events.append(('key',key))
        def insert_text(self, value): events.append(('type',value))
    class Page:
        url = 'https://www.linkedin.com/in/fixture/'
        mouse = Mouse()
        keyboard = Keyboard()
    instance = RemoteBrowser.__new__(RemoteBrowser)
    instance._active = lambda jid, sid: Page()
    assert instance._interact('job','session','key',{'key':'PageDown'})
    assert instance._interact('job','session','key',{'key':'PageUp'})
    assert instance._interact('job','session','click',{'x':650,'y':850})
    assert events == [('key','PageDown'),('key','PageUp'),('click',650,850)]
    with pytest.raises(RemoteBrowserError):
        instance._interact('job','session','click',{'x':1300,'y':850})
