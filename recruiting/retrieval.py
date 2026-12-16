"""Retrieve attributable passages for an approved JD without calling the analysis provider."""
from dataclasses import dataclass
from hashlib import sha256
import json

import numpy as np
from fastapi import HTTPException
from pydantic import Field

from . import store, embeddings as vectors
from .connections import profile_link
from .engine import candidate_source
from .schemas import CandidateInput, Strict
from .profile_sections import profile_passages, role_mentions

# Checkpoint each group so a pause, page reload or failed model request is resumable.
GROUP = 24


class SavedLimits(Strict):
    connections: int = Field(ge=0)
    public: int = Field(ge=0)


class Search(Strict):
    limits: SavedLimits | None = None  # Existing jobs can still use one shared limit.
    limit: int = Field(default=50, ge=1)
    connections_only: bool = False
    combined: bool = False


class Selection(Strict):
    key: str
    token: str
    authorized: bool


@dataclass
class Document:
    key: str
    url: str
    name: str
    text: str
    date: str
    origin: str
    source: str = 'saved'

    def candidate(self):
        return CandidateInput(name=self.name, profile_url=self.url, profile_text=self.text)

    def passages(self):
        return list(profile_passages(candidate_source(self.candidate()), self.name))

    def digest(self):
        # Only profiles with the newly recognized boundary need fresh vectors.
        version = 'sections-v2' if 'following' in self.text.casefold() or 'フォロー中' in self.text else 'sections-v1'
        return vectors.fingerprint([version, self.name, self.url, self.text])


def prepare_downloads(jid, verify, *, team_only=False):
    """Check only the latest pending PDF per normalized URL. Refuse ambiguous identity."""
    with store.connect() as db:
        rows = db.execute("""SELECT d.candidate_id,d.sha256,d.filename,
                      json_extract(c.payload,'$.candidate.profile_url') AS url,
                      json_extract(c.payload,'$.candidate.name') AS name,
                      (t.candidate_id IS NULL OR t.digest<>d.sha256 OR
                       t.url<>json_extract(c.payload,'$.candidate.profile_url') OR
                       t.name<>json_extract(c.payload,'$.candidate.name')) AS needs_check
               FROM downloaded_pdfs d JOIN candidates c ON c.id=d.candidate_id
               JOIN jobs j ON j.id=c.job_id
               LEFT JOIN retrieval_pdf_text t ON t.candidate_id=c.id
               WHERE d.job_id<>? AND d.analyzed_at IS NULL
                 AND json_extract(j.payload,'$.provider')='chatgpt'
               ORDER BY d.downloaded_at DESC,d.rowid DESC""",(jid,)).fetchall()
        team = {row[0] for row in db.execute('SELECT DISTINCT profile_url FROM connections')} if team_only else None
        latest = {}
        for row in rows:
            url = profile_link(row[3] or '')
            if url and (team is None or url in team):
                latest.setdefault(url, row)
        rows = [row[:5] for row in latest.values() if row[5]]
        for cid, digest, filename, url, name in rows[:GROUP]:
            source = db.execute('SELECT pdf FROM downloaded_pdfs WHERE candidate_id=? AND sha256=?',
                                (cid,digest)).fetchone()
            if not source:
                continue
            text = ''
            if profile_link(url or '') and name:
                try:
                    extracted, confident = verify(source[0], filename, url, name)
                    if confident:
                        text = extracted
                except Exception:
                    # Ineligible files stay in their original identity review queue.
                    pass
            db.execute("""INSERT OR REPLACE INTO retrieval_pdf_text
                    SELECT candidate_id,?,?,?,? FROM downloaded_pdfs
                    WHERE candidate_id=? AND sha256=? AND analyzed_at IS NULL""",
                    (digest,url or '',name or '',text,cid,digest))
            db.commit()
        return max(0,len(rows)-GROUP)


def sources(db, jid, only_key='', *, reviewed_job=''):
    """Use verified source text. Exclude snippets, old replacements, retrieval copies and demos."""
    if not reviewed_job and (not only_key or only_key.startswith('profile:')):
        query = '''SELECT p.profile_url, min(c.name), p.text, p.saved
                   FROM connection_text p JOIN connections c USING(profile_url)'''
        args = []
        if only_key:
            query += ' WHERE p.profile_url=?'
            args.append(only_key.split(':',1)[1])
        for url, name, text, saved in db.execute(query + ' GROUP BY p.profile_url', args):
            yield Document('profile:'+url, url, name, text, saved, 'Connection file', 'connection')
    if only_key and not only_key.startswith('candidate:'):
        return
    pending = '''SELECT t.candidate_id,t.url,t.name,t.text,d.downloaded_at,
                        coalesce(json_extract(c.payload,'$.initial_source'),json_extract(c.payload,'$.source_kind'))
                 FROM retrieval_pdf_text t JOIN downloaded_pdfs d ON d.candidate_id=t.candidate_id
                 JOIN candidates c ON c.id=d.candidate_id
                 WHERE d.job_id<>? AND t.digest=d.sha256 AND d.analyzed_at IS NULL AND t.text<>''
                   AND t.url=json_extract(c.payload,'$.candidate.profile_url')
                   AND t.name=json_extract(c.payload,'$.candidate.name')'''
    args = [jid]
    if only_key:
        pending += ' AND t.candidate_id=?'
        args.append(only_key.split(':',1)[1])
    for cid,url,name,text,saved,kind in (() if reviewed_job else db.execute(pending,args)):
        yield Document('candidate:'+cid, profile_link(url), name, text, saved, 'PDF text',
                       'public' if kind == 'cached_search_summary' else 'saved')
    query = '''SELECT c.id, json_extract(c.payload,'$.candidate.profile_url') AS url,
                      json_extract(c.payload,'$.candidate.name') AS name,
                      CASE WHEN p.candidate_id IS NOT NULL THEN p.text
                           ELSE json_extract(c.payload,'$.candidate.profile_text') END AS text,
                      coalesce(p.added_at,d.downloaded_at,json_extract(c.payload,'$.pdf_finished_at'),j.created) AS saved,
                      p.candidate_id AS page,
                      coalesce(json_extract(c.payload,'$.initial_source'),json_extract(c.payload,'$.source_kind'))
               FROM candidates c JOIN jobs j ON j.id=c.job_id
               LEFT JOIN reviewed_pages p ON p.candidate_id=c.id
               LEFT JOIN candidate_pdfs b ON b.candidate_id=c.id
               LEFT JOIN downloaded_pdfs d ON d.candidate_id=c.id
               WHERE c.job_id<>? AND json_extract(j.payload,'$.provider')='chatgpt'
                 AND json_extract(c.payload,'$.retrieval') IS NULL
                 AND ((p.candidate_id IS NOT NULL AND b.candidate_id IS NULL AND d.candidate_id IS NULL)
                      OR (b.candidate_id IS NOT NULL AND json_extract(c.payload,'$.source_kind')='recruiter_pdf'
                          AND (d.candidate_id IS NULL OR (d.analyzed_at IS NOT NULL AND
                               d.sha256=json_extract(c.payload,'$.pdf_sha256')))))'''
    args = [jid]
    if reviewed_job:
        query += ''' AND c.job_id=? AND (p.analyzed_at IS NOT NULL OR b.candidate_id IS NOT NULL)
                     AND (coalesce(json_extract(c.payload,'$.initial_source'),
                                  json_extract(c.payload,'$.source_kind'))='cached_search_summary'
                          OR json_extract(c.payload,'$.acquired_via')='connection') '''
        args.append(reviewed_job)
    if only_key:
        query += ' AND c.id=?'
        args.append(only_key.split(':',1)[1])
    for cid, url, name, text, saved, page, kind in db.execute(query, args):
        url = profile_link(url or '')
        if url and name and text and text.strip():
            yield Document('candidate:'+cid, url, name, text, saved, 'Saved page' if page else 'PDF text',
                           'public' if kind == 'cached_search_summary' else 'saved')


def pending_matches(db, jid):
    return [json.loads(row[0]) for row in db.execute(
        'SELECT payload FROM saved_matches WHERE job_id=? ORDER BY rowid', (jid,))]


def save_matches(db, jid, items):
    # References only. Source deletion invalidates a shortlist via the vector FK.
    db.execute('DELETE FROM saved_matches WHERE job_id=?', (jid,))
    for item in items:
        fields = {k:item[k] for k in ('key','token','name','url','source','origin','mentions','acquired','direct')}
        db.execute('INSERT INTO saved_matches VALUES(?,?,?)', (jid,item['key'],json.dumps(fields,ensure_ascii=False)))


def inventory(db, jid, team_only, limits=None):
    owners = {}
    for url, owner in db.execute('SELECT profile_url,owner FROM connections ORDER BY owner'):
        owners.setdefault(url, []).append(owner)
    taken = {profile_link(row[0] or '') for row in db.execute('''
        SELECT json_extract(c.payload,'$.candidate.profile_url') FROM candidates c
        WHERE c.job_id=? AND (EXISTS(SELECT 1 FROM candidate_pdfs b WHERE b.candidate_id=c.id)
         OR EXISTS(SELECT 1 FROM reviewed_pages p WHERE p.candidate_id=c.id)
         OR EXISTS(SELECT 1 FROM downloaded_pdfs d WHERE d.candidate_id=c.id))''', (jid,))}
    docs = {}
    for doc in sources(db, jid):
        if doc.url in taken or (team_only and doc.url not in owners):
            continue
        # A public-only search uses the public document even if its owner is
        # also connected. A combined search keeps one document per URL.
        if limits:
            connected = limits.connections and doc.url in owners
            public = limits.public and doc.source == 'public'
            # Older manually saved profiles can lack provenance. Keep them in
            # combined search only and label them separately from public hits.
            legacy = limits.connections and limits.public and doc.source == 'saved'
            if not (connected or public or legacy):
                continue
        previous = docs.get(doc.url)
        # Prefer an explicit connection attachment, then the most recent saved source.
        if not previous or (previous.key.startswith('candidate:') and doc.date > previous.date):
            docs[doc.url] = doc
    missing = 0 if limits and not limits.connections else len(owners.keys() - docs.keys() - taken)
    return list(docs.values()), owners, missing


def queries(role):
    result = []
    for c in role['criteria']:
        prompt = ('Instruct: Retrieve professional experience that provides evidence for this job requirement.'
                  '\nQuery: ' + role['title'] + ' — ' + c['requirement'])
        result.append(prompt)
    return result


def compare(db, doc, model, query, role):
    matrix = vectors.read(db, doc.key, doc.digest(), model)
    if matrix.shape[1] != query.shape[1]:
        raise vectors.EmbeddingError('Embedding dimensions changed. Check the local model version.')
    scores = np.einsum('ij,kj->ik', query, matrix)
    # Average the closest passage for each requirement, using the JD rubric weights.
    weights = [3 if c['importance']=='required' else 1 for c in role['criteria']]
    return float(np.average(scores.max(axis=1), weights=weights)), scores.argmax(axis=1)


def evidence(passages, best, role):
    groups = {}
    for criterion, position in zip(role['criteria'], best):
        groups.setdefault(int(position), []).append(criterion['id'])
    return [dict(criteria=ids, section=passages[position].section, passage=passages[position].text) for position, ids in groups.items()]


def token(doc, model, role):
    return vectors.fingerprint([doc.key, doc.digest(), model, role])


def index_batch(db, client, model, docs):
    """Commit each changed profile independently so interrupted runs can resume."""
    vectors.migrate_profiles(db, model)
    empty = {row[0] for row in db.execute('SELECT key FROM retrieval_vectors WHERE model=? AND n=0', (model,))}
    known = dict(db.execute('SELECT key,fingerprint FROM retrieval_vectors WHERE model=?', (model,)))
    pending = [d for d in docs if known.get(d.key) != d.digest()]
    empty.difference_update(d.key for d in pending)
    for doc in pending[:GROUP]:
        passages = doc.passages()
        if passages:
            matrix = vectors.embed(client, [p.text for p in passages])
        else:
            empty.add(doc.key)
            matrix = np.empty((0,0),dtype='<f4')
        vectors.cache(db, doc.key, doc.digest(), model, matrix)
        db.commit()
    return empty, max(0, len(pending) - GROUP)


def matrix_ids(db, model):
    return dict(db.execute('''SELECT s.source_key,s.vector_id FROM profile_vector_sources s
        JOIN retrieval_vectors v ON v.key=s.source_key WHERE v.model=?''', (model,)))


def reviewed_ids(db, jid):
    rows = db.execute('''SELECT coalesce(json_extract(c.payload,'$.retrieval.vector_id'),s.vector_id)
        FROM candidates c LEFT JOIN profile_vector_sources s ON s.source_key='candidate:'||c.id
        WHERE c.job_id=? AND json_extract(c.payload,'$.analysis') IS NOT NULL''', (jid,))
    return {row[0] for row in rows if row[0]}


def unique_profiles(db, model, docs, owners, jid):
    ids = matrix_ids(db, model)
    seen = reviewed_ids(db, jid)
    unique = []
    for doc in sorted(docs, key=lambda d: (d.url not in owners, d.source != 'connection', d.url)):
        key = ids.get(doc.key)
        if not key:
            raise vectors.EmbeddingError('A saved profile changed. Search again.')
        if key not in seen:
            seen.add(key)
            unique.append(doc)
    return unique


def index_connections():
    """Index every available team profile, without creating a job or calling ChatGPT."""
    with store.connect() as db:
        db.execute('BEGIN')
        docs, _, missing = inventory(db, '', True)
    return index_documents(docs, missing)


def index_reviewed_public(jid):
    with store.connect() as db:
        by_url = {}
        for doc in sources(db, '', reviewed_job=jid):
            if doc.url not in by_url or doc.date > by_url[doc.url].date:
                by_url[doc.url] = doc
        docs = list(by_url.values())
    return index_documents(docs)


def index_documents(docs, missing=0):
    if not docs:
        return dict(indexed=0, total=0, missing=missing, complete=True)
    with vectors.local_client() as client, store.connect() as db:
        model = vectors.model_id(client)
        empty, remaining = index_batch(db, client, model, docs)
        if not remaining and vectors.model_id(client) != model:
            raise vectors.EmbeddingError('The embedding model changed. Retry indexing.')
        ids = matrix_ids(db, model) if not remaining else {}
    unusable = sum(doc.key in empty for doc in docs)
    total = len(docs) - unusable
    result = dict(indexed=total-remaining, total=total, missing=missing+unusable, complete=not remaining)
    if not remaining:
        unique = len({ids[d.key] for d in docs if d.key in ids})
        if unique < total:
            result.update(indexed=unique, duplicates=total-unique)
    return result


def search(jid, role, options):
    with store.connect() as db:
        db.execute('BEGIN')
        docs, owners, missing = inventory(db, jid, options.connections_only, options.limits)
        skipped = db.execute("""SELECT count(*) FROM retrieval_pdf_text t
            JOIN downloaded_pdfs d ON d.candidate_id=t.candidate_id
            WHERE d.job_id<>? AND d.analyzed_at IS NULL AND t.text='' AND d.sha256=t.digest""",(jid,)).fetchone()[0]
    info = dict(total=len(docs), missing=missing, unverified=skipped)
    if not docs:
        return dict(info, indexed=0, items=[], complete=True)
    prompts = queries(role)
    qkey, qhash = 'job:' + jid, vectors.fingerprint(prompts)
    with vectors.local_client() as client, store.connect() as db:
        model = vectors.model_id(client)
        if not db.execute('SELECT 1 FROM retrieval_vectors WHERE key=? AND model=? AND fingerprint=?',
                          (qkey, model, qhash)).fetchone():
            vectors.cache(db, qkey, qhash, model, vectors.embed(client, prompts))
            db.commit()
        empty, remaining = index_batch(db, client, model, docs)
        if remaining:
            return dict(info, indexed=len(docs)-remaining, complete=False)
        if vectors.model_id(client) != model:
            raise vectors.EmbeddingError('The embedding model changed. Search again.')
        db.execute('BEGIN')
        query = vectors.read(db, qkey, qhash, model)
        if not options.limits or options.limits.connections:
            info['missing'] += sum(d.key in empty and d.url in owners for d in docs)
        docs = [d for d in docs if d.key not in empty]
        before = len(docs)
        docs = unique_profiles(db, model, docs, owners, jid)
        info['total'] = len(docs)
        info['duplicates'] = before - len(docs)
        ranked = [(doc, *compare(db, doc, model, query, role)) for doc in docs]
    ranked.sort(key=lambda row: (-row[1], row[0].url))
    items = []
    remaining = options.limits.model_dump() if options.limits else None
    for doc, _, best in ranked:
        pool = 'connections' if doc.url in owners and (not options.limits or options.limits.connections) else 'public'
        if remaining is None:
            if len(items) >= options.limit:
                break
        elif remaining[pool]:
            remaining[pool] -= 1
        else:
            continue
        passages = doc.passages()
        items.append(dict(key=doc.key, token=token(doc,model,role), name=doc.name, url=doc.url,
                          source='connection' if pool == 'connections' else doc.source,
                          acquired=doc.source, direct=doc.url in owners,
                          origin=doc.origin, date=doc.date[:10], owners=owners.get(doc.url, []),
                          mentions=role_mentions(passages, role), evidence=evidence(passages, best, role)))
    return dict(info, indexed=len(docs), complete=True, items=items)


def resolve(db, jid, role, selected):
    doc = next(sources(db, jid, selected.key), None)
    row = db.execute('SELECT model FROM retrieval_vectors WHERE key=?', ('job:'+jid,)).fetchone()
    if not doc or not row or token(doc, row[0], role) != selected.token:
        raise HTTPException(409, 'The source or requirements changed. Search saved profiles again.')
    model = row[0]
    query = vectors.read(db, 'job:'+jid, vectors.fingerprint(queries(role)), model)
    _, best = compare(db, doc, model, query, role)
    return doc, evidence(doc.passages(), best, role), model


def save_review(db, jid, cid, payload, job, started, finished):
    """Commit the result, source snapshot, provenance and timestamps atomically."""
    person = payload['candidate']
    text = person['profile_text']
    digest = sha256(text.encode()).hexdigest()
    if not db.execute('SELECT 1 FROM candidates WHERE id=?', (cid,)).fetchone():
        db.execute('INSERT INTO candidates(id,job_id,dedup,payload) VALUES (?,?,?,?)',
                   (cid, jid, person['profile_url'].removeprefix('https://www.').rstrip('/'),
                    json.dumps(payload,ensure_ascii=False)))
    else:
        db.execute('UPDATE candidates SET payload=? WHERE id=? AND job_id=?',
                   (json.dumps(payload,ensure_ascii=False), cid, jid))
    db.execute('INSERT INTO reviewed_pages(candidate_id,text,sha256,analyzed_at) VALUES (?,?,?,?)',
               (cid, text, digest, finished))
    db.execute('''INSERT INTO pdf_analysis_attempts(candidate_id,sha256,started_at,finished_at,outcome)
                  VALUES (?,?,?,?,?)''', (cid,digest,started,finished,'analyzed'))
    db.execute("DELETE FROM saved_matches WHERE job_id=? AND json_extract(payload,'$.url')=?", (jid,person['profile_url']))
    db.execute('UPDATE jobs SET payload=? WHERE id=?', (json.dumps(job,ensure_ascii=False), jid))
