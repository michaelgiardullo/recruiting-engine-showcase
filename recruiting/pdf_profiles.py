"""Extract identity hints from authorized recruiter PDFs without network access."""
import re
import hashlib
import unicodedata
from pathlib import Path
from urllib.parse import quote, unquote
from .public_evidence import canonical_profile_url


def identity_key(name):
    return ' '.join(unicodedata.normalize('NFKC', name).casefold().replace('_', ' ').split())


_PROFILE_START = r'(?<![\w.@/])(?:https?://)?(?:[a-z0-9-]+\.)?linkedin\.com/in/'
_SLUG = r'[\w%.-]+'
_LINE_WRAP = r'[ \t]*\r?\n[ \t]*'
# Only join lines within a labelled LinkedIn contact link. Never absorb a name
# or section heading from the line after an ordinary, unlabelled profile URL.
_CONTACT = re.compile(_PROFILE_START + _SLUG + r'(?:' + _LINE_WRAP + _SLUG +
                      r')*/?(?=\s*[\(（]LinkedIn[\)）])', re.I)
_VISIBLE = re.compile(_PROFILE_START + _SLUG + r'/?', re.I)


def _join_contact_links(text):
    return _CONTACT.sub(lambda m: ''.join(m.group().split()), text)


def redact_profile_links(text):
    """Keep wrapped and scheme-less LinkedIn links out of scoring evidence."""
    return re.sub(_VISIBLE.pattern + r'(?:[?#]\S*)?', '[link removed]',
                  _join_contact_links(text), flags=re.I)


def _profile_url(value):
    # Use the same escaped spelling that the candidate URL field stores.
    url = canonical_profile_url(value)
    return quote(url, safe=':/%') if url else ''


def profile_pdf_hints(filename, text, annotation_urls=()):
    name = re.sub(r'\s*\(\d+\)$', '', Path(filename).stem).replace('_', ' ').strip()
    embedded = {_profile_url(u) for u in annotation_urls} - {''}
    urls = set(embedded)
    text = _join_contact_links(text)
    for match in _VISIBLE.finditer(text):
        link = re.sub(r'^https?://', '', match.group(), flags=re.I)
        url = _profile_url('https://' + link)
        # An unlabelled wrap is safe to repair only if the combined slug
        # exactly equals a link actually embedded in this PDF.
        if embedded and url not in embedded and not link.endswith('/'):
            tail = re.match(_LINE_WRAP + '(' + _SLUG + ')', text[match.end():])
            if tail and _profile_url('https://' + link + tail[1]) in embedded:
                continue
        if url:
            urls.add(url)
    return {'name_hint': name, 'profile_url': next(iter(urls)) if len(urls) == 1 else '',
            'multiple_urls': len(urls) > 1}


# Identity matching is local and deliberately conservative. Never search the web
# for a missing identity or infer it from a model's output.
GENERIC_NAMES = {'profile','linkedin','linkedin profile','candidate','resume','cv','download',
                 'document','contact','experience','education','summary','skills','top skills','languages','certifications','honors','awards','publications','about','プロフィール','履歴書','職務経歴書','連絡先','職歴','学歴','スキル','概要'}


def usable_name(value):
    key = identity_key(value)
    return bool(key and key not in GENERIC_NAMES and len(key) <= 100
                and not any(ch.isdigit() for ch in key)
                and all(ch.isalpha() or ch.isspace() or ch in "-.'’・" for ch in key))


def name_tokens(value):
    return [x for x in re.split(r'[\s._-]+', identity_key(value)) if x]


def name_lines(text):
    return [line.strip() for line in text.splitlines()[:120] if usable_name(line.strip())]


def pdf_identity(filename, text, people, annotation_urls=(), header_name=''):
    """Return matched/new/review without silently merging ambiguous people.

    URL evidence outranks names; no-URL merges need independent employment evidence.
    An unknown URL never merges into an existing record solely by name.
    """
    hints = profile_pdf_hints(filename, text, annotation_urls)
    lines = name_lines(text)
    line_keys = {identity_key(line) for line in lines}
    if not usable_name(header_name) or identity_key(header_name) not in line_keys:
        header_name = ''
    filename_name = hints['name_hint'] if usable_name(hints['name_hint']) else ''
    if hints['multiple_urls']:
        return {'status':'review','reason':'Multiple LinkedIn profile URLs; confirm the candidate.',
                'name':header_name or filename_name, 'profile_url':''}
    url = hints['profile_url']
    # Collapse discovery and stored record representations of the same URL.
    known = {}
    for person in people:
        key = _profile_url(person.get('url',''))
        if key:
            if key in known:
                old = known[key]
                old['aliases'] = list(dict.fromkeys(old['aliases'] + [person.get('name','')]))
                old['context'] = list(dict.fromkeys(old['context'] + person.get('context',[])))
                if person.get('name'):
                    old['name'] = person['name']
            else:
                known[key] = dict(person,url=key,aliases=[person.get('name','')],
                                  context=person.get('context',[]))
    if url in known:
        # A clear conflicting header is safer to review than silently misattribute.
        aliases = {identity_key(n) for n in known[url]['aliases'] if n}
        if header_name and identity_key(header_name) not in aliases:
            return {'status':'review','reason':'PDF header differs from the name associated with the profile URL.',
                    'name':header_name,'profile_url':url}
        return {'status':'matched','reason':'Exact LinkedIn profile URL.',
                'name':header_name or known[url]['name'],'profile_url':url}
    matching = []
    for person in known.values():
        aliases = {identity_key(n) for n in person['aliases'] if usable_name(n)}
        if header_name and identity_key(header_name) not in aliases:
            continue
        if aliases & line_keys or (filename_name and identity_key(filename_name) in aliases):
            matching.append(person)
    if not url:
        if len(matching) == 1:
            p = matching[0]
            aliases = {identity_key(n) for n in p['aliases'] if usable_name(n)}
            # Require the name in the PDF itself plus independent professional context.
            normalized_text = identity_key(text)
            corroborated = any(len(identity_key(term)) >= 4 and identity_key(term) in normalized_text
                               for term in p['context'] if term)
            if aliases & line_keys and corroborated:
                return {'status':'matched','reason':'Unique exact name in PDF and corroborating employer/title.',
                        'name':p['name'],'profile_url':p['url']}
        return {'status':'review','reason':'No reliable unique LinkedIn URL or corroborated identity.',
                'name':header_name or (matching[0]['name'] if len(matching)==1 else filename_name),
                'profile_url':matching[0]['url'] if len(matching)==1 else ''}
    # A different URL is a separate identity unless there is reason to suspect an alias.
    # Never merge different URLs solely because names are identical.
    # LinkedIn often uses Profile.pdf; recover the actual name from a name line
    # corroborated by the URL slug, not the generic filename or sidebar headings.
    slug = url.rstrip('/').rsplit('/',1)[-1]
    slug_key = ''.join(ch for ch in identity_key(unquote(slug)) if ch.isalpha())
    corroborated_lines = []
    for line in lines:
        tokens = name_tokens(line)
        compact = ''.join(ch for ch in identity_key(line) if ch.isalpha())
        if len(compact) >= 3 and (slug_key == compact or
                (len(tokens)>=2 and slug_key.startswith(compact))):
            corroborated_lines.append(line)
    names = {identity_key(line):line for line in corroborated_lines}
    if matching and not header_name:
        # A reused name alone cannot establish whether a new URL belongs to another person.
        # Distinct profile headers plus distinct canonical URLs can be imported separately.
        return {'status':'review','reason':'Same name but a different LinkedIn URL; confirm distinct identity or alias.',
                'name':matching[0]['name'] if len(matching)==1 else filename_name,'profile_url':url}
    if header_name:
        return {'status':'new','reason':'Name extracted from the PDF header and distinct LinkedIn URL.',
                'name':header_name,'profile_url':url}
    if filename_name and identity_key(filename_name) in line_keys:
        return {'status':'new','reason':'Name verified in PDF and distinct LinkedIn URL.',
                'name':filename_name,'profile_url':url}
    if len(names)==1:
        return {'status':'new','reason':'Name line corroborated by LinkedIn URL.',
                'name':next(iter(names.values())),'profile_url':url}
    return {'status':'review','reason':'New profile URL found, but candidate name is uncertain.',
            'name':filename_name,'profile_url':url}


def pdf_header_name(data):
    """Recognize a uniquely prominent name-like first-page text line, without OCR or inference."""
    from io import BytesIO
    from pypdf import PdfReader
    spans = []
    def visitor(text, cm, tm, font, size):
        for line in text.splitlines():
            line = line.strip()
            if usable_name(line) and len(name_tokens(line)) <= 5:
                spans.append((float(size),line))
    reader = PdfReader(BytesIO(data))
    if not reader.pages:
        return ''
    reader.pages[0].extract_text(visitor_text=visitor)
    if not spans:
        return ''
    largest = max(size for size,_ in spans)
    names = {identity_key(line):line for size,line in spans if size == largest}
    others = [size for size,_ in spans if size < largest]
    # A common LinkedIn export has the name in a significantly larger font.
    # Equal-font or ambiguous layouts fall back to URL/name matching and review.
    if len(names)==1 and others and largest >= max(others)*1.2:
        return next(iter(names.values()))
    return ''


def pdf_annotation_urls(data):
    """Read embedded URI strings without fetching them or executing PDF content."""
    from io import BytesIO
    from pypdf import PdfReader
    urls = set()
    for page in PdfReader(BytesIO(data)).pages:
        refs = page.get('/Annots')
        refs = refs.get_object() if refs is not None else None
        for reference in refs if isinstance(refs, list) else ():
            annotation = reference.get_object()
            if not isinstance(annotation, dict):
                continue
            action = annotation.get('/A')
            if action:
                action = action.get_object()
                if isinstance(action, dict) and action.get('/S') == '/URI':
                    url = _profile_url(str(action.get('/URI','')))
                    if url:
                        urls.add(url)
    return sorted(urls)


def pdf_filename(name, used=()):
    """Allocate a safe, lower-case Unicode snake-case filename per job."""
    stem = re.sub(r'[^\w]+', '_', unicodedata.normalize('NFKC',name).lower(), flags=re.UNICODE)
    stem = re.sub(r'_+', '_', stem).strip('_')[:100].rstrip('_') or 'candidate'
    occupied = {unicodedata.normalize('NFKC',str(x)).casefold() for x in used if x}
    filename = stem + '.pdf'
    n = 2
    while filename.casefold() in occupied:
        filename = f'{stem}-{n}.pdf'
        n += 1
    return filename


def profile_text_digest(text):
    """Ignore harmless PDF layout whitespace, not changes in professional content."""
    clean = ' '.join(_join_contact_links(unicodedata.normalize('NFKC',text)).split())
    return hashlib.sha256(clean.encode('utf-8')).hexdigest()
