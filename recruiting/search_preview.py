"""Offline preview of manually supplied search-result text; no network or model calls."""
import re
from .keyword_match import keyword_indicators, normalize
from .public_evidence import canonical_profile_url
from .pdf_profiles import usable_name

_DEGREE = re.compile(r'(?:[·•・]\s*)?(?:1st|2nd|3rd\+?|[123１２３]次)(?:\s*(?:degree connection|のつながり|つながり))?\s*$', re.I)
_VIEW = re.compile(r"^View (.+?)(?:[’']s profile| profile)$", re.I)
_BADGES = re.compile(r'\s*[·•・]\s*(?:verified|premium|linkedin member)\s*$', re.I)
_IGNORE = re.compile(r'^(?:connect|follow|message|pending|view profile|save|more|people|next|previous|premium|linkedin member|verified|つながる|フォロー|メッセージ|[0-9,]+ followers?|[0-9,]+ connections?|[0-9,]+人のフォロワー)$', re.I)
_AD = re.compile(r'^(?:Easily find people|Reactivate Premium|Search more efficiently|Unlock your subscription|Try Premium|People also viewed|LinkedIn Corporation|About Accessibility|Privacy & Terms|Show more results|Page \d+ of \d+)', re.I)
_RECRUITER = re.compile(r'\b(?:recruiter|recruitment consultant|talent acquisition|talent sourcer|headhunter)\b|採用担当|人材紹介|リクルーター', re.I)
_SNIPPET = re.compile(r'^(?:Current|Past|Summary|Experience|現在|過去|概要|職歴)\s*[:：]', re.I)


def short_searches(role, city=''):
    """Use short editable queries, never require all three quoted groups."""
    terms = []
    for term in role.get('search_terms', []):
        first = re.split(r'\s+OR\s+', term, flags=re.I)[0].replace('"','').strip(' ()')
        if first:
            terms.append(first)
    title = role.get('title','').replace('"','').strip(' ()')
    candidates = [title + (' '+city if city and city.casefold() not in title.casefold() else ''), title]
    for i in range(len(terms)):
        for j in range(i+1,len(terms)):
            candidates.append(terms[i]+' '+terms[j])
    return list(dict.fromkeys(' '.join(x.split()) for x in candidates if x.strip()))


def parse_page(text, links=()):
    """Recognize common People-result degree/name markers; leave unknown formats visible."""
    # Only accept links the person supplied in the clipboard; never infer a URL.
    by_name = {}
    for link in links:
        url = canonical_profile_url(link.get('url',''))
        name = normalize(link.get('name',''))
        if url and name:
            by_name.setdefault(name,set()).add(url)
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    blocks = []
    current = None
    in_ad = False
    def start(name):
        nonlocal current,in_ad
        if not usable_name(name):
            return False
        if current and normalize(current['name']) == normalize(name) and not current['lines']:
            in_ad = False
            return True
        current = {'name':name,'lines':[]}
        blocks.append(current)
        in_ad = False
        return True
    for line in lines:
        view = _VIEW.fullmatch(line)
        if view and start(view.group(1).strip()):
            continue
        degree = _DEGREE.search(line)
        if degree:
            name = _BADGES.sub('',line[:degree.start()].strip(' ·•・')).strip()
            if name and start(name):
                continue
            if not name:
                if current and current['lines'] and usable_name(current['lines'][-1]):
                    name = current['lines'].pop()
                    start(name)
                elif not current:
                    # Standalone degree on first card: use the preceding source line.
                    # handled in the explicit previous-line scan below.
                    pass
                continue
        if _AD.search(line):
            in_ad = True
            continue
        if _IGNORE.fullmatch(line) or in_ad:
            continue
        # Exact manually supplied rich clipboard name is another valid boundary.
        if normalize(line) in by_name and start(line):
            continue
        if current:
            if normalize(line) != normalize(current['name']):
                current['lines'].append(line)
    # Plain-text copies may put the name and its degree on separate lines.
    # Use a second pass only if the primary parser missed those first-card markers.
    # Rebuild from explicit boundaries instead of guessing name lines from prose.
    starts = []
    for i,line in enumerate(lines):
        match = _DEGREE.search(line)
        if match and not line[:match.start()].strip(' ·•・') and i:
            name = _BADGES.sub('',lines[i-1]).strip()
            if usable_name(name) and not _IGNORE.fullmatch(name):
                starts.append((i-1,i+1,name))
    if starts:
        # Normalize standalone degree lines to the same inline syntax, then rerun.
        skip = {i+1 for i,_,_ in starts}
        replacements = {i:name+' · '+lines[i+1].strip(' ·•・') for i,_,name in starts}
        return parse_page('\n'.join(replacements.get(i,line) for i,line in enumerate(lines) if i not in skip), links)
    result=[]
    seen=set()
    for block in blocks:
        name=block['name']
        body=block['lines']
        if not body:
            continue
        # Search cards typically expose a headline followed by location and snippets.
        headline=body[0]
        snippets=[line for line in body[1:] if _SNIPPET.match(line)]
        evidence='\n'.join([headline,*snippets])
        urls=by_name.get(normalize(name),set())
        url=next(iter(urls)) if len(urls)==1 else ''
        key=(url, normalize(name), normalize(evidence))
        if key in seen:
            continue
        seen.add(key)
        result.append({'name':name,'headline':headline,'snippets':snippets,'url':url,'evidence':evidence})
    return result


def preview_page(text, role, links=()):
    rows=parse_page(text,links)
    for row in rows:
        # Count search concepts and related keywords separately; no invented
        # qualification score and no exclusion based on missing evidence.
        groups=keyword_indicators(row['evidence'],role.get('search_terms',[]))
        keywords=keyword_indicators(row['evidence'],role.get('related_keywords',[]))
        row['search_matches']=[g['concept'] for g in groups['groups'] if g['matched']]
        row['keyword_matches']=[g['concept'] for g in keywords['groups'] if g['matched']]
        row['search_total']=groups['total_count']
        row['recruiter_title']=bool(_RECRUITER.search(row['headline']))
    rows.sort(key=lambda row:(row['recruiter_title'],-len(row['search_matches']),-len(row['keyword_matches'])))
    return rows
