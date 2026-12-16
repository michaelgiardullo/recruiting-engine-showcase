"""Versioned local embeddings. Never forward source text to a proxy or a remote API."""
from hashlib import sha256
import json

import httpx
import numpy as np

MODEL = 'qwen3-embedding:0.6b'
VERSION = 'profile-v1'
BATCH = 16


class EmbeddingError(Exception):
    pass


def chunks(text):
    """Contiguous slices with overlap. Bound both English and unsegmented Japanese."""
    start = 0
    while start < len(text):
        end = min(start + 950, len(text))
        if end < len(text):
            boundary = max(text.rfind(mark, start + 550, end) for mark in ('\n', '。', '. ', ' '))
            if boundary >= 0:
                end = boundary + 1
        if text[start:end].strip():
            yield text[start:end]
        if end == len(text):
            break
        start = end - 125


def fingerprint(texts):
    return sha256(json.dumps(texts, ensure_ascii=False).encode()).hexdigest()


def local_client():
    return httpx.Client(base_url='http://127.0.0.1:11434', trust_env=False,
                        follow_redirects=False, timeout=httpx.Timeout(120, connect=3))


def model_id(client):
    try:
        result = client.get('/api/tags').raise_for_status().json()
        for entry in result['models']:
            if entry.get('name') == MODEL and entry.get('digest'):
                return VERSION + ':' + MODEL + ':' + entry['digest']
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
        raise EmbeddingError('Open Ollama on this computer, then try again. Saved progress is safe.')
    raise EmbeddingError('Install the local model once in Terminal with ollama pull ' + MODEL)


def embed(client, texts):
    matrices = []
    try:
        for start in range(0, len(texts), BATCH):
            batch = texts[start:start+BATCH]
            result = client.post('/api/embed', json={
                'model': MODEL, 'input': batch, 'truncate': False
            }).raise_for_status().json()
            matrix = np.asarray(result['embeddings'], dtype='<f4')
            if matrix.ndim != 2 or matrix.shape[0] != len(batch) or not matrix.shape[1]:
                raise ValueError
            lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
            if not np.isfinite(lengths).all() or (lengths <= 0).any():
                raise ValueError
            matrices.append(matrix / lengths)
        return np.concatenate(matrices).astype('<f4', copy=False)
    except (httpx.HTTPError, KeyError, TypeError, ValueError, OverflowError):
        raise EmbeddingError('Local embedding failed. Check Ollama and retry to resume indexing.')


def link_matrix(db, key, model, n, blob):
    """One payload per model and complete ordered matrix. Retain independent source lifetimes."""
    identity = sha256(model.encode() + b'\0' + n.to_bytes(8, 'big') + blob).hexdigest()
    db.execute('INSERT OR IGNORE INTO profile_vectors VALUES (?,?)', (identity, blob))
    if not db.execute('SELECT 1 FROM profile_vectors WHERE id=? AND vectors=?', (identity, blob)).fetchone():
        raise EmbeddingError('Vector fingerprint conflict. No profiles were combined.')
    db.execute('INSERT INTO profile_vector_sources VALUES (?,?)', (key, identity))


def migrate_profiles(db, model):
    """Move existing cached profile vectors without recalculating them or removing saved matches."""
    for key,n,blob in db.execute("""SELECT key,n,vectors FROM retrieval_vectors
            WHERE model=? AND job_id IS NULL AND n>0 AND length(vectors)>0""", (model,)):
        link_matrix(db, key, model, n, blob)
        db.execute("UPDATE retrieval_vectors SET vectors=X'' WHERE key=?", (key,))
    db.commit()


def cache(db, key, digest, model, matrix):
    kind, identifier = key.split(':', 1)
    db.execute('''INSERT OR REPLACE INTO retrieval_vectors
        (key,fingerprint,model,n,vectors,profile_url,candidate_id,job_id)
        VALUES (?,?,?,?,?,?,?,?)''',
        (key, digest, model, len(matrix), matrix.tobytes() if kind=='job' else b'',
         identifier if kind=='profile' else None, identifier if kind=='candidate' else None,
         identifier if kind=='job' else None))
    if kind != 'job' and len(matrix):
        link_matrix(db, key, model, len(matrix), matrix.tobytes())


def read(db, key, digest, model):
    row = db.execute('''SELECT v.n,coalesce(p.vectors,v.vectors) AS vectors FROM retrieval_vectors v
        LEFT JOIN profile_vector_sources s ON s.source_key=v.key
        LEFT JOIN profile_vectors p ON p.id=s.vector_id
        WHERE v.key=? AND v.fingerprint=? AND v.model=?''', (key,digest,model)).fetchone()
    if not row or not row['vectors']:
        raise EmbeddingError('The search index changed. Search again to refresh it.')
    return np.frombuffer(row['vectors'], dtype='<f4').reshape(row['n'], -1)
