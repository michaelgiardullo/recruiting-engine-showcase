import sqlite3
import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4
from contextlib import contextmanager
from .pdf_profiles import pdf_filename, identity_key, profile_text_digest
from .public_evidence import canonical_profile_url

@contextmanager
def connect():
    path = Path(os.getenv('RECRUITING_DB', 'data/recruiting.sqlite3'))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    try:
        db.executescript('''CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS connections (
            profile_url TEXT NOT NULL, owner TEXT NOT NULL, name TEXT NOT NULL,
            company TEXT NOT NULL, position TEXT NOT NULL, connected_on TEXT NOT NULL,
            search_text TEXT NOT NULL, imported_ns INTEGER NOT NULL,
            PRIMARY KEY(profile_url, owner));
        CREATE INDEX IF NOT EXISTS connections_by_owner ON connections(owner);
        CREATE TABLE IF NOT EXISTS candidates (id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE, dedup TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(job_id,dedup));
        CREATE TABLE IF NOT EXISTS candidate_pdfs (candidate_id TEXT PRIMARY KEY REFERENCES candidates(id) ON DELETE CASCADE, pdf BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS downloaded_pdfs (
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
            filename TEXT NOT NULL, pdf BLOB NOT NULL, sha256 TEXT NOT NULL,
            downloaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            analyzed_at TEXT,
            PRIMARY KEY(job_id, candidate_id));
        CREATE TABLE IF NOT EXISTS reviewed_pages (
            candidate_id TEXT PRIMARY KEY REFERENCES candidates(id) ON DELETE CASCADE,
            text TEXT NOT NULL, sha256 TEXT NOT NULL,
            added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, analyzed_at TEXT);
        CREATE TABLE IF NOT EXISTS removed_connections (
            owner TEXT NOT NULL, profile_url TEXT NOT NULL, name TEXT NOT NULL, reason TEXT NOT NULL,
            removed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(owner, profile_url));
        CREATE TABLE IF NOT EXISTS public_restrictions (
            profile_url TEXT PRIMARY KEY, reason TEXT NOT NULL, checked TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS connection_text (
            profile_url TEXT PRIMARY KEY, text TEXT NOT NULL, saved TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS retrieval_pdf_text (
            candidate_id TEXT PRIMARY KEY REFERENCES candidates(id) ON DELETE CASCADE,
            digest TEXT NOT NULL, url TEXT NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS retrieval_vectors (
            key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, model TEXT NOT NULL,
            n INTEGER NOT NULL, vectors BLOB NOT NULL,
            profile_url TEXT REFERENCES connection_text(profile_url) ON DELETE CASCADE,
            candidate_id TEXT REFERENCES candidates(id) ON DELETE CASCADE,
            job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE,
            CHECK ((profile_url IS NOT NULL)+(candidate_id IS NOT NULL)+(job_id IS NOT NULL)=1));
        CREATE TABLE IF NOT EXISTS profile_vectors (
            id TEXT PRIMARY KEY, vectors BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS profile_vector_sources (
            source_key TEXT PRIMARY KEY REFERENCES retrieval_vectors(key) ON DELETE CASCADE,
            vector_id TEXT NOT NULL REFERENCES profile_vectors(id));
        CREATE INDEX IF NOT EXISTS vector_sources_by_id ON profile_vector_sources(vector_id);
        CREATE TRIGGER IF NOT EXISTS cleanup_profile_vectors AFTER DELETE ON profile_vector_sources
        BEGIN
            DELETE FROM profile_vectors WHERE id=OLD.vector_id AND NOT EXISTS
                (SELECT 1 FROM profile_vector_sources WHERE vector_id=OLD.vector_id);
        END;
        CREATE TABLE IF NOT EXISTS saved_matches (
            job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
            source_key TEXT NOT NULL REFERENCES retrieval_vectors(key) ON DELETE CASCADE,
            payload TEXT NOT NULL, PRIMARY KEY(job_id,source_key));
        CREATE TABLE IF NOT EXISTS pdf_analysis_attempts (
            id INTEGER PRIMARY KEY,
            candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
            sha256 TEXT NOT NULL,
            started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TEXT,
            outcome TEXT NOT NULL DEFAULT 'started');''')
        yield db
        db.commit()
    finally:
        db.close()

def save_job(payload):
    jid = str(uuid4())
    with connect() as db:
        db.execute('INSERT INTO jobs(id,payload) VALUES (?,?)', (jid,json.dumps(payload,ensure_ascii=False)))
    return jid

def get_job(jid):
    with connect() as db:
        row = db.execute('SELECT payload FROM jobs WHERE id=?',(jid,)).fetchone()
    return json.loads(row['payload']) if row else None

def jobs():
    # Summarize saved work without reading profile text or loading PDF blobs.
    # A replacement PDF waiting for analysis takes precedence over its older score.
    with connect() as db:
        rows = db.execute("""
            SELECT j.id, j.payload, j.created, count(c.id) AS found,
                   count(coalesce(d.candidate_id, p.candidate_id, t.candidate_id)) AS collected,
                   sum(CASE WHEN d.candidate_id IS NOT NULL THEN d.analyzed_at IS NOT NULL
                            WHEN p.candidate_id IS NOT NULL THEN 1
                            ELSE t.analyzed_at IS NOT NULL END) AS analyzed
              FROM jobs j LEFT JOIN candidates c ON c.job_id=j.id
              LEFT JOIN downloaded_pdfs d ON d.candidate_id=c.id AND d.job_id=j.id
              LEFT JOIN candidate_pdfs p ON p.candidate_id=c.id
              LEFT JOIN reviewed_pages t ON t.candidate_id=c.id
             GROUP BY j.rowid ORDER BY j.rowid DESC""").fetchall()
    result = []
    for row in rows:
        job = json.loads(row['payload'])
        result.append(dict(id=row['id'], title=job['role']['title'], created=row['created'],
            search_description=job.get('search_description',''),
            provider=job['provider'], approved=bool(job.get('approved')), city=job.get('settings',{}).get('city',''),
            found=row['found'], collected=row['collected'], analyzed=row['analyzed'],
            target=job.get('sourcing',{}).get('limits',{}).get('public',50)))
    return result

def update_job(jid,payload):
    with connect() as db:
        db.execute('UPDATE jobs SET payload=? WHERE id=?',(json.dumps(payload,ensure_ascii=False),jid))

def save_discovery(jid, job, leads):
    """Commit the search checkpoint and its new collection rows together."""
    with connect() as db:
        db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(job, ensure_ascii=False), jid))
        db.executemany('INSERT INTO candidates(id,job_id,dedup,payload) VALUES(?,?,?,?) '
                       'ON CONFLICT(job_id,dedup) DO NOTHING',
                       ((str(uuid4()), jid, key, json.dumps(payload, ensure_ascii=False))
                        for key, payload in leads))


def delete_job(jid):
    with connect() as db:
        db.execute('DELETE FROM jobs WHERE id=?',(jid,))

def _reconcile_pdfs(db, jid, records):
    """Consolidate legacy copies on import, within the same write transaction.

    Never merge by name alone or discard a conflicting profile link or contact.
    The FK cascade removes only the redundant PDF belonging to the deleted row.
    """
    by_content, by_file, removed = {}, {}, set()
    attached = [r for r in records if r['has_pdf']]
    # Prefer a linked candidate and preserve the earliest id among equal copies.
    attached.sort(key=lambda r: not bool(r['candidate'].get('profile_url')))
    for row in attached:
        if not row.get('pdf_sha256'):
            data = db.execute('SELECT pdf FROM candidate_pdfs WHERE candidate_id=?',
                              (row['id'],)).fetchone()['pdf']
            row['pdf_sha256'] = hashlib.sha256(data).hexdigest()
        candidate = row['candidate']
        url = canonical_profile_url(candidate.get('profile_url',''))
        name = identity_key(candidate.get('name',''))
        text = candidate.get('profile_text','')
        if not row.get('pdf_text_sha256'):
            row['pdf_text_sha256'] = profile_text_digest(text)
        content_key = (url, name, row['pdf_text_sha256'])
        file_key = (name, row['pdf_sha256'])
        keep = by_content.get(content_key) if text.strip() else None
        if not keep and not url:
            keep = by_file.get(file_key)
        if not keep:
            by_content[content_key] = row
            by_file.setdefault(file_key, row)
            continue
        email = candidate.get('email')
        if email and keep['candidate'].get('email') not in (None, '', email):
            continue
        if email:
            keep['candidate']['email'] = email
        for field in ('initial_score','initial_coverage','initial_source','public_score','public_coverage'):
            if keep.get(field) is None and row.get(field) is not None:
                keep[field] = row[field]
        db.execute('DELETE FROM candidates WHERE job_id=? AND id=?', (jid,row['id']))
        removed.add(row['id'])
    return [r for r in records if r['id'] not in removed]


def unique_reviews(jid, records):
    """Present one reviewed result for an exact matrix match. Keep source history intact."""
    with connect() as db:
        ids = dict(db.execute('''SELECT c.id, coalesce(json_extract(c.payload,'$.retrieval.vector_id'),s.vector_id)
            FROM candidates c LEFT JOIN profile_vector_sources s ON s.source_key='candidate:'||c.id
            WHERE c.job_id=? AND json_extract(c.payload,'$.analysis') IS NOT NULL''', (jid,)))
        connections = {row[0] for row in db.execute('SELECT DISTINCT profile_url FROM connections')}
    keep = {}
    for record in records:
        key = ids.get(record['id'])
        if key:
            team = (record.get('retrieval') or {}).get('source') == 'connection' or record['candidate'].get('profile_url') in connections
            if key not in keep or (team and not keep[key][1]):
                keep[key] = (record['id'], team)
    return [r for r in records if not ids.get(r['id']) or keep[ids[r['id']]][0] == r['id']]


def candidates(jid, *, reconcile_pdfs=False):
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        rows=db.execute('SELECT c.id,c.payload,EXISTS(SELECT 1 FROM candidate_pdfs p WHERE p.candidate_id=c.id) AS has_pdf FROM candidates c WHERE c.job_id=? ORDER BY c.rowid',(jid,)).fetchall()
        result = [dict(json.loads(r['payload']),id=r['id'],has_pdf=bool(r['has_pdf'])) for r in rows]
        previous = {r['id']:json.loads(r['payload']) for r in rows} if reconcile_pdfs else {}
        if reconcile_pdfs:
            result = _reconcile_pdfs(db, jid, result)
        # Give legacy stored PDFs stable names on first read without changing their bytes.
        used = {r['pdf_filename'] for r in result if r.get('has_pdf') and r.get('pdf_filename')}
        for record in result:
            if not record['has_pdf']:
                continue
            needs_name = not record.get('pdf_filename')
            if needs_name:
                filename = pdf_filename(record.get('candidate',{}).get('name',''),used)
                record['pdf_filename'] = filename
                used.add(filename)
            if needs_name or reconcile_pdfs:
                payload = {k:v for k,v in record.items() if k not in ('id','has_pdf')}
                if payload != previous.get(record['id']):
                    db.execute('UPDATE candidates SET payload=? WHERE id=? AND job_id=?', (json.dumps(payload,ensure_ascii=False),record['id'],jid))
        return result

def save_candidate(jid,dedup,payload,pdf_bytes=None,preferred_pdf_filename=None):
    cid=str(uuid4())
    with connect() as db:
        if pdf_bytes is not None:
            # Lock the write transaction before allocating a name so concurrent uploads cannot collide.
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('SELECT c.dedup,c.payload FROM candidates c JOIN candidate_pdfs p ON p.candidate_id=c.id WHERE c.job_id=? ORDER BY c.rowid',(jid,)).fetchall()
            used = {json.loads(row['payload']).get('pdf_filename') for row in rows}
            used.discard(None)
            previous = ''
            for row in rows:
                old = json.loads(row['payload'])
                name = old.get('pdf_filename')
                if not name:
                    name = pdf_filename(old.get('candidate',{}).get('name',''),used)
                    old['pdf_filename'] = name
                    db.execute('UPDATE candidates SET payload=? WHERE job_id=? AND dedup=?',(json.dumps(old,ensure_ascii=False),jid,row['dedup']))
                used.add(name)
                if row['dedup']==dedup:
                    previous = name
            proposed = pdf_filename(payload.get('candidate',{}).get('name',''), used)
            # The server's LinkedIn exporter may provide a safe dated name.
            # Keep existing attached filenames stable and avoid collisions.
            if preferred_pdf_filename and not previous:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}-[\w-]+\.pdf', preferred_pdf_filename):
                    raise ValueError('Invalid dated PDF filename')
                root = preferred_pdf_filename[:-4]
                proposed = preferred_pdf_filename
                counter = 2
                while proposed.casefold() in {n.casefold() for n in used}:
                    proposed = f'{root}-{counter}.pdf'
                    counter += 1
            payload = dict(payload,pdf_filename=previous or proposed,
                           pdf_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
                           pdf_text_sha256=profile_text_digest(payload.get('candidate',{}).get('profile_text','')))
        db.execute('INSERT INTO candidates(id,job_id,dedup,payload) VALUES (?,?,?,?) ON CONFLICT(job_id,dedup) DO UPDATE SET payload=excluded.payload',(cid,jid,dedup,json.dumps(payload,ensure_ascii=False)))
        cid=db.execute('SELECT id FROM candidates WHERE job_id=? AND dedup=?',(jid,dedup)).fetchone()['id']
        if pdf_bytes is not None:
            db.execute('INSERT INTO candidate_pdfs(candidate_id,pdf) VALUES (?,?) ON CONFLICT(candidate_id) DO UPDATE SET pdf=excluded.pdf',(cid,pdf_bytes))
    return dict(payload,id=cid,**({'has_pdf':True} if pdf_bytes is not None else {}))

def get_candidate_pdf(jid,cid):
    with connect() as db:
        row=db.execute('SELECT p.pdf FROM candidate_pdfs p JOIN candidates c ON c.id=p.candidate_id WHERE c.job_id=? AND c.id=?',(jid,cid)).fetchone()
        return bytes(row['pdf']) if row else None

def delete_candidate(jid,cid):
    with connect() as db:
        db.execute('DELETE FROM candidates WHERE job_id=? AND id=?',(jid,cid))


def queue_downloaded_pdf(jid, cid, filename, data, *, only_if_missing=False, connection=None):
    """Store the raw PDF with its source candidate; do not extract, score or call AI."""
    if not data.startswith(b'%PDF-') or len(data) > 20_000_000:
        raise ValueError('Invalid or oversized downloaded PDF')
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}-[\w-]+\.pdf', filename):
        raise ValueError('Invalid PDF filename')
    digest = hashlib.sha256(data).hexdigest()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        if connection:
            # Create a CSV lead only when its original PDF can be committed with it.
            connection_url, name, url = connection
            if not db.execute('SELECT 1 FROM connections WHERE profile_url=? AND name=?',
                              (connection_url,name)).fetchone():
                raise ValueError('Connection changed. Reopen the PDF list.')
            key = url.removeprefix('https://www.').rstrip('/')
            cid = str(uuid4())
            payload = dict(candidate=dict(name=name, profile_url=url, profile_text=''),
                           source_kind='connection_pdf', acquired_via='connection')
            if not db.execute('''INSERT INTO candidates(id,job_id,dedup,payload) VALUES (?,?,?,?)
                                 ON CONFLICT(job_id,dedup) DO NOTHING''',
                              (cid,jid,key,json.dumps(payload,ensure_ascii=False))).rowcount:
                raise ValueError('This search changed. Reopen the PDF list.')
        candidate = db.execute('SELECT id FROM candidates WHERE job_id=? AND id=?',
                               (jid,cid)).fetchone()
        if not candidate:
            raise ValueError('Candidate no longer exists')
        existing = db.execute('SELECT filename,sha256,analyzed_at FROM downloaded_pdfs '
                              'WHERE job_id=? AND candidate_id=?',(jid,cid)).fetchone()
        # A batch can run for minutes. Never replace a file saved in another
        # view since the outstanding list was built. Check under the write lock.
        if only_if_missing and db.execute('SELECT 1 FROM reviewed_pages WHERE candidate_id=?',
                                          (cid,)).fetchone():
            return None
        if only_if_missing and (existing or db.execute(
                'SELECT 1 FROM candidate_pdfs WHERE candidate_id=?', (cid,)).fetchone()):
            return None
        if existing and existing['sha256'] == digest:
            return {'candidate_id':cid,'filename':existing['filename'],
                    'status':'analyzed' if existing['analyzed_at'] else 'pending',
                    'duplicate':True}
        # Keep every candidate filename distinct, including when two people have
        # the same name and a recruiter downloads both on the same day.
        used = {row['filename'].casefold() for row in db.execute(
            'SELECT filename FROM downloaded_pdfs WHERE job_id=? AND candidate_id!=?',
            (jid,cid)).fetchall()}
        proposed = filename
        stem = filename[:-4]
        suffix = 2
        while proposed.casefold() in used:
            proposed = f'{stem}-{suffix}.pdf'
            suffix += 1
        db.execute('DELETE FROM retrieval_pdf_text WHERE candidate_id=?', (cid,))
        db.execute('DELETE FROM retrieval_vectors WHERE candidate_id=?', (cid,))
        db.execute('''INSERT INTO downloaded_pdfs
            (job_id,candidate_id,filename,pdf,sha256,downloaded_at,analyzed_at)
            VALUES (?,?,?,?,?,CURRENT_TIMESTAMP,NULL)
            ON CONFLICT(job_id,candidate_id) DO UPDATE SET
              filename=excluded.filename, pdf=excluded.pdf, sha256=excluded.sha256,
              downloaded_at=CURRENT_TIMESTAMP, analyzed_at=NULL''',
            (jid,cid,proposed,data,digest))
    return {'candidate_id':cid,'filename':proposed,'status':'pending','duplicate':False}


def queue_page(jid, cid, text):
    digest = hashlib.sha256(text.encode()).hexdigest()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        saved = db.execute("""INSERT OR IGNORE INTO reviewed_pages (candidate_id,text,sha256)
            SELECT id,?,? FROM candidates WHERE job_id=? AND id=?
              AND NOT EXISTS (SELECT 1 FROM candidate_pdfs WHERE candidate_id=?)
              AND NOT EXISTS (SELECT 1 FROM downloaded_pdfs WHERE candidate_id=?)""",
            (text,digest,jid,cid,cid,cid))
        return bool(saved.rowcount)


def reviewed_page(jid, cid):
    with connect() as db:
        row = db.execute("""SELECT p.*,c.payload FROM reviewed_pages p
            JOIN candidates c ON c.id=p.candidate_id WHERE c.job_id=? AND c.id=?
            AND NOT EXISTS (SELECT 1 FROM candidate_pdfs WHERE candidate_id=c.id)
            AND NOT EXISTS (SELECT 1 FROM downloaded_pdfs WHERE candidate_id=c.id)""",
            (jid,cid)).fetchone()
    return dict(row) if row else None


def save_page_result(jid, cid, digest, payload):
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        result = db.execute("""UPDATE reviewed_pages SET analyzed_at=CURRENT_TIMESTAMP
            WHERE candidate_id=? AND sha256=? AND analyzed_at IS NULL
            AND EXISTS (SELECT 1 FROM candidates WHERE job_id=? AND id=?)
            AND NOT EXISTS (SELECT 1 FROM candidate_pdfs WHERE candidate_id=?)
            AND NOT EXISTS (SELECT 1 FROM downloaded_pdfs WHERE candidate_id=?)""",
            (cid,digest,jid,cid,cid,cid))
        if result.rowcount:
            db.execute('UPDATE candidates SET payload=? WHERE job_id=? AND id=?',
                       (json.dumps(payload,ensure_ascii=False),jid,cid))
        return bool(result.rowcount)


def begin_pdf_attempt(cid, digest):
    with connect() as db:
        return db.execute("INSERT INTO pdf_analysis_attempts(candidate_id,sha256) VALUES (?,?)",
                          (cid, digest)).lastrowid


def finish_pdf_attempt(attempt, outcome):
    with connect() as db:
        db.execute("UPDATE pdf_analysis_attempts SET finished_at=CURRENT_TIMESTAMP, outcome=? "
                   "WHERE id=?", (outcome, attempt))


def downloaded_pdfs(jid):
    """Unified history: include queued PDFs AND previously analyzed originals.

    Old PDFs live in candidate_pdfs, added before the download-only queue was
    created. Never copy, move or rewrite their bytes merely to list them.
    """
    with connect() as db:
        rows = db.execute('''SELECT c.id AS candidate_id,c.payload,
              d.candidate_id AS queued_id,d.filename AS queued_name,
              d.sha256,d.downloaded_at,d.analyzed_at,
              EXISTS(SELECT 1 FROM candidate_pdfs p WHERE p.candidate_id=c.id)
                AS has_analysis_pdf
            FROM candidates c
            LEFT JOIN downloaded_pdfs d
              ON d.job_id=c.job_id AND d.candidate_id=c.id
            WHERE c.job_id=?
              AND (d.candidate_id IS NOT NULL OR EXISTS(
                   SELECT 1 FROM candidate_pdfs p WHERE p.candidate_id=c.id))
            ORDER BY CASE WHEN d.candidate_id IS NOT NULL AND d.analyzed_at IS NULL
                      THEN 0 ELSE 1 END, d.downloaded_at DESC,c.rowid DESC''',(jid,)).fetchall()
        pages = db.execute("""SELECT p.candidate_id,p.sha256,p.added_at,p.analyzed_at,c.payload
            FROM reviewed_pages p JOIN candidates c ON c.id=p.candidate_id
            WHERE c.job_id=? AND NOT EXISTS (SELECT 1 FROM candidate_pdfs WHERE candidate_id=c.id)
            AND NOT EXISTS (SELECT 1 FROM downloaded_pdfs WHERE candidate_id=c.id)
            ORDER BY p.rowid DESC""",(jid,)).fetchall()
        # Keep retries in order and never attribute a previous PDF's times to its replacement.
        attempts = {}
        for attempt in db.execute('''SELECT a.candidate_id,a.sha256,a.started_at,a.finished_at,a.outcome
                FROM pdf_analysis_attempts a JOIN candidates c ON c.id=a.candidate_id
                WHERE c.job_id=? ORDER BY a.id''', (jid,)):
            attempts.setdefault((attempt['candidate_id'],attempt['sha256']), []).append(dict(attempt))
        result = []
        for row in rows:
            payload = json.loads(row['payload'])
            name = payload['candidate']['name']
            legacy = row['queued_id'] is None
            result.append({
                'candidate_id':row['candidate_id'],
                'name':name,
                'filename':(payload.get('pdf_filename') or pdf_filename(name))
                           if legacy else row['queued_name'],
                'sha256':payload.get('pdf_sha256','') if legacy else row['sha256'],
                'downloaded_at':row['downloaded_at'] or '',
                'analysis_attempts':attempts.get((row['candidate_id'],row['sha256']), []),
                'analyzed_at':payload.get('pdf_finished_at') if legacy else row['analyzed_at'],
                'analysis_started_at':payload.get('pdf_started_at') if legacy else None,
                'status':'analyzed' if legacy or row['analyzed_at'] else 'pending',
                'source':'previous_analysis' if legacy else 'server_download',
                'has_analysis_pdf':bool(row['has_analysis_pdf']),
            })
        for row in pages:
            name = json.loads(row['payload'])['candidate']['name']
            result.append({'candidate_id':row['candidate_id'],'name':name,
                'filename':pdf_filename(name)[:-4]+'.txt','source':'reviewed_page',
                'downloaded_at':row['added_at'],'analyzed_at':row['analyzed_at'],
                'sha256':row['sha256'],'has_analysis_pdf':False,
                'analysis_attempts':attempts.get((row['candidate_id'],row['sha256']), []),
                'status':'analyzed' if row['analyzed_at'] else 'pending'})
        return sorted(result, key=lambda item:item['status']!='pending')


def get_downloaded_pdf(jid, cid):
    """Return queued bytes, falling back to the original analyzed PDF."""
    with connect() as db:
        row = db.execute('''SELECT c.payload,
                   d.candidate_id AS queued_id,d.filename,d.pdf,d.sha256,
                   d.analyzed_at, p.pdf AS original_pdf
            FROM candidates c
            LEFT JOIN downloaded_pdfs d
              ON d.candidate_id=c.id AND d.job_id=c.job_id
            LEFT JOIN candidate_pdfs p ON p.candidate_id=c.id
            WHERE c.job_id=? AND c.id=?''',(jid,cid)).fetchone()
    if not row:
        return None
    queued = row['queued_id'] is not None
    data = row['pdf'] if queued else row['original_pdf']
    if data is None:
        return None
    payload = json.loads(row['payload'])
    name = payload['candidate']['name']
    return {
        'candidate_id':cid,
        'filename':row['filename'] if queued
                   else payload.get('pdf_filename') or pdf_filename(name),
        'data':bytes(data),
        'sha256':row['sha256'] if queued else
                 (payload.get('pdf_sha256') or hashlib.sha256(data).hexdigest()),
        'status':('analyzed' if row['analyzed_at'] or not queued else 'pending'),
        'source':'server_download' if queued else 'previous_analysis',
        'candidate':payload['candidate'],
    }


def mark_download_analyzed(jid, cid, digest):
    """Only mark the exact stored PDF after a successful analysis."""
    with connect() as db:
        cur = db.execute('''UPDATE downloaded_pdfs SET analyzed_at=CURRENT_TIMESTAMP
            WHERE job_id=? AND candidate_id=? AND sha256=?''',(jid,cid,digest))
        return bool(cur.rowcount)
