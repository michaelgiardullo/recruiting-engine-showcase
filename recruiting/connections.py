"""Local LinkedIn Connections.csv catalogue, independent of individual jobs."""
import csv
import hashlib
import io
import re
import time
import unicodedata
from urllib.parse import quote, unquote

from fastapi import APIRouter, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from fastapi.responses import Response

from . import store
from .documents import MAX_FILE
from .profile_sections import has_work_history
from .public_evidence import canonical_profile_url

router = APIRouter(prefix='/api/connections')
PAGE_SIZE = 50


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def profile_link(value):
    # Rebuild the URL from one safe, decoded slug. Collapse locale and tracking variants.
    url = canonical_profile_url(re.sub(r'^http://', 'https://', value, flags=re.I))
    if not url:
        return ''
    try:
        slug = unquote(url.split('/')[-2], errors='strict').lower()
    except UnicodeError:
        return ''
    if (slug in {'.', '..'} or re.search(r'[/\\?#%\s\x00-\x1f\x7f]', slug)):
        return ''
    return 'https://www.linkedin.com/in/' + quote(slug, safe='-._~') + '/'


def parse_export(data):
    # Notes before the header vary between archives. Match labels, never fixed line numbers.
    rows = csv.reader(io.StringIO(data.decode('utf-8-sig'), newline=''), strict=True)
    for row in rows:
        header = [normalize(cell) for cell in row]
        if {'url', 'connected on'} <= set(header) and (
                {'first name', 'last name'} <= set(header) or 'name' in header):
            if len(set(header) - {''}) != sum(bool(k) for k in header):
                raise ValueError('Duplicate column names in the CSV.')
            break
    else:
        raise ValueError('Choose Connections.csv with name, URL and Connected On columns.')

    profiles = {}
    skipped = duplicates = 0
    for row in rows:
        if not any(cell.strip() for cell in row):
            continue
        if len(row) != len(header):
            skipped += 1
            continue
        fields = dict(zip(header, (cell.strip() for cell in row)))
        url = profile_link(fields['url'])
        name = (' '.join(filter(None, (fields.get('first name'), fields.get('last name'))))
                or fields.get('name', ''))
        if not url or not name:
            skipped += 1
            continue
        if url in profiles:
            duplicates += 1
        previous = profiles.get(url, ('', '', '', ''))
        profiles[url] = (name, fields.get('company') or previous[1],
                         fields.get('position') or previous[2], fields['connected on'] or previous[3])
    if not profiles:
        raise ValueError(f'No usable connections. {skipped} rows skipped. Check names and LinkedIn profile URLs.')
    return profiles, skipped, duplicates


def total(db):
    return db.execute('SELECT count(DISTINCT profile_url) FROM connections').fetchone()[0]


@router.post('/import')
def import_csv(file: UploadFile, owner: str = Form(...)):
    owner = ' '.join(owner.split())
    if not owner or len(owner) > 100:
        raise HTTPException(400, 'Enter a team member name up to 100 characters.')
    if not (file.filename or '').lower().endswith('.csv'):
        raise HTTPException(400, 'Extract Connections.csv and choose just that file.')
    data = file.file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise HTTPException(413, 'Choose a CSV of 20 MB or less.')
    try:
        profiles, skipped, duplicates = parse_export(data)
    except (UnicodeError, csv.Error):
        raise HTTPException(400, 'Use the original UTF-8 Connections.csv with valid CSV quoting.')
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        owners = {normalize(r[0]): r[0] for r in db.execute('SELECT DISTINCT owner FROM connections')}
        owner = owners.get(normalize(owner), owner)
        excluded = {row[0] for row in db.execute('SELECT profile_url FROM removed_connections WHERE owner=?', (owner,))}
        rejected = len(profiles.keys() & excluded)
        before = total(db)
        previous = {r['profile_url']: dict(r) for r in db.execute(
            'SELECT profile_url, company, position, connected_on FROM connections WHERE owner=?', (owner,))}
        now = time.time_ns()

        def records():
            for url, (name, company, position, date) in profiles.items():
                if url in excluded:
                    continue
                old = previous.get(url, {})
                # A reduced export cannot clear an earlier role or connection date.
                company = company or old.get('company', '')
                position = position or old.get('position', '')
                date = date or old.get('connected_on', '')
                yield (url, owner, name, company, position, date,
                       normalize(' '.join((name, company, position))), now)

        db.executemany('''INSERT OR REPLACE INTO connections
            (profile_url,owner,name,company,position,connected_on,search_text,imported_ns)
            VALUES (?,?,?,?,?,?,?,?)''', records())
        count = total(db)
    added = count - before
    return dict(owner=owner, added=added, matched=len(profiles)-added-rejected, excluded=rejected,
                duplicates=duplicates, skipped=skipped, total=count)


def record_removal(db, person, reason):
    # Remove this relationship only. Never remove another owner's records or saved work.
    db.execute("""INSERT OR REPLACE INTO removed_connections(owner,profile_url,name,reason)
                  VALUES(?,?,?,?)""", (person.owner, person.url, person.name, reason))
    db.execute('DELETE FROM connections WHERE profile_url=? AND owner=?', (person.url, person.owner))


def safe(value):
    return "'" + value if value.lstrip().startswith(('=', '+', '-', '@', '＝', '＋', '－', '＠')) or value.startswith(('\t','\r','\n')) else value


@router.get('/removed.csv')
def removed_report():
    output = io.StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(['Name', 'LinkedIn URL', 'Connection list', 'Reason for review', 'Removed (UTC)'])
    with store.connect() as db:
        for row in db.execute("""SELECT name,profile_url,owner,reason,removed_at FROM removed_connections
                                 ORDER BY removed_at DESC,rowid DESC"""):
            writer.writerow([safe(value) for value in row])
    return Response(output.getvalue().encode('utf-8-sig'), media_type='text/csv',
                    headers={'Content-Disposition':'attachment; filename="connections-for-review.csv"'})


class Filters(BaseModel):
    query: str = Field(default='', max_length=250)
    owner: str = Field(default='', max_length=100)
    page: int = Field(default=1, ge=1, le=1000000)
    needs_pdf: bool = False


def pdf_checklist(db):
    # Reuse the same local evidence as retrieval across jobs and teammates.
    from .retrieval import sources
    needed = {row[0]: 'No saved profile text' for row in db.execute('SELECT DISTINCT profile_url FROM connections')}
    for doc in sources(db, ''):
        if doc.url in needed:
            if has_work_history(doc.text):
                del needed[doc.url]
            else:
                needed[doc.url] = 'No readable Experience section'
    for row in db.execute('''SELECT json_extract(c.payload,'$.candidate.profile_url')
                             FROM downloaded_pdfs d JOIN candidates c ON c.id=d.candidate_id
                             WHERE d.analyzed_at IS NULL'''):
        url = profile_link(row[0] or '')
        if url in needed and needed[url] == 'No saved profile text':
            needed[url] = 'Check existing pending PDF first'
    for url, reason in db.execute('SELECT profile_url,reason FROM public_restrictions'):
        if url in needed and needed[url] != 'Check existing pending PDF first':
            needed[url] = 'Restricted public view · ' + reason
    return needed


def filtered(db, filters, needs_pdf):
    # Search locally. Keep names and queries out of access log URLs.
    clauses, args = [], []
    if filters.owner:
        clauses.append('profile_url IN (SELECT profile_url FROM connections WHERE owner=?)')
        args.append(filters.owner)
    for word in normalize(filters.query).split():
        clauses.append('instr(search_text, ?) > 0')
        args.append(word)
    needed = pdf_checklist(db) if needs_pdf else {}
    if needs_pdf:
        db.create_function('needs_pdf', 1, lambda url: url in needed)
        clauses.append('needs_pdf(profile_url)')
    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    return where, args, needed


@router.post('/needs-pdf.csv')
def needs_pdf_csv(filters: Filters):
    output = io.StringIO(newline='')
    writer = csv.writer(output)
    writer.writerow(['Name', 'LinkedIn URL', 'Connected to', 'Reason'])
    with store.connect() as db:
        db.execute('BEGIN')
        where, args, needed = filtered(db, filters, True)
        for name, url, owners in db.execute('''SELECT min(name), profile_url, group_concat(owner, ', ')
               FROM connections''' + where + ' GROUP BY profile_url ORDER BY min(name) COLLATE NOCASE,profile_url', args):
            writer.writerow([safe(name), url, safe(owners), needed[url]])
    return Response(output.getvalue().encode('utf-8-sig'), media_type='text/csv',
                    headers={'Content-Disposition':'attachment; filename="connections-needing-pdfs.csv"'})


@router.post('/search')
def search(filters: Filters):
    with store.connect() as db:
        db.execute('BEGIN')
        where, args, needed = filtered(db, filters, filters.needs_pdf)
        owners = [r[0] for r in db.execute('SELECT DISTINCT owner FROM connections ORDER BY owner COLLATE NOCASE')]
        count = total(db)
        removed = db.execute('SELECT count(*) FROM removed_connections').fetchone()[0]
        matched = db.execute('SELECT count(DISTINCT profile_url) FROM connections' + where,
                             args).fetchone()[0] if where else count
        pages = max(1, (matched + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(pages, filters.page)
        # Page unique profiles before retrieving all the connection paths for each.
        hits = db.execute('''SELECT profile_url, min(name) AS display_name FROM connections'''
                          + where + ''' GROUP BY profile_url ORDER BY display_name COLLATE NOCASE,
                          profile_url LIMIT ? OFFSET ?''',
                          [*args, PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
        people = {r[0]: dict(url=r[0], name=r[1], via=[], roles=[]) for r in hits}
        if people:
            slots = ','.join('?' for _ in people)
            for url, reason in db.execute(f'SELECT profile_url,reason FROM public_restrictions WHERE profile_url IN ({slots})', list(people)):
                people[url]['pdf_reason'] = 'Restricted public view · ' + reason
        if filters.needs_pdf:
            for url, person in people.items():
                person['pdf_reason'] = needed[url]
        if people:
            slots = ','.join('?' for _ in people)
            for row in db.execute(f'SELECT profile_url,saved FROM connection_text WHERE profile_url IN ({slots})', list(people)):
                people[row[0]]['saved'] = row[1]
            for row in db.execute(f'''SELECT * FROM connections WHERE profile_url IN ({slots})
                                      ORDER BY imported_ns DESC, owner''', list(people)):
                person = people[row['profile_url']]
                if row['name'] == person['name'] and 'capture_owner' not in person:
                    person['capture_owner'] = row['owner']
                person['via'].append(dict(owner=row['owner'], date=row['connected_on']))
                role = dict(title=row['position'], company=row['company'])
                if any(role.values()) and role not in person['roles']:
                    person['roles'].append(role)
    return dict(people=list(people.values()), owners=owners, total=count, removed=removed,
                matched=matched, page=page, pages=pages)


@router.post('/remove')
def remove(owner: str = Form(...)):
    with store.connect() as db:
        deleted = db.execute('DELETE FROM connections WHERE owner=?', (owner,)).rowcount
        db.execute('''DELETE FROM connection_text WHERE NOT EXISTS
                      (SELECT 1 FROM connections WHERE profile_url=connection_text.profile_url)''')
        db.execute('''DELETE FROM public_restrictions WHERE NOT EXISTS
                      (SELECT 1 FROM connections WHERE profile_url=public_restrictions.profile_url)''')
    return dict(removed=deleted)


class Attachment(BaseModel):
    url: str
    text: str = Field(min_length=1, max_length=MAX_FILE)
    confirmed: bool
    replace: bool = False
    upgrade_incomplete: bool = False
    previous_digest: str | None = None


@router.post('/preview')
def preview(file: UploadFile):
    from .saved_pages import preview_page_text
    from .pdf_profiles import profile_pdf_hints, pdf_annotation_urls
    from .documents import extract_text
    data = file.file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise HTTPException(413, 'Choose a file of 20 MB or less.')
    name = (file.filename or '').lower()
    try:
        if name.endswith(('.htm', '.html')):
            return preview_page_text(data)
        if name.endswith(('.pdf', '.txt')):
            text = extract_text(name, data)
            hints = profile_pdf_hints(name, text, pdf_annotation_urls(data) if name.endswith('.pdf') else ())
            if hints['multiple_urls']:
                raise ValueError('Several profiles found. Check the original file.')
            return dict(profile_url=hints['profile_url'], text=text)
    except Exception as exc:
        raise HTTPException(400, str(exc) if isinstance(exc, ValueError) else 'Could not read the profile file.')
    raise HTTPException(400, 'Use PDF, HTML or text.')


@router.post('/attach')
def attach(body: Attachment):
    url = profile_link(body.url)
    text = body.text.strip()
    if not body.confirmed or not text or not url:
        raise HTTPException(400, 'Confirm the profile link and text before saving.')
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if not db.execute('SELECT 1 FROM connections WHERE profile_url=?', (url,)).fetchone():
            raise HTTPException(404, 'No connection matches this profile URL.')
        old = db.execute('SELECT text FROM connection_text WHERE profile_url=?', (url,)).fetchone()
        if old and old[0] == text:
            return dict(status='unchanged')
        if body.previous_digest is not None and (
                not old or hashlib.sha256(old[0].encode()).hexdigest() != body.previous_digest):
            raise HTTPException(409, 'Saved text changed. Reopen the profile before replacing it.')
        if old and not body.replace:
            if not body.upgrade_incomplete:
                raise HTTPException(409, 'A different profile is saved. Review it before replacing.')
            if has_work_history(old[0]) or not has_work_history(text):
                raise HTTPException(409, 'Kept existing text. Review both profiles before replacing.')
        db.execute('INSERT OR REPLACE INTO connection_text(profile_url,text) VALUES (?,?)', (url,text))
        if has_work_history(text):
            db.execute('DELETE FROM public_restrictions WHERE profile_url=?', (url,))
    return dict(status='saved')


@router.post('/text')
def profile_text(url: str = Form(...)):
    with store.connect() as db:
        row = db.execute('SELECT text FROM connection_text WHERE profile_url=?', (profile_link(url),)).fetchone()
    if not row:
        return dict(text='')
    return dict(text=row[0], digest=hashlib.sha256(row[0].encode()).hexdigest())
