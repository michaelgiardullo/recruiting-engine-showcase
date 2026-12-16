"""Read the signed-in member from the server browser's own LinkedIn UI."""
import re
from time import monotonic
from urllib.parse import urlsplit

LOGIN = 'https://www.linkedin.com/login'
FEED = 'https://www.linkedin.com/feed/'
ACCOUNT_VIEWER = 'linkedin-account'
_DOMAINS = re.compile(r'^\.?(?:[\w-]+\.)*linkedin\.com$', re.I)
_NAV = ':is(header, nav, [role="navigation"], [role="banner"], #global-nav)'
_ME = (f'{_NAV} :is(button, [role="button"]):visible'
       ':is(:has(img.global-nav__me-photo), .global-nav__primary-link-me-menu-trigger, '
       '[aria-label="Me" i], [aria-label="自分"], [aria-label="あなた"], '
       '[aria-label="自分のプロフィール"], [data-view-name="nav-me-dropdown"])')
_LOGOUT = ('header a[href*="/m/logout"], nav a[href*="/m/logout"], '
           '.global-nav__me a[href*="/logout"], [role="menu"] a[href*="/logout"]')


def _location(page):
    parsed = urlsplit(page.url)
    if parsed.scheme != 'https' or parsed.hostname not in ('www.linkedin.com', 'linkedin.com'):
        return ''
    return parsed.path


def _member_button(page):
    button = page.locator(_ME).first
    if not button.is_visible():
        button = page.locator(f'{_NAV} :is(button, [role="button"]):visible').filter(
            has_text=re.compile(r'^\s*(Me|自分|あなた|自分のプロフィール)\s*$', re.I)).first
    return button if button.is_visible() else None


def _open_me(page):
    button = _member_button(page)
    if button is not None and button.get_attribute('aria-expanded') != 'true':
        button.click(timeout=2000)


# A signed-in navigation bar can render before the member card, or without
# it entirely. Inspect only visible, account-specific UI on the trusted feed.
# Never use a post author, arbitrary profile link, page title or session token.
_FEED_STATE = r"""navSelector => {
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden'
        && !el.closest('[hidden], [aria-hidden="true"], article, [role="article"]');
    const find = selector => Array.from(document.querySelectorAll(selector)).filter(visible);
    if (find('input[name="session_password"], form[action*="/login"] input[type="password"]').length)
        return {state:'signed_out'};
    const controls = find(navSelector + ' :is(button,[role="button"])');
    const label = el => (el.getAttribute('aria-label') || el.innerText || '').trim();
    const me = controls.find(b => b.matches('.global-nav__primary-link-me-menu-trigger, [data-view-name="nav-me-dropdown"]')
        || b.querySelector('img.global-nav__me-photo') || /^(Me|自分|あなた|自分のプロフィール)$/i.test(label(b)));
    const sections = new Set();
    for (const a of find(navSelector + ' a[href]')) {
        if (a.origin !== location.origin) continue;
        const section = a.pathname.split('/')[1];
        if (['messaging','mynetwork','notifications','my-items'].includes(section)) sections.add(section);
    }
    const roots = find('.global-nav__me-content, .global-nav__me, .profile-card-member-details, ' +
        '.feed-identity-module__actor-meta, [data-view-name="identity-module-actor-profile-view"], ' +
        '[data-view-name="nav-me-menu"], [data-view-name="profile-card-actor-link"]');
    if (me) {
        const menu = document.getElementById(me.getAttribute('aria-controls'));
        if (menu && visible(menu)) roots.unshift(menu);
        if (me.getAttribute('aria-expanded') === 'true') {
            roots.push(...find(navSelector + ' .artdeco-dropdown__content, [role="menu"]')
                .filter(el => el.querySelector('a[href*="/in/"]') &&
                    (el.querySelector('a[href*="/logout"]') || /View profile|プロフィールを見る/i.test(el.innerText))));
        }
    }
    const names = [];
    let handle = '';
    for (const root of roots) {
        for (const n of root.querySelectorAll('.artdeco-entity-lockup__title, .global-nav__me-profile-card-name, ' +
            'h2, h3, [role="heading"], a[href*="/in/"] .t-bold, [data-view-name="profile-name"]')) {
            if (visible(n)) names.push(n.innerText);
        }
        const links = root.matches('a[href]') ? [root] : root.querySelectorAll('a[href]');
        for (const a of links) {
            if (!visible(a) || a.origin !== location.origin) continue;
            const match = a.pathname.match(/^\/in\/([^/]+)\/?$/);
            if (!match) continue;
            if (!handle) handle = match[1];
            names.push(a.innerText.trim().split('\n')[0]);
        }
    }
    if (me) names.push(me.querySelector('img[alt]')?.alt);
    const name = names.map(v => (v || '').trim().replace(/\s+/g,' '))
        .find(v => v && v.length <= 128 && !/^(me|profile|profile photo|view profile|linkedin member|自分|あなた|プロフィール|プロフィール写真|プロフィールを見る|マイプロフィール)$/i.test(v)
              && !/^(https?:|data:)/i.test(v));
    if (name) return {state:'connected', name};
    if (handle && handle !== 'me' && handle.length <= 128) return {state:'connected',handle};
    if (me || sections.size >= 2 || find(navSelector + ' a[href*="/m/logout"]').length)
        return {state:'connected'};
    return {state:'unknown'};
}"""


def _feed_status(page, *, logout=False):
    deadline = monotonic() + 6
    first_connected = None
    may_open = True
    while True:
        path = _location(page)
        if path.startswith(('/checkpoint', '/challenge', '/uas/consumer-email-challenge')):
            return {'state':'verification'}
        if path.startswith(('/login', '/uas/login', '/authwall', '/signup')):
            return {'state':'signed_out'}
        if path.rstrip('/') != '/feed':
            return {'state':'unknown'}
        status = page.evaluate(_FEED_STATE, _NAV)
        if _location(page) != path:
            continue
        if status['state'] == 'signed_out':
            return status
        now = monotonic()
        if status['state'] == 'connected':
            if logout or status.get('name'):
                return status
            if first_connected is None:
                first_connected = now
            if now - first_connected >= 1.8:
                return status
            if may_open and now - first_connected >= 0.35:
                may_open = False
                try:
                    _open_me(page)
                except Exception:
                    # The optional name lookup must never invalidate sign-in.
                    pass
        if now >= deadline:
            return status
        page.wait_for_timeout(150)


def viewer_status(context, page, *, resume=False):
    """Preserve an interactive login or challenge when checking sign-in."""
    if resume and _location(page).rstrip('/') != '/feed':
        return inspect_account(context)['state']
    try:
        return _feed_status(page)['state']
    except Exception:
        # A client-side redirect can replace the document during evaluation.
        return 'unknown'


def inspect_account(context, *, logout=False):
    """Use a disposable tab, never a candidate tab. Return no browser credentials."""
    page = context.new_page()
    try:
        response = page.goto(FEED, wait_until='domcontentloaded', timeout=15000)
        path = _location(page)
        if path.startswith(('/checkpoint/', '/challenge/', '/uas/consumer-email-challenge')):
            return {'state':'verification'}
        if not path or (response and response.status >= 400):
            return {'state':'unknown'}
        status = _feed_status(page, logout=logout)
        if not logout or status['state'] == 'signed_out':
            return status
        if _location(page).rstrip('/') == '/feed':
            _open_me(page)
            link = page.locator(_LOGOUT).first
            if not link.is_visible():
                link = page.locator('header, nav, [role="menu"], .global-nav__me').get_by_text(
                    re.compile(r'^\s*(Sign out|ログアウト|サインアウト)\s*$', re.I)).first
            if _location(page).rstrip('/') == '/feed':
                link.click(timeout=3500)
                page.wait_for_url(lambda url: urlsplit(url).path.rstrip('/') != '/feed', timeout=4500)
            return {'state':'signed_out' if _location(page).startswith(('/login','/uas/login','/authwall')) else 'unknown'}
        return {'state':'unknown'}
    except Exception:
        # Redirects, an offline browser or changed markup cannot prove identity.
        return {'state':'unknown'}
    finally:
        page.close()


def sign_out(context):
    # Prefer LinkedIn's own sign-out action. Always forget only LinkedIn's
    # session on this dedicated browser even when the site is offline.
    result = inspect_account(context, logout=True)
    context.clear_cookies(domain=_DOMAINS)
    return {'state':'signed_out', 'local_only':result['state'] != 'signed_out'}
