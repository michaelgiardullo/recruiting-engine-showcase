"""A single shared LinkedIn browser running *on the recruiting server*.

Visitors control a screenshot, not a tab on their own machines. All Playwright
calls are serialized on one worker thread (Playwright contexts aren't thread
safe). A new candidate viewer replaces the previous one. No signed-in cookies
are returned through the API.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4

from . import linkedin_account
from .pdf_profiles import pdf_filename, identity_key
from .profile_layout import pdf_order, has_profile_evidence
from .public_evidence import canonical_profile_url


class RemoteBrowserError(RuntimeError):
    pass


class PdfUnavailable(RemoteBrowserError):
    """The profile menu opened but did not offer a PDF export."""


class IncompleteProfile(RemoteBrowserError):
    """The profile cannot be queued safely. Leave it outstanding."""


class InsufficientProfile(IncompleteProfile):
    '''Verified member page without professional sections after the full loading window.'''


_PROFILE_CAPTURE = Path(__file__).with_name('profile_capture.js').read_text(encoding='utf-8')


# Keep the verified name and its main column together. A hidden heading
# or a name in a recommendation must never identify the current member.
_PROFILE_HEADER = r"""() => {
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible'
        && !el.closest('nav,aside,footer,dialog,article,[hidden],[role="dialog"],[role="article"],' +
                       '[role="navigation"],[role="complementary"],.visually-hidden,.sr-only');
    if ([...document.querySelectorAll('input[name="session_password"], form[action*="/login"] input[type="password"]')]
        .some(el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible'))
        return {login:true};
    for (const main of document.querySelectorAll('main,[role="main"]')) {
        if (!visible(main)) continue;
        const first = selector => [...main.querySelectorAll(selector)].find(el => visible(el) && el.innerText?.trim());
        const name = first('h1,[role="heading"][aria-level="1"]')
            || first('[data-view-name="profile-name"],[data-view-name="profile-top-card"] [itemprop="name"]')
            || first('h2,[role="heading"]');
        if (name) return {main, name};
    }
    return false;
}"""


def _check_profile_location(page, expected_url):
    if canonical_profile_url(page.url) == expected_url:
        return
    path = urlsplit(page.url).path
    if path.startswith(('/login', '/uas/login', '/authwall', '/signup')):
        raise RemoteBrowserError('LinkedIn requested sign-in in the app browser.')
    if path.startswith(('/checkpoint', '/challenge', '/uas/consumer-email-challenge')):
        raise RemoteBrowserError('LinkedIn requested verification in the app browser.')
    raise RemoteBrowserError('The app browser left the selected LinkedIn profile.')


def capture_profile_text(page, expected_url, expected_name, *, connection=False):
    """Read the current profile only. Never open menus, links or the PDF exporter."""
    _check_profile_location(page, expected_url)
    stage = 'find the profile name'
    header = None
    try:
        header = page.wait_for_function(_PROFILE_HEADER, polling=200, timeout=14000)
        _check_profile_location(page, expected_url)
        name = header.evaluate('card => card.login ? null : card.name.innerText')
        if name is None:
            raise RemoteBrowserError('LinkedIn displayed a sign-in form in the app browser.')
        if not identity_key(name) or identity_key(name) != identity_key(expected_name):
            raise IncompleteProfile('The profile heading does not match the selected name.')
        stage = 'read the profile sections'
        snapshot = header.evaluate(_PROFILE_CAPTURE, connection)
    except RemoteBrowserError:
        raise
    except Exception as exc:
        _check_profile_location(page, expected_url)
        if page.is_closed():
            raise RemoteBrowserError('The profile tab closed during the test.') from exc
        raise RemoteBrowserError(f'The app browser could not {stage}.') from exc
    finally:
        if header is not None:
            header.dispose()
    _check_profile_location(page, expected_url)
    if not snapshot:
        raise IncompleteProfile('The page changed, is still loading or has collapsed sections.')
    if canonical_profile_url(snapshot['url']) != expected_url:
        raise RemoteBrowserError('The browser left the selected profile.')
    if identity_key(snapshot['name']) != identity_key(expected_name):
        raise IncompleteProfile('profile name mismatch')
    lines = [' '.join(line.split()) for line in snapshot['text'].splitlines() if line.strip()]
    if connection:
        if snapshot.get('failed'):
            raise RemoteBrowserError('LinkedIn reported a page error. Check the app browser.')
        if not has_profile_evidence(lines, expected_name, snapshot.get('headline',''), snapshot.get('locationText','')):
            if (snapshot.get('settled') and not snapshot.get('totals',{}).get('Experience')
                    and any(identity_key(line) == identity_key(expected_name) for line in lines)):
                raise InsufficientProfile('Insufficient profile text. No title, About or Experience found.')
            raise IncompleteProfile('Could not confirm the profile sections. Review before retrying.')
    if len(lines) < 2 or not any(identity_key(line) != identity_key(expected_name) for line in lines):
        raise IncompleteProfile('empty profile')
    text = pdf_order(lines, expected_url, expected_name)
    headings = set(text.splitlines())
    if (not connection or not snapshot.get('settled')) and headings.intersection({'Activity', 'アクティビティ'}) and not headings.intersection(
            {'Experience', 'Education', 'Skills', 'Top Skills', 'Certifications', 'Languages'}):
        raise IncompleteProfile('Only introductory sections and Activity loaded. Check the lower sections before retrying.')
    return {'text':text, 'details':snapshot['details'], 'totals':snapshot.get('totals', {})}


def export_filename(name, now=None):
    day = (now or datetime.now().astimezone()).strftime('%Y-%m-%d')
    return day + '-' + pdf_filename(name)


def require_profile(url):
    canonical = canonical_profile_url(url)
    if not canonical or urlsplit(canonical).hostname not in ('www.linkedin.com', 'linkedin.com'):
        raise RemoteBrowserError('A verified LinkedIn individual profile URL is required.')
    return canonical


def first_visible(locator):
    try:
        for i in range(min(locator.count(), 12)):
            result = locator.nth(i)
            if result.is_visible():
                return result
    except Exception:
        pass
    return None


def _wait_visible(locator, page, *, timeout_ms):
    """Wait for a freshly loaded profile/menu without assuming DOM readiness."""
    from time import monotonic
    deadline = monotonic() + timeout_ms / 1000
    while monotonic() < deadline:
        result = first_visible(locator)
        if result is not None:
            return result
        page.wait_for_timeout(200)
    return None


def linkedin_pdf_download(page, target=None):
    """Save the site's real PDF, with bounded waits for slow subsequent profiles.

    LinkedIn often renders profile actions AFTER domcontentloaded. Starting an
    export on a second tab too early used to fail until the user reopened it.
    """
    # Read the browser temporary download directly. Never create a user-facing file.
    download = None
    menu_pattern = re.compile(r'Save to PDF|PDFとして保存|PDFに保存|PDFで保存', re.I)
    try:
        try:
            page.wait_for_load_state('domcontentloaded', timeout=8000)
        except Exception:
            pass  # The controls may still be ready during a slow navigation.

        menu_option = page.get_by_text(menu_pattern)
        option = first_visible(menu_option)
        if option is None:
            candidates = [
                page.get_by_role('main').get_by_role(
                    'button', name=re.compile(r'^More(?: actions)?$', re.I)),
                page.get_by_role('button', name=re.compile(r'^More(?: actions)?$', re.I)),
                page.locator('button[aria-label="More"],'
                             'button[aria-label="その他"],button[aria-label="詳細"]'),
            ]
            # Only 12 seconds total, not 12 seconds for each locator.
            from time import monotonic
            deadline = monotonic() + 12
            more = None
            while monotonic() < deadline:
                more = next((found for locator in candidates
                             if (found := first_visible(locator)) is not None), None)
                if more is not None:
                    break
                page.wait_for_timeout(200)
            if more is None:
                raise RemoteBrowserError(
                    'Profile actions did not load. The candidate tab remains open; '
                    'refresh its screenshot and retry Save PDF.'
                )
            try:
                more.click(timeout=7000)
            except Exception as exc:
                raise RemoteBrowserError('Could not open the profile More menu. Retry Save PDF.') from exc
            option = _wait_visible(menu_option, page, timeout_ms=7000)

        if option is None:
            raise PdfUnavailable(
                'Save to PDF did not appear in the profile menu. '
                'The candidate tab remains open.'
            )
        try:
            with page.expect_download(timeout=25000) as pending:
                option.click(timeout=7000)
            download = pending.value
            if download.failure():
                raise RemoteBrowserError('LinkedIn reported a PDF download failure.')
            artifact = Path(download.path())
        except RemoteBrowserError:
            raise
        except Exception as exc:
            raise RemoteBrowserError(
                'LinkedIn did not deliver a PDF within 25 seconds. '
                'This tab remains open, and you can retry Save PDF without reopening it.'
            ) from exc

        if artifact.stat().st_size > 20_000_000:
            raise RemoteBrowserError('Export exceeds the 20 MB limit.')
        data = artifact.read_bytes()
        if not data.startswith(b'%PDF-'):
            raise RemoteBrowserError('LinkedIn downloaded a file that is not a PDF.')
        return data
    finally:
        if download is not None:
            download.delete()


class RemoteBrowser:
    def __init__(self, root, *, require_sign_in=False):
        self.require_sign_in = require_sign_in
        self._verified = False
        self._access_blocked = False
        self.root = Path(root)
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='remote-linkedin')
        self._playwright = None
        self._context = None
        self._page = None
        self._sid = ''
        self._job = ''
        self._cid = ''
        self._url = ''
        self._name = ''
        self._pdf = None
        self._popups = []
        self._focused = None

    def _call(self, func, *args):
        return self.worker.submit(func, *args).result(timeout=90)

    def account(self, action):
        return self._call(self._account, action)

    def _account(self, action):
        if action not in {'status','signin','check','switch','logout'}:
            raise RemoteBrowserError('Unknown LinkedIn account action.')
        if self._page and not self._page.is_closed():
            if self._job != linkedin_account.ACCOUNT_VIEWER or action == 'status':
                raise RemoteBrowserError('Close the open server browser tab and try again.')
            self._close(self._job, self._sid)
        self._verified = False
        if action == 'status' and self._context is None and not self._profile_dir().exists():
            return {'state':'signed_out'}
        self._start()
        if action == 'status':
            result = linkedin_account.inspect_account(self._context)
            self._verified = result.get('state') == 'connected'
            if self._verified:
                self._access_blocked = False
            return result
        if action in {'switch', 'logout'}:
            try:
                result = linkedin_account.sign_out(self._context)
            except Exception as exc:
                raise RemoteBrowserError('Could not clear the server LinkedIn session. Check the account.') from exc
            if action == 'logout':
                return result
        destination = linkedin_account.FEED if action == 'check' else linkedin_account.LOGIN
        opened = self._open(linkedin_account.ACCOUNT_VIEWER, '', 'LinkedIn account', destination)
        return {'session':opened['session'], 'candidate':'LinkedIn account'}

    def _profile_dir(self):
        return self.root / 'data' / 'remote-browser' / 'chrome-profile'

    def _start(self):
        if self._context is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
            self._playwright = sync_playwright().start()
            directory = self._profile_dir()
            directory.mkdir(parents=True, exist_ok=True)
            self._context = self._playwright.chromium.launch_persistent_context(
                str(directory), headless=True, accept_downloads=True,
                viewport={'width': 1280, 'height': 900})
        except Exception as exc:
            if self._playwright:
                self._playwright.stop()
                self._playwright = None
            raise RemoteBrowserError(
                'Server Chromium is unavailable. Run .venv/bin/python -m playwright install chromium on the server.'
            ) from exc

    def open(self, jid, cid, name, url):
        return self._call(self._open, jid, cid, name, require_profile(url))

    def _register_popup(self, popup):
        """Select new OAuth popup windows without allowing background tabs to hijack the viewer."""
        self._popups = [p for p in self._popups if not p.is_closed()]
        if len(self._popups) >= 4:
            popup.close()
            return
        self._popups.append(popup)
        self._focused = popup
        popup.on('popup', self._register_popup)

    def _close_popups(self):
        for popup in reversed(self._popups):
            if not popup.is_closed():
                popup.close()
        self._popups = []
        self._focused = None

    def _manual_profile(self, *, resume=False):
        """Verify in the persistent browser before visiting the selected URL."""
        if not self._verified:
            if not resume:
                self._navigate_manual(linkedin_account.FEED)
            state = linkedin_account.viewer_status(self._context, self._page, resume=resume)
            if state != 'connected':
                return state
        self._verified = False
        self._close_popups()
        self._navigate_manual(self._url)
        if canonical_profile_url(self._page.url) != self._url:
            state = linkedin_account.viewer_status(self._context, self._page)
            if state in ('signed_out', 'verification'):
                return state
            raise RemoteBrowserError('LinkedIn did not open the selected profile.')
        self._verified = True
        return 'connected'

    def _navigate_manual(self, url):
        response = self._page.goto(url, wait_until='domcontentloaded', timeout=30000)
        if response and response.status in {401, 403, 429, 999}:
            self._verified = False
            self._access_blocked = True
            raise RemoteBrowserError(
                f'LinkedIn returned HTTP {response.status}. No PDF saved. Check account access before continuing.')
        if not response or not response.ok:
            raise RemoteBrowserError('LinkedIn did not load the requested page.')

    def _open(self, jid, cid, name, url, *, collecting=False):
        profile = self.require_sign_in and jid != linkedin_account.ACCOUNT_VIEWER
        if profile and self._access_blocked:
            raise RemoteBrowserError('Sign in or check LinkedIn access on the home page after the access warning.')
        if profile and collecting and not self._verified:
            raise RemoteBrowserError('Sign in to LinkedIn before collecting.')
        first_run = self._context is None and not self._profile_dir().exists()
        self._start()
        self._close_popups()
        if self._page and not self._page.is_closed():
            self._page.close()
        self._page = self._context.new_page()
        self._page.on('popup', self._register_popup)
        self._sid = uuid4().hex
        self._job, self._cid, self._name, self._url = jid, cid, name, url
        self._pdf = None
        result = {'session': self._sid, 'candidate': name, 'filename': export_filename(name)}
        if profile:
            try:
                if first_run and not self._verified:
                    self._navigate_manual(linkedin_account.LOGIN)
                    result['account_state'] = 'signed_out'
                else:
                    result['account_state'] = self._manual_profile()
                if collecting and result['account_state'] != 'connected':
                    raise RemoteBrowserError('LinkedIn requires sign-in or verification.')
            except Exception as exc:
                self._close(jid, self._sid)
                if isinstance(exc, RemoteBrowserError):
                    raise
                raise RemoteBrowserError('Could not load LinkedIn in the server browser. Check the connection.') from exc
        else:
            try:
                response = self._page.goto(url, wait_until='domcontentloaded', timeout=30000)
            except Exception as exc:
                if collecting:
                    raise RemoteBrowserError('Navigation failed. Check the server browser.') from exc
                # Login pages and slow profiles remain controllable via screenshots.
            else:
                if collecting:
                    _check_profile_location(self._page, url)
                    if not response or not response.ok:
                        raise RemoteBrowserError('LinkedIn did not load the selected profile.')
        return {**result, **self._view_state(self._page)}

    def _active(self, jid, sid):
        if jid != self._job or sid != self._sid or not self._page or self._page.is_closed():
            raise RemoteBrowserError('This remote viewer expired. Reopen the candidate.')
        if self._focused is not None and not self._focused.is_closed():
            return self._focused
        if self._focused is not None:
            self._focused = next((p for p in reversed(self._popups) if not p.is_closed()), None)
        return self._focused or self._page

    def _view_state(self, page):
        # OAuth callback URLs can contain sensitive tokens or codes; never return
        # their query strings to the recruiting web UI.
        return {'host': urlsplit(page.url).hostname or 'browser',
                'active_tab': 'popup' if page is not getattr(self, '_page', page) else 'linkedin',
                'popup_count': sum(not p.is_closed()
                                   for p in getattr(self, '_popups', []))}

    def screenshot(self, jid, sid):
        return self._call(self._screenshot, jid, sid)

    def _screenshot(self, jid, sid):
        page = self._active(jid, sid)
        try:
            page.bring_to_front()  # OAuth popups may otherwise be background targets.
        except Exception:
            pass
        # Some macOS headless Chromium sessions intermittently fail at
        # Page.captureScreenshot. Retry once without changing navigation,
        # then return a handled error instead of a huge ASGI traceback.
        try:
            return page.screenshot(type='jpeg', quality=69, timeout=8000,
                                   animations='disabled')
        except Exception:
            try:
                return page.screenshot(type='jpeg', quality=60, timeout=8000,
                                       animations='allow')
            except Exception as exc:
                raise RemoteBrowserError(
                    'Server Chromium could not capture this browser window. '
                    'The session remains open; try Refresh screenshot or switch browser tabs.'
                ) from exc

    def interact(self, jid, sid, action, params):
        return self._call(self._interact, jid, sid, action, params)

    def _interact(self, jid, sid, action, params):
        page = self._active(jid, sid)
        if action == 'switch-tab':
            available = [p for p in self._popups if not p.is_closed()]
            if not available:
                raise RemoteBrowserError('No Google sign-in popup is open.')
            self._focused = None if page is not self._page else available[-1]
            page = self._active(jid, sid)
        elif action == 'click':
            x, y = params['x'], params['y']
            viewport = getattr(page, 'viewport_size', None) or {'width': 1280, 'height': 900}
            if not (0 <= x < viewport['width'] and 0 <= y < viewport['height']):
                raise RemoteBrowserError('Click outside browser viewport.')
            page.mouse.click(x, y)
            # Opening an OAuth popup is asynchronous in some Chromium builds.
            # Yield the Playwright event loop before selecting the active tab.
            # This is not a request-throttling or detection-avoidance delay.
            if hasattr(page, 'wait_for_timeout'):
                page.wait_for_timeout(180)
        elif action == 'scroll':
            delta = params['delta']
            if not -1400 <= delta <= 1400:
                raise RemoteBrowserError('Scroll out of range.')
            page.mouse.wheel(0, delta)
        elif action == 'type':
            txt = params['text']
            if len(txt) > 2000:
                raise RemoteBrowserError('Input too long.')
            page.keyboard.insert_text(txt)
        elif action in ('focus-email', 'focus-password'):
            # Explicit fallback controls make sign-in usable even when the
            # screenshot's tiny field is hard to click on a smaller display.
            selector = ('input[type="email"],input[autocomplete="username"],'
                        'input[name="session_key"],input[name="email"],#username'
                        if action == 'focus-email' else
                        'input[type="password"],input[name="session_password"],#password')
            field = first_visible(page.locator(selector))
            if field is None:
                raise RemoteBrowserError('That sign-in field is not visible. Open Sign in first.')
            field.focus(timeout=5000)
        elif action in ('login', 'profile'):
            # These actions always target the original LinkedIn tab, never a
            # Google authentication popup (which may have a different URL).
            if getattr(self, 'require_sign_in', False) and jid != linkedin_account.ACCOUNT_VIEWER:
                if self._access_blocked:
                    raise RemoteBrowserError('Close this tab and check LinkedIn access on the home page.')
                self._focused = None
                try:
                    if action == 'login':
                        self._verified = False
                        self._navigate_manual(linkedin_account.LOGIN)
                        state = 'signed_out'
                    else:
                        state = self._manual_profile(resume=True)
                except RemoteBrowserError:
                    raise
                except Exception as exc:
                    raise RemoteBrowserError('Could not check LinkedIn. Finish sign-in and try again.') from exc
                return {**self._view_state(self._page), 'account_state': state}
            if action == 'profile':
                self._close_popups()
            else:
                self._focused = None
            page = self._page
            destination = ('https://www.linkedin.com/login'
                           if action == 'login' else self._url)
            try:
                page.goto(destination, wait_until='domcontentloaded', timeout=30000)
            except Exception:
                if urlsplit(page.url).hostname not in ('linkedin.com', 'www.linkedin.com'):
                    raise RemoteBrowserError('Could not open the requested LinkedIn page.')
        elif action == 'key':
            key = params['key']
            allowed = ('Tab', 'Shift+Tab', 'Enter', 'Space', 'Escape', 'Backspace',
                       'ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight',
                       'PageDown', 'PageUp', 'Delete', 'Home', 'End', 'Control+A', 'Meta+A')
            if key not in allowed:
                raise RemoteBrowserError('Unsupported key.')
            page.keyboard.press(key)
        else:
            raise RemoteBrowserError('Unsupported browser action.')
        # A click may have opened an OAuth popup. Report the *new active tab*
        # instead of pretending the original LinkedIn page is still in focus.
        page = self._active(jid, sid)
        # NEVER return field values or OAuth callback query parameters.
        try:
            focus = page.evaluate("""() => {
              const node = document.activeElement;
              if (!node) return {};
              const attribute = key => (node.getAttribute(key) || '').slice(0, 80);
              return {tag: (node.tagName || '').toLowerCase(),
                      type: attribute('type'),
                      label: (attribute('aria-label') || attribute('placeholder') ||
                              attribute('name') || attribute('id'))};
            }""")
        except Exception:
            focus = {}
        return {**self._view_state(page), 'focus': focus}

    def collect_connection(self, name, url):
        # Keep open, validation, capture and close on a single worker turn.
        return self._call(self._collect_connection, name, require_profile(url))

    def _collect_connection(self, name, url):
        if self._page and not self._page.is_closed():
            raise RemoteBrowserError('Close the open server browser tab before collecting.')
        try:
            self._open('connection-collection', url, name, url, collecting=True)
            return self._capture_profile('connection-collection', self._sid, url, name, url)
        finally:
            if self._page and not self._page.is_closed():
                self._close(self._job, self._sid)

    def capture_profile(self, jid, sid, cid, name, url):
        return self._call(self._capture_profile, jid, sid, cid, name, require_profile(url))

    def _capture_profile(self, jid, sid, cid, name, url):
        page = self._active(jid, sid)
        if page is not self._page or cid != self._cid or url != self._url:
            raise RemoteBrowserError('The selected browser tab or candidate changed.')
        return capture_profile_text(page, url, name, connection=jid == "connection-collection")

    def export(self, jid, sid):
        return self._call(self._export, jid, sid)

    def _export(self, jid, sid):
        page = self._active(jid, sid)
        if page is not self._page:
            raise RemoteBrowserError(
                'Finish Google sign-in or switch back to the LinkedIn tab before saving.'
            )
        if getattr(self, 'require_sign_in', False) and not self._verified:
            raise RemoteBrowserError('Finish sign-in and return to the selected profile before saving.')
        if canonical_profile_url(page.url) != self._url:
            raise RemoteBrowserError('Return to the selected LinkedIn profile before saving.')
        # If PDF export succeeded but AI scoring failed, re-use the exact PDF
        # rather than making the user trigger another LinkedIn download.
        if self._pdf is not None:
            data, name = self._pdf
            return {'candidate_id': self._cid, 'data': data,
                    'filename': name, 'cached': True}
        data = linkedin_pdf_download(page, None)
        name = export_filename(self._name)
        self._pdf = (data, name)
        return {'candidate_id': self._cid, 'data': data,
                'filename': name, 'cached': False}

    def pending(self, jid, sid):
        return self._call(self._pending, jid, sid)

    def _pending(self, jid, sid):
        self._active(jid, sid)
        if self._pdf is None:
            raise RemoteBrowserError('No pending PDF.')
        return self._cid, self._pdf[0], self._pdf[1]

    def close(self, jid, sid):
        return self._call(self._close, jid, sid)

    def _close(self, jid, sid):
        self._active(jid, sid)
        self._close_popups()
        self._page.close()
        self._page = None
        self._sid = ''
        self._pdf = None
        return {'closed': True}
