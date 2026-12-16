"""Google OAuth popup window handling in an actual local browser.

No external network activity or real LinkedIn/Google accounts required.
"""
import shutil

import pytest

from recruiting.remote_browser import RemoteBrowser, RemoteBrowserError

CHROMIUM = shutil.which('chromium') or shutil.which('google-chrome')
BRAVE = shutil.which('brave-browser') or shutil.which('brave-browser-stable')


@pytest.mark.parametrize('executable', [
    pytest.param(CHROMIUM, id='Chromium',
                 marks=pytest.mark.skipif(not CHROMIUM, reason='Chromium unavailable')),
    pytest.param(BRAVE, id='Brave',
                 marks=pytest.mark.skipif(not BRAVE, reason='Brave unavailable')),
])
def test_click_google_opens_popup_and_switches_back_to_linkedin(executable):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, executable_path=executable, args=['--no-sandbox'])
        try:
            context = browser.new_context(viewport={'width': 1280, 'height': 900})
            main = context.new_page()
            rb = RemoteBrowser.__new__(RemoteBrowser)
            rb._page = main
            rb._popups = []
            rb._focused = None
            rb._sid = 'a' * 32
            rb._job = 'job'
            rb._url = 'https://www.linkedin.com/in/fixture/'
            rb._pdf = None

            main.on('popup', rb._register_popup)
            main.set_content('''<!doctype html><html><body>
              <button id="google" style="position:absolute;top:40px;left:25px;
                height:48px;width:230px"
                onclick="window.open('about:blank','oauth-popup')">
                Continue with Google</button>
              </body></html>''')
            assert rb._active('job', rb._sid) is main
            result = rb._interact('job', rb._sid, 'click', {'x':120,'y':65})
            assert result['active_tab'] == 'popup'
            assert len(rb._popups) == 1
            popup = rb._active('job', rb._sid)
            assert popup is not main
            popup.set_content('''<!doctype html><body style="margin:0">
                <h1>Google sign-in window</h1>
                <input type="email" id="email" placeholder="Email" style="
                  position:absolute;top:140px;left:100px;width:320px;height:40px">
                <button style="position:absolute;top:210px;left:100px">Continue</button>
                </body>''')
            assert rb._screenshot('job',rb._sid).startswith(b'\xff\xd8')
            typed = rb._interact('job',rb._sid,'click',{'x':180,'y':165})
            assert typed['active_tab']=='popup'
            assert typed['focus']['type']=='email'
            rb._interact('job',rb._sid,'type',{'text':'example@example.invalid'})
            assert popup.locator('#email').input_value()=='example@example.invalid'
            assert rb._interact('job',rb._sid,'switch-tab',{})['active_tab']=='linkedin'
            assert rb._active('job',rb._sid) is main
            assert rb._interact('job',rb._sid,'switch-tab',{})['active_tab']=='popup'
            popup.close()
            assert rb._active('job',rb._sid) is main
            assert rb._screenshot('job',rb._sid).startswith(b'\xff\xd8')
            assert rb._close('job',rb._sid)=={'closed':True}
            assert main.is_closed()
            assert rb._popups == []
            context.close()
        finally:
            browser.close()


def test_screenshot_protocol_error_is_handled_and_retried_once():
    class BrokenPage:
        def __init__(self):
            self.attempts = []
        def screenshot(self, **kwargs):
            self.attempts.append(kwargs)
            raise RuntimeError('Protocol error (Page.captureScreenshot): Unable to capture screenshot')

    page = BrokenPage()
    rb = RemoteBrowser.__new__(RemoteBrowser)
    rb._active = lambda jid,sid:page
    with pytest.raises(RemoteBrowserError, match='could not capture'):
        rb._screenshot('job','session')
    assert len(page.attempts) == 2
    assert page.attempts[0]['animations']=='disabled'
    assert page.attempts[1]['animations']=='allow'
