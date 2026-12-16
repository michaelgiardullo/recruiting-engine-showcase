// Evaluated only in the verified member's profile tab.
async ({ main, name }, connection = false) => {
    const started = Date.now();
    // Public collection already pauses after navigation. Count that time once.
    const loadedAt = performance.getEntriesByType('navigation')[0]?.domContentLoadedEventEnd;
    const elapsed = loadedAt ? performance.now() - loadedAt : 0;
    const initialDelay = 5000 + Math.floor(Math.random() * 5001);
    const quietMs = 3000;
    const deadlineMs = 40000;
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
    const excluded = 'nav,aside,footer,dialog,form,[role="dialog"],[role="navigation"],[role="complementary"]';
    const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
    const more = () => [...main.querySelectorAll('button,[role="button"]')].filter(b =>
        !b.closest(excluded + ',a,[aria-haspopup]') && visible(b) &&
        /^(?:…|\.\.\.)?\s*(?:see more|show more|さらに表示|続きを読む|もっと見る|続きを見る|(?:…|\.\.\.)more)$/i.test(b.innerText.trim()));

    // Some layouts leave the document stationary and scroll the member column
    // or a surrounding panel. Recheck after each render as overflow can change.
    function scrollContainer() {
        for (let el = name.parentElement; el && el !== document.body; el = el.parentElement) {
            if (el.clientHeight && el.scrollHeight > el.clientHeight + 1 &&
                /^(auto|scroll|overlay)$/.test(getComputedStyle(el).overflowY)) return el;
        }
        return document.scrollingElement || document.documentElement;
    }

    await wait(Math.max(0, initialDelay - elapsed));
    let previous = '', lastChange = Date.now(), container;
    const clicked = new Set();
    while (true) {
        if (!main.isConnected || !main.contains(name) || Date.now() - started > deadlineMs) return null;
        const scroller = scrollContainer();
        const target = scroller === document.scrollingElement ? window : scroller;
        if (scroller !== container) {
            container = scroller;
            lastChange = Date.now();
        }
        // Jump to the real end on every pass. Deferred cards can move the end.
        target.scrollTo({top: scroller.scrollHeight, behavior: 'instant'});
        await wait(250);
        for (const button of more()) {
            if (!clicked.has(button)) {
                clicked.add(button);
                button.click();
                lastChange = Date.now();
            }
        }
        const height = target === window ? innerHeight : scroller.clientHeight;
        const position = target === window ? scrollY : scroller.scrollTop;
        const atEnd = position + height >= scroller.scrollHeight - 2;
        const busy = main.matches('[aria-busy="true"]') ||
            [...main.querySelectorAll('[aria-busy="true"],[role="progressbar"]')].some(visible);
        const text = main.innerText;
        const state = scroller.scrollHeight + ':' + text;
        if (busy || !atEnd || state !== previous) lastChange = Date.now();
        previous = state;
        if (Date.now() - lastChange >= quietMs) {
            // Activity can be the last visible card while the next cards load.
            const activity = /^(activity|アクティビティ)$/im.test(text);
            const career = /^(experience|education|skills|top skills|licenses & certifications|languages|職歴|職務経歴|学歴|スキル|資格|言語)\s*(?:[(（][\d,]+[)）])?$/im.test(text);
            const relevant = /^(?:experience|about|summary|職歴|職務経歴|自己紹介|概要)\s*(?:[(（][\d,]+[)）])?\n[ \t]*\S/im.test(text);
            if ((connection ? relevant && (!activity || career) : !activity || career) ||
                Date.now() - started >= deadlineMs - 750) break;
        }
    }
    if (more().length || [...document.querySelectorAll('[aria-modal="true"]')].some(visible)) return null;

    // Read the rendered column, including readable cards with a button role.
    // A separate details link is a coverage warning, never a navigation target.
    const parts = [];
    let details = false;
    function read(el) {
        if (el.matches(excluded + ',script,style,template,noscript,svg,.visually-hidden,.sr-only,[hidden],iframe')) return;
        const s = getComputedStyle(el);
        if (s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0') return;
        if (el.matches('button,a,[role="button"],[role="link"]')) {
            const label = el.innerText.trim();
            if (el.matches('a[href*="/details/"]') || /^(show all\b|すべて表示|すべての.+を表示)/i.test(label)) {
                details = true;
                if (!label.includes('\n')) return;
            }
            if (el.matches('button') || /^(connect|message|contact info|follow|more|メッセージ|つながりを申請)$/i.test(label)) return;
        }
        const block = el.tagName === 'BR' || !['inline','contents'].includes(s.display);
        if (block) parts.push('\n');
        for (const node of el.childNodes) {
            if (node.nodeType === Node.TEXT_NODE) parts.push(node.textContent);
            else if (node.nodeType === Node.ELEMENT_NODE) {
                if (node.tagName === 'SPAN' && node.previousElementSibling?.tagName === 'SPAN') parts.push(' ');
                read(node);
            }
        }
        if (block) parts.push('\n');
    }
    read(main);
    if (!main.contains(name) || !visible(name)) return null;
    // Counts describe the full LinkedIn section, including separate detail pages.
    const totals = {};
    for (const line of main.innerText.split('\n')) {
        const heading = line.trim().match(/^(skills|education|experience)\s*\(([\d,]+)\)$/i);
        const link = line.trim().match(/^show all ([\d,]+) (skills|educations?|experiences?)\b/i);
        if (!heading && !link) continue;
        const label = (heading ? heading[1] : link[2]).toLowerCase();
        const section = label === 'skills' ? 'Skills' : label.startsWith('education') ? 'Education' : 'Experience';
        totals[section] = Number((heading ? heading[2] : link[1]).replaceAll(',', ''));
    }
    const failed = [...main.querySelectorAll('[role="alert"],[data-test-error]')].some(visible) ||
        /something went wrong|try again later|couldn.t load|temporarily unavailable|access restricted|問題が発生|読み込めません/i.test(main.innerText);
    const introText = selector => [...main.querySelectorAll(selector)].find(visible)?.innerText?.trim() || '';
    const headline = introText('[data-view-name="profile-headline"], [itemprop="jobTitle"]');
    const locationText = introText('[data-view-name="profile-location"], [itemprop="address"]');
    return {url: location.href, name: name.innerText, headline, locationText, failed, text: parts.join(''), details, totals,
            settled: !failed && Date.now() - started >= deadlineMs - 750};
}
