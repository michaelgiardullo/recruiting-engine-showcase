"""Read-only guest access. Never opens the account browser or its profile directory."""
from base64 import b64encode
from contextlib import ExitStack
import re
from urllib.parse import urlsplit

from .connections import profile_link
from .profile_sections import has_work_history
from .remote_browser import capture_profile_text, RemoteBrowserError, IncompleteProfile


class AccessStop(RemoteBrowserError):
    """End the run on a verification, traffic limit or site warning."""
    view = ''


_LOGIN = re.compile(r'\b(sign in|join linkedin|log in|sign up)\b|ログイン|新規登録', re.I)
_CLOSE = re.compile(r'^(?:close(?: dialog| modal)?|dismiss(?: dialog)?|閉じる|×|✕)$', re.I)
_WARNING = re.compile(
    r'unusual activity|security verification|verify (?:your identity|you are human)|'
    r'quick security check|too many requests|automated activity|access (?:denied|restricted)|'
    r'セキュリティチェック|通常とは異なるアクティビティ|本人確認が必要', re.I)
_DIALOG = 'dialog:visible, [role="dialog"]:visible, [aria-modal="true"]:visible, .modal__overlay:visible'
_HTTP_STOP = {
    403: 'The site refused access (HTTP 403).',
    429: 'The site reported too many requests (HTTP 429).',
    999: 'The site returned HTTP 999. The reason is unknown.',
}


def _check_response(response):
    if response is None:
        raise RemoteBrowserError('The browser returned no response. Access could not be confirmed.')
    if response.status in _HTTP_STOP:
        raise AccessStop(_HTTP_STOP[response.status])
    if response.status >= 500:
        raise RemoteBrowserError(f'Public site unavailable (HTTP {response.status}). No profile was saved.')


def _inspect(page, url):
    path = urlsplit(page.url).path.lower()
    if path.startswith(('/checkpoint', '/challenge', '/uas/consumer-email-challenge')):
        raise AccessStop('The site redirected the browser to a verification page.')
    if path.startswith(('/login', '/signup', '/authwall', '/uas/login', '/start/join')):
        return 'Sign-in page'
    if profile_link(page.url) != url:
        return 'Different destination'
    if page.locator('iframe[src*="captcha" i]:visible, iframe[title*="captcha" i]:visible').count():
        raise AccessStop('The browser found a visible CAPTCHA.')
    # Professional descriptions can discuss security and access control.
    # Prefer actual notices and headings over matching a phrase in a bio.
    notices = page.locator('[role="alert"]:visible, [role="alertdialog"]:visible, '
                           'h1:visible, [role="heading"][aria-level="1"]:visible, ' + _DIALOG)
    warning = _WARNING.search('\n'.join(notices.all_inner_texts()))
    if not warning:
        text = page.locator('body').inner_text(timeout=3000)[:4000]
        profile = page.locator('main h1:visible, [role="main"] [aria-level="1"]:visible').count()
        if profile:
            lines = (line.strip() for line in text.splitlines())
            text = '\n'.join(line for line in lines if _WARNING.match(line) or re.search(
                r'multiple instances of unusual activity|unusual activity (?:has been |was )?detected|'
                r'(?:please|must|need to) verify your identity|we.ve detected unusual activity', line, re.I))
        warning = _WARNING.search(text)
    if warning:
        raise AccessStop(f'The page displayed possible warning text “{warning.group(0)}”.')
    return ''


def _snapshot(page):
    return b64encode(page.screenshot(type='jpeg', quality=68, timeout=5000)).decode('ascii')


def inspect_public_page(page, name, url, *, preview=False):
    """Only use a site's visible dismiss action. Never submit, remove or cover a wall."""
    evidence = {'dismissed': False}
    if preview:
        evidence['first_view'] = _snapshot(page)
    def limited(reason):
        return dict(status='restricted', reason=reason, **evidence)
    reason = _inspect(page, url)
    if reason:
        return limited(reason)
    # Give optional, asynchronously rendered prompts a chance to appear.
    dialogs = page.locator(_DIALOG)
    if not dialogs.count():
        page.wait_for_timeout(1500)
    reason = _inspect(page, url)
    if reason:
        return limited(reason)
    if dialogs.count():
        dialog = dialogs.first
        if preview:
            evidence['first_view'] = _snapshot(page)
        close = dialog.get_by_role('button', name=_CLOSE)
        if close.count() != 1:
            return limited('No single dismiss button')
        button = close.first
        # innerText can concatenate adjacent controls, e.g. "Sign inClose".
        prompt = dialog.inner_text()
        label = button.inner_text().strip()
        if label:
            prompt = prompt.replace(label, ' ')
        if not _LOGIN.search(prompt):
            return limited('Prompt requires interaction')
        if button.evaluate("b => !!b.closest('a') || (b.form && b.type === 'submit')"):
            return limited('Sign-in required')
        button.click(timeout=3000)
        dialog.wait_for(state='hidden', timeout=3000)
        evidence['dismissed'] = True
        if preview:
            evidence['after_view'] = _snapshot(page)
    reason = _inspect(page, url)
    if reason or dialogs.count() or page.locator('input[type="password"]:visible').count():
        return limited(reason or 'Sign-in or another prompt remains')
    try:
        result = capture_profile_text(page, url, name, connection=True)
    except RemoteBrowserError as exc:
        reason = _inspect(page, url)
        if reason or dialogs.count() or page.locator('input[type="password"]:visible').count():
            return limited(reason or 'Sign-in or another prompt remains')
        if not page.locator('main h1:visible, main [role="heading"]:visible').count():
            return limited('No public profile heading')
        if isinstance(exc, IncompleteProfile):
            return limited(str(exc))
        raise
    reason = _inspect(page, url)
    if reason or dialogs.count() or page.locator('input[type="password"]:visible').count():
        return limited(reason or 'Sign-in or another prompt remains')
    if not has_work_history(result['text']):
        return limited('No readable Experience section')
    if result.get('totals', {}).get('Experience'):
        return limited('Additional Experience entries are outside the visible page')
    return dict(status='complete', **result, **evidence)


class PublicReader(ExitStack):
    """One empty, temporary context per run, reused across the run, closed on exit."""
    context = None

    def _start(self):
        from playwright.sync_api import sync_playwright
        pw = self.enter_context(sync_playwright())
        browser = pw.chromium.launch(headless=True)
        self.callback(browser.close)
        ctx = browser.new_context(accept_downloads=False, service_workers='block',
                                  viewport={'width':1280, 'height':900})
        self.callback(ctx.close)
        self.context = ctx

    def read(self, name, link, *, preview=False):
        url = profile_link(link)
        if not url or not name.strip():
            raise RemoteBrowserError('A valid profile URL and name are required.')
        if self.context is None:
            try:
                self._start()
            except Exception as exc:
                raise RemoteBrowserError('Public browser unavailable. Check the Playwright Chromium installation.') from exc
        try:
            page = self.context.new_page()
            try:
                page.set_default_timeout(5000)
                page.on('popup', lambda popup: popup.close())
                response = page.goto(url, wait_until='domcontentloaded', timeout=30000)
                _check_response(response)
                if response.status >= 400:
                    return dict(status='restricted', reason='Page unavailable',
                                **({'first_view':_snapshot(page)} if preview else {}))
                return inspect_public_page(page, name, url, preview=preview)
            except AccessStop as exc:
                # Only the stopped viewport, in memory. Never navigate for diagnostics.
                try:
                    host = urlsplit(page.url).hostname or ''
                    if host == 'linkedin.com' or host.endswith('.linkedin.com'):
                        exc.view = _snapshot(page)
                except Exception:
                    pass  # Screenshot failure must never change the stop reason.
                raise
            finally:
                try:
                    page.close()
                except Exception:
                    pass  # The context closes on exit even if the tab is gone.
        except RemoteBrowserError:
            raise
        except Exception as exc:
            raise RemoteBrowserError('Public page could not be checked. No profile was saved.') from exc
