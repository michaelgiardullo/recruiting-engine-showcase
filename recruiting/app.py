from pathlib import Path
from datetime import datetime, timezone
import os
import hashlib
import re
from functools import wraps
from threading import Lock, RLock
from urllib.parse import urlsplit, quote
from typing import Literal
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from pydantic import Field
from dotenv import load_dotenv
from .schemas import Strict, CandidateInput, RoleSettings, RoleAnalysis, SearchTerms
from .engine import analyze_role, analyze_candidate, search_url, search_query, normalized, public_search_query
from .documents import extract_text, MAX_FILE
from .provider import Provider, ModelError
from .sample import DEMO_JD, DEMO_CANDIDATES
from . import store, chatgpt_auth, connections, retrieval, embeddings
from .collection_job import CollectionJob
from .public_evidence import canonical_profile_url, is_candidate
from .keyword_match import keyword_indicators
from .sourcing import source_state, counts, add_source, merge_public, decorate_record, preserve_initial
from .pdf_profiles import profile_pdf_hints, pdf_identity, pdf_annotation_urls, profile_text_digest, pdf_header_name, usable_name, identity_key
from .thinking import Effort
from .search_preview import short_searches, preview_page

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT/'.env')
app = FastAPI(title='Recruiting Engine', version='0.2.0')
app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost','testserver'])
app.include_router(connections.router)
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')

@app.middleware('http')
async def local_only(request: Request, call_next):
    origin=request.headers.get('origin')
    if request.method not in {'GET','HEAD','OPTIONS'} and origin:
        if urlsplit(origin).hostname not in {'127.0.0.1','localhost','testserver'} or urlsplit(origin).netloc != request.headers.get('host'):
            return JSONResponse({'detail':'Cross-origin requests are not allowed'},status_code=403)
    # Reject old bookmarks, stale clients and direct calls before any worker
    # can open a page. File previews, analysis and local downloads remain available.
    path = request.url.path
    if REMOTE_BROWSER is None and path.rstrip('/') in (
            '/api/public/connections/start', '/api/public/connections/capture'):
        return JSONResponse({'detail':'Page collection is off. Open the profile and save a PDF.'}, status_code=410)
    if REMOTE_BROWSER is None and (path.startswith(('/api/connections/browser/',
                                                        '/api/connections/collection/'))
                                    or re.fullmatch(r'/api/jobs/[^/]+/browser/(page|save|confirm)/?', path)):
        return JSONResponse({'detail':'Open one profile and choose Save PDF.'}, status_code=403)
    response=await call_next(request)
    response.headers['Cache-Control']='no-store'
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='no-referrer'
    response.headers['Content-Security-Policy']="default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    return response

@app.exception_handler(ModelError)
async def model_error(request, exc):
    return JSONResponse({'detail':str(exc)},status_code=502)

class StageEfforts(Strict):
    # Explicit null means use the model's default for just this stage.
    jd: Effort | None
    search: Effort | None
    profile: Effort | None


class SearchDescription(Strict):
    search_description: str = Field(max_length=240)


class NewJob(Strict):
    search_description: str = Field(default='', max_length=240)
    jd: str = Field(min_length=1)
    settings: RoleSettings
    provider: Literal['demo','chatgpt'] = 'chatgpt'
    model: str = ''
    reasoning_effort: Effort | None = None  # Pre-stage clients and saved jobs.
    efforts: StageEfforts | None = None
    jd_filename: str = Field(default='', max_length=1024)
    uploaded_jd: str | None = None

class Approval(Strict):
    terms: SearchTerms

@app.get('/')
def home():
    page = ROOT/'static/index.html'
    if REMOTE_BROWSER is None:
        return FileResponse(page)
    return HTMLResponse(page.read_text(encoding='utf-8').replace(' data-files-only', '', 1))

@app.exception_handler(chatgpt_auth.AuthError)
async def auth_error(request,exc):
    return JSONResponse({'detail':str(exc)},status_code=401 if '/pdf/' in request.url.path else 400)

class Login(Strict):
    account_id: str = ''

@app.get('/api/config')
def config(): return {'provider':'chatgpt','auth':chatgpt_auth.status()}

@app.post('/api/auth/start')
def auth_start(body:Login): return {'url':chatgpt_auth.begin(body.account_id)}

@app.get('/auth/callback')
def auth_callback(state:str='',code:str='',client_id:str='',error:str=''):
    try:
        chatgpt_auth.finish(state,code,client_id,error)
        return RedirectResponse('/?auth=success',status_code=303)
    except (chatgpt_auth.AuthError,ValueError,KeyError):
        return RedirectResponse('/?auth=failed',status_code=303)

@app.get('/api/auth/models')
def auth_models(): return chatgpt_auth.models()

@app.post('/api/auth/logout')
def auth_logout(): return chatgpt_auth.sign_out()

@app.get('/api/demo')
def demo():
    return {'jd':DEMO_JD,'candidates':DEMO_CANDIDATES}

@app.post('/api/extract')
def extract(file: UploadFile = File(...)):
    try:
        return {'text':extract_text(file.filename or '',file.file.read(MAX_FILE+1))}
    except Exception as e:
        raise HTTPException(400,f'Document extraction failed: {e}' if isinstance(e,ValueError) else f'Document extraction failed ({type(e).__name__})')

def job_or_404(jid):
    job=store.get_job(jid)
    if job is None: raise HTTPException(404,'Job not found')
    return job

# Serialize source mutations across concurrent local browser tabs.
SOURCE_LOCK = RLock()

def source_locked(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with SOURCE_LOCK:
            return fn(*args, **kwargs)
    return wrapped

def search_provider(mode, model, effort):
    if not effort:
        return Provider(mode, model=model)
    return Provider(mode, model=model, reasoning_effort=effort)


def job_provider(job, stage='profile'):
    # Old searches retain their shared setting. New searches can explicitly
    # use the model default for any one stage independently of the others.
    effort = (job.get('efforts') or {}).get(stage, job.get('reasoning_effort'))
    return search_provider(job['provider'], job['model'], effort)


def describe(jid,job):
    state = source_state(job, store.candidates(jid))
    suggested = public_search_query(job['role'], job['settings'].get('city',''), job['settings'].get('country',''))
    public_query = (job.get('discovery_query') if job.get('public_search_version') == 3 else '') or suggested
    with store.connect() as db:
        pending = retrieval.pending_matches(db, jid)
    return dict(job,id=jid,saved_matches=pending,query=search_query(job['role']['search_terms']),search_url=search_url(job['role']['search_terms']),
                 public_query=public_query,
                source_stats=counts(state), sourcing=state,
                short_searches=short_searches(job['role'],job['settings'].get('city','')))

@app.get('/api/jobs')
def list_jobs(): return store.jobs()

@app.post('/api/jobs')
def create_job(body: NewJob):
    if body.provider=='chatgpt' and not body.model: raise HTTPException(400,'Choose a ChatGPT model')
    if body.efforts and body.reasoning_effort:
        raise HTTPException(400, 'Choose either stage settings or one shared thinking level.')
    efforts = body.efforts or StageEfforts(jd=body.reasoning_effort, search=body.reasoning_effort,
                                            profile=body.reasoning_effort)
    requested = {level for level in efforts.model_dump().values() if level}
    if requested:
        if body.provider != 'chatgpt':
            raise HTTPException(400,'Thinking levels require a ChatGPT model.')
        selected = next((m for m in chatgpt_auth.models() if m['id']==body.model), None)
        if not selected or not requested.issubset(selected.get('reasoning_efforts', ())):
            raise HTTPException(400,'Thinking level unavailable for this model. Refresh Advanced settings.')
    provider=search_provider(body.provider, body.model, efforts.jd)
    excluded = []
    role=analyze_role(body.jd,body.settings,provider,excluded=excluded)
    payload={'jd':body.jd,'settings':body.settings.model_dump(),'role':role.model_dump(),'provider':provider.mode,'model':provider.model,'approved':False}
    if body.search_description.strip():
        payload['search_description'] = body.search_description.strip()
    if body.efforts:
        payload['efforts'] = efforts.model_dump()
    elif body.reasoning_effort:
        payload['reasoning_effort'] = body.reasoning_effort
    if body.jd_filename:
        payload['jd_filename'] = body.jd_filename
        if body.uploaded_jd and body.uploaded_jd != body.jd:
            payload['uploaded_jd'] = body.uploaded_jd
    if excluded:
        # Keep review notes separate from the rubric sent for candidate scoring.
        payload['excluded_requirements'] = excluded
    jid=store.save_job(payload)
    return describe(jid,payload)

@app.get('/api/jobs/{jid}')
def get_job(jid:str): return describe(jid,job_or_404(jid))

@app.post('/api/jobs/{jid}/description')
@source_locked
def edit_search_description(jid: str, body: SearchDescription):
    job = job_or_404(jid)
    job['search_description'] = body.search_description.strip()
    store.update_job(jid, job)
    return {'search_description': job['search_description']}


@app.post('/api/jobs/{jid}/approve')
@source_locked
def approve_job(jid:str,body:Approval):
    job=job_or_404(jid)
    if job['role']['search_terms'] != body.terms.terms:
        # A changed approved occupational group invalidates the saved query suggestion.
        job.pop('public_search_version', None)
    job['role']['search_terms']=body.terms.terms
    job['approved']=True
    store.update_job(jid,job)
    return describe(jid,job)

class ClipboardProfileLink(Strict):
    name: str
    url: str

class SearchPagePreview(Strict):
    text: str = Field(min_length=1)
    links: list[ClipboardProfileLink] = Field(default_factory=list)
    authorized: Literal[True]

@app.post('/api/jobs/{jid}/search-page/preview')
def preview_search_page(jid: str, body: SearchPagePreview):
    job = job_or_404(jid)
    if not job['approved']:
        raise HTTPException(409,'Approve the search terms first')
    rows = preview_page(body.text,job['role'],[x.model_dump() for x in body.links])
    return {'profiles':rows, 'model_calls':0}

class SourceLimits(Strict):
    public: int = Field(ge=0)
    internal: int = Field(ge=0)
    saved: retrieval.SavedLimits | None = None

@app.post('/api/jobs/{jid}/source-limits')
@source_locked
def set_source_limits(jid: str, body: SourceLimits):
    job = job_or_404(jid)
    state = source_state(job, store.candidates(jid))
    stats = counts(state)
    for source in ('public','internal'):
        if getattr(body, source) < stats[source + '_count']:
            raise HTTPException(409, 'Cannot lower '+source+' limit below the number of existing unique candidates. Existing candidates are retained.')
    state['limits'] = body.model_dump(exclude={'saved'})
    if body.saved:
        job['saved_limits'] = body.saved.model_dump()
    job['sourcing'] = state
    store.update_job(jid, job)
    return {'source_stats': counts(state), 'sourcing': state}

def recover_public_titles(leads, job, query=''):
    """Recover explicit occupation/name evidence from indexed citation titles.

    Never infer names or qualifications from URLs. Title evidence is incomplete.
    """
    role = job['role']
    settings = job['settings']
    groups = list(role['search_terms'][:1])
    # The recruiter may enter an equivalent occupation in another language.
    broad = re.sub(r'\bsite:\S+', '', query, flags=re.I)
    for location in (settings.get('city',''), settings.get('country','')):
        if location:
            broad = re.sub(r'(?<!\w)' + re.escape(location) + r'(?!\w)', '', broad, flags=re.I)
    broad = ' '.join(broad.strip(' "').split())
    if broad and broad.casefold() not in {g.casefold() for g in groups}:
        groups.append(broad)
    recovered = []
    for lead in leads:
        if is_candidate(lead):
            continue
        title = lead.get('title') or ''
        if not isinstance(title, str):
            continue
        body = re.sub(r'\s*[-–—|·]\s*LinkedIn\s*$', '', title, flags=re.I).strip()
        parts = re.split(r'\s+[-–—|·]\s+', body, maxsplit=1)
        if len(parts) != 2:
            continue
        name, professional_title = (x.strip() for x in parts)
        if not usable_name(name) or name.casefold() in ('linkedin', 'linkedin member', 'profile'):
            continue
        if keyword_indicators(name, groups)['matched_count']:
            continue
        matches = keyword_indicators(professional_title, groups)
        alias = next((g['matched'][0] for g in matches['groups'] if g['matched']), '')
        if not alias:
            continue
        if lead.get('name') and normalized(lead['name']) != normalized(name):
            continue
        evidence = lead.get('evidence') or ''
        addition = 'Indexed profile title: ' + professional_title
        if addition not in evidence:
            evidence = '\n'.join(x for x in (evidence, addition) if x)
        recovered.append(dict(lead, name=lead.get('name') or name, evidence=evidence,
                              role_evidence=alias, source_kind='cached_search_summary',
                              evidence_from_citation_title=True))
    return recovered


def save_public_leads(jid, job, records):
    """Persist the cited leads for collection, without a per-person model request."""
    known = {connections.profile_link(r['candidate'].get('profile_url') or '') for r in records}
    pending = []
    for lead in job['discovery']:
        url = canonical_profile_url(lead.get('url', ''))
        key = connections.profile_link(url)
        if not key or key in known or not is_candidate(lead):
            continue
        candidate = CandidateInput(name=lead['name'], profile_url=url, profile_text=lead['evidence'])
        record = dict(candidate=candidate.model_dump(), source_kind='cached_search_summary',
                      headline=lead.get('headline', ''))
        if lead.get('evidence_from_citation_title'):
            record['evidence_from_citation_title'] = True
        pending.append(('linkedin.com' + urlsplit(url).path.rstrip('/'), record))
        known.add(key)
    store.save_discovery(jid, job, pending)


@app.post('/api/jobs/{jid}/discover/recover')
@source_locked
def recover_saved_public_profiles(jid: str):
    """Reprocess already stored public citations without making a model request."""
    job = job_or_404(jid)
    if not job['approved'] or job['provider'] != 'chatgpt':
        raise HTTPException(409, 'Approve a ChatGPT search first')
    previous = job.get('discovery', [])
    records = store.candidates(jid)
    state = source_state(job, records)
    before = counts(state)['public_count']
    recovered = recover_public_titles(previous, job, job.get('discovery_query',''))
    links = merge_public(previous, recovered, state)
    job['discovery'] = links
    job['sourcing'] = state
    save_public_leads(jid, job, records)
    stats = counts(state)
    return {'links': links, 'source_stats': stats, 'sourcing': state,
            'candidate_count': stats['public_count'],
            'new_candidates': stats['public_count'] - before, 'model_calls': 0}


class PublicSearch(Strict):
    query: str = Field(default='', max_length=500)
    batch_size: int = Field(default=20, ge=1, le=30)

@app.post('/api/jobs/{jid}/discover')
@source_locked
def discover_candidates(jid: str, body: PublicSearch | None = None):
    job = job_or_404(jid)
    if not job['approved']:
        raise HTTPException(409, 'Approve the search terms first')
    if job['provider'] != 'chatgpt':
        raise HTTPException(400, 'Public search requires a ChatGPT job')
    settings = RoleSettings.model_validate(job['settings'])
    provider = job_provider(job, 'search')
    body = body or PublicSearch()
    query = body.query.strip() or public_search_query(job['role'], settings.city, settings.country)
    # Keep earlier batches even when the query changes.
    previous = job.get('discovery', [])
    records = store.candidates(jid)
    state = source_state(job, records)
    previous_count = counts(state)['public_count']
    remaining = state['limits']['public'] - previous_count
    # Never permanently exclude a URL merely because a previous response failed to parse.
    # Keep the private catalogue local. Tell the provider only about already-public URLs.
    exclude = list(dict.fromkeys([*(url for url,entry in state['registry'].items() if 'public' in entry['sources']),
                                  *(x['url'] for x in previous if is_candidate(x)), *job.get('public_repeats', [])]))
    if remaining <= 0:
        found = []
    else:
        found = provider.discover(query, settings.country, settings.city, settings.output_language,
                                  exclude_urls=exclude, batch_size=min(body.batch_size, remaining))
    trace = getattr(provider, 'last_discovery_trace', None)
    if trace is not None:
        # Recover explicit occupational evidence already in a cited summary when
        # the model omits or mistranscribes its redundant ROLE EVIDENCE field.
        recovered = 0
        for lead in found:
            if is_candidate(lead) or not lead.get('name') or not lead.get('evidence'):
                continue
            matches = keyword_indicators(lead['evidence'], job['role']['search_terms'][:1])
            for group in matches['groups']:
                if group['matched']:
                    lead['role_evidence'] = group['matched'][0]
                    if is_candidate(lead):
                        recovered += 1
                        break
        trace['local_alias_recoveries'] = recovered
        trace['role_matches_after_local_alias_check'] = sum(is_candidate(x) for x in found)
        job['last_public_search_trace'] = trace
    recovered_titles = recover_public_titles(found, job, query)
    if recovered_titles:
        by_url = {x['url']: x for x in recovered_titles}
        found = [by_url.get(x['url'], x) for x in found]
    if trace is not None:
        trace['citation_title_recoveries'] = len(recovered_titles)
        trace['role_matches_after_local_alias_check'] = sum(is_candidate(x) for x in found)
    overlaps = 0
    if job.get('saved_first'):
        with store.connect() as db:
            # Compare only public URLs returned by this search, before applying its quota.
            known = {d.url for d in retrieval.sources(db, jid)}
            known.update(connections.profile_link(u) for u in state['registry'])
            known.update(connections.profile_link(x['url']) for x in previous if is_candidate(x))
        repeats = set(job.get('public_repeats', []))
        fresh = []
        for lead in found:
            url = connections.profile_link(lead.get('url',''))
            if url and url in known:
                repeats.add(lead['url'])
                overlaps += 1
                continue
            if url and is_candidate(lead):
                known.add(url)
            fresh.append(lead)
        job['public_repeats'] = sorted(repeats)
        found = fresh
    links = merge_public(previous, found, state)
    job['discovery'] = links
    job['discovery_query'] = query
    job['public_search_version'] = 3
    job['sourcing'] = state
    save_public_leads(jid, job, records)
    stats = counts(state)
    return {'links': links, 'query': query, 'source_stats': stats, 'sourcing': state,
            'usable_count': sum(bool(x.get('name') and x.get('evidence')) for x in links),
            'candidate_count': stats['public_count'],
            'reviewed_count': sum(bool(x.get('reviewed_for_relevance')) for x in links),
            'new_candidates': stats['public_count']-previous_count,
            'new_links': len(links)-len(previous), 'saved_overlaps':overlaps, 'repeat_count':len(job.get('public_repeats',[])),
             'search_trace': trace,
             'batch_diagnostics': {'cited_profiles': len(found),
                                   'with_summary': sum(bool(x.get('name') and x.get('evidence')) for x in found),
                                   'role_matched': sum(is_candidate(x) for x in found)}}

class InternalProfile(Strict):
    candidate: CandidateInput
    authorized: Literal[True]

@app.post('/api/jobs/{jid}/internal/analyze')
@source_locked
def analyze_internal_profile(jid: str, body: InternalProfile):
    """Analyze manually selected/authorized People-search evidence, never LinkedIn cookies."""
    job = job_or_404(jid)
    if not job['approved'] or job['provider'] != 'chatgpt':
        raise HTTPException(409, 'Approve a ChatGPT search first')
    candidate = body.candidate
    url = canonical_profile_url(candidate.profile_url)
    if not url or not candidate.name.strip() or not candidate.profile_text.strip():
        raise HTTPException(400, 'Provide name, verified individual LinkedIn URL, and original professional profile text')
    candidate = candidate.model_copy(update={'profile_url': url})
    records = store.candidates(jid)
    state = source_state(job, records)
    existing = next((r for r in records if canonical_profile_url(r['candidate'].get('profile_url','')) == url), None)
    known = url in state['registry']
    stats = counts(state)
    if not known and stats['internal_count'] >= state['limits']['internal']:
        return {'status':'limit','source_stats':stats,'sourcing':state}
    # Do not replace an already reviewed PDF with a shorter search excerpt.
    if known and existing and (existing.get('source_kind') in ('recruiter_pdf','reviewed_page') or
                               (existing.get('source_kind') == 'internal_search' and
                                existing['candidate']['profile_text'] == candidate.profile_text)):
        add_source(state,url,'internal')
        job['sourcing'] = state
        store.update_job(jid,job)
        return {'status':'duplicate','record':decorate_record(existing,state),
                'source_stats':counts(state),'sourcing':state}
    if existing and existing['candidate'].get('email'):
        candidate = candidate.model_copy(update={'email':existing['candidate']['email']})
    result = analyze_candidate(candidate, RoleAnalysis.model_validate(job['role']),
                               RoleSettings.model_validate(job['settings']),
                               job_provider(job),
                               source_kind='internal_search')
    topical = result.get('topical_evidence', {})
    if (not topical.get('role_evidence') or not topical.get('domain_evidence')
            or result['analysis'].get('location_status') == 'outside'):
        if known:
            # An overlapping but incomplete excerpt must not destroy stronger evidence.
            add_source(state,url,'internal')
            job['sourcing'] = state
            store.update_job(jid,job)
            return {'status':'duplicate','reason':'Existing source retained; additional excerpt did not establish role/domain.',
                    'record':decorate_record(existing,state) if existing else None,
                    'source_stats':counts(state),'sourcing':state}
        return {'status':'unconfirmed','reason':'Requested role/domain evidence or location not established; no quota slot consumed.',
                'source_stats':counts(state),'sourcing':state}
    outcome = add_source(state,url,'internal')
    if outcome == 'limit':
        return {'status':'limit','source_stats':counts(state),'sourcing':state}
    if existing and existing.get('source_kind') in ('recruiter_pdf','reviewed_page'):
        saved = existing
    else:
        result = preserve_initial(result, existing)
        result.setdefault('initial_score', result['score'])
        result.setdefault('initial_coverage', result['coverage'])
        result.setdefault('initial_source', 'internal_search')
        result['headline'] = next((x.strip() for x in candidate.profile_text.splitlines() if x.strip()), '')
        key = 'linkedin.com' + urlsplit(url).path.rstrip('/')
        saved = store.save_candidate(jid,key,{'candidate':candidate.model_dump(),**result})
    job['sourcing'] = state
    store.update_job(jid,job)
    return {'status':outcome,'record':decorate_record(saved,state),
            'source_stats':counts(state),'sourcing':state}

@app.delete('/api/jobs/{jid}')
@source_locked
def delete_job(jid:str):
    job_or_404(jid); store.delete_job(jid); return {'deleted':True}

@app.get('/api/jobs/{jid}/candidates')
def list_candidates(jid:str):
    job = job_or_404(jid)
    from .recruiter_report import records_with_sources
    return records_with_sources(jid, job)


@app.post('/api/jobs/{jid}/candidates')
@source_locked
def create_candidate(jid:str,candidate:CandidateInput):
    job=job_or_404(jid)
    if not job['approved']: raise HTTPException(409,'Review the criteria and approve the search first')
    if job['provider']=='demo' and candidate.model_dump() not in [CandidateInput(**x).model_dump() for x in DEMO_CANDIDATES]:
        raise HTTPException(400,'Demo mode accepts only the three fictional sample profiles. Use ChatGPT for real candidates.')
    url = canonical_profile_url(candidate.profile_url)
    existing = next((r for r in store.candidates(jid) if url and canonical_profile_url(r['candidate'].get('profile_url','')) == url),None)
    if existing and existing.get('source_kind') in ('recruiter_pdf','reviewed_page'):
        # Preserve the richer PDF record; a new PDF should use the PDF import endpoint.
        return decorate_record(existing,source_state(job,store.candidates(jid)))
    if url:
        candidate = candidate.model_copy(update={'profile_url':url})
    if existing and existing['candidate'].get('email') and not candidate.email:
        candidate = candidate.model_copy(update={'email':existing['candidate']['email']})
    provider=job_provider(job)
    if provider.model!=job['model']: raise HTTPException(409,'Model setting has changed. Create a new job to keep the analysis consistent.')
    result=analyze_candidate(candidate,RoleAnalysis.model_validate(job['role']),RoleSettings.model_validate(job['settings']),provider)
    result=preserve_initial(result,existing)
    if existing and existing.get('headline'):
        result['headline']=existing['headline']
    if candidate.profile_url:
        p=urlsplit(candidate.profile_url)
        host=p.hostname.lower()
        if host=='linkedin.com' or host.endswith('.linkedin.com'): host='linkedin.com'
        key=host+p.path.rstrip('/')
    else:
        key=hashlib.sha256(normalized(candidate.name+'\n'+candidate.profile_text).encode()).hexdigest()
    saved=store.save_candidate(jid,key,{'candidate':candidate.model_dump(),**result})
    return decorate_record(saved,source_state(job,store.candidates(jid)))


@app.post('/api/jobs/{jid}/pdf/preview')
def preview_candidate_pdf(jid: str, file: UploadFile = File(...)):
    job = job_or_404(jid)
    if not job['approved'] or job['provider'] != 'chatgpt':
        raise HTTPException(409, 'Approve a ChatGPT search first')
    filename = file.filename or ''
    if not filename.lower().endswith('.pdf'):
        raise HTTPException(400, 'Choose an individual exported PDF')
    try:
        data = file.file.read(MAX_FILE + 1)
        text = extract_text(filename, data)
        hints = profile_pdf_hints(filename, text, pdf_annotation_urls(data))
        hints['name_hint'] = pdf_header_name(data) or hints['name_hint']
    except Exception as exc:
        raise HTTPException(400, 'Could not extract this PDF: ' + type(exc).__name__)
    return {'filename': filename, 'text': text, **hints}


def known_pdf_people(job, records):
    people = [{'name':x.get('name',''),'url':x.get('url',''),'context':[]}
              for x in job.get('discovery',[]) if x.get('name') and x.get('url')]
    for record in records:
        c = record['candidate']
        analysis = record.get('analysis',{})
        context = [c.get('current_company',''),c.get('previous_company','')]
        for field in ('current','previous'):
            context.append(analysis.get(field,{}).get('company',''))
        people.append({'name':c.get('name',''),'url':c.get('profile_url',''),
                       'context':[x for x in context if x]})
    return people


def existing_pdf(records, *, digest=None, url=None, content=None):
    for record in records:
        if not record.get('has_pdf'):
            continue
        if digest and record.get('pdf_sha256') == digest:
            return record
        c = record['candidate']
        if (content and canonical_profile_url(c.get('profile_url','')) == url
                and record.get('pdf_text_sha256') == content):
            return record
    return None


@app.post('/api/jobs/{jid}/pdf/auto')
@source_locked
def auto_candidate_pdf(jid: str, file: UploadFile = File(...), authorized: bool = Form(...)):
    job = job_or_404(jid)
    if not job['approved'] or job['provider'] != 'chatgpt':
        raise HTTPException(409,'Approve a ChatGPT search first')
    if not authorized:
        raise HTTPException(400,'Confirm authorization for the PDF batch')
    filename = file.filename or ''
    if not filename.lower().endswith('.pdf'):
        raise HTTPException(400,'Choose an individual exported PDF')
    data = file.file.read(MAX_FILE+1)
    if len(data)>MAX_FILE:
        raise HTTPException(400,'File exceeds the 20 MB upload limit')
    records = store.candidates(jid, reconcile_pdfs=True)
    state = source_state(job,records)
    record = existing_pdf(records, digest=hashlib.sha256(data).hexdigest())
    if record:
        return {'status':'duplicate','record':decorate_record(record,state),
                'reason':'Identical PDF already analyzed for this job.'}
    try:
        text = extract_text(filename,data)
        links = pdf_annotation_urls(data)
        header = pdf_header_name(data)
    except Exception as exc:
        raise HTTPException(400,'Could not extract this PDF: '+type(exc).__name__)
    identity = pdf_identity(filename,text,known_pdf_people(job,records),links,header)
    hints = profile_pdf_hints(filename, text, links)
    content = profile_text_digest(text)
    if not hints['multiple_urls']:
        previous = existing_pdf(records, url=hints['profile_url'] or identity['profile_url'], content=content)
        if previous:
            return {'status':'duplicate','record':decorate_record(previous,state),
                    'reason':'Unchanged PDF. Existing file and score retained.'}
    if identity['status']=='review':
        return {**identity,'filename':filename,'text':text}
    # Different URLs with identical extracted content may be aliases, not distinct people.
    if identity['status']=='new':
        for existing in records:
            if existing.get('has_pdf') and existing.get('pdf_text_sha256') == content:
                return {'status':'review','reason':'Identical extracted profile text under a different URL; confirm identity.',
                        'name':identity['name'],'profile_url':identity['profile_url'],'filename':filename,'text':text}
    candidate = CandidateInput(name=identity['name'],profile_url=identity['profile_url'],profile_text=text)
    record = save_pdf_analysis(jid,candidate,pdf_bytes=data,records=records)
    return {'status':'saved','record':record,'reason':identity['reason'],
            'match_kind':identity['status']}


@app.post('/api/jobs/{jid}/pdf/analyze')
def analyze_candidate_pdf(jid: str, candidate: CandidateInput):
    return save_pdf_analysis(jid, candidate)

@app.post('/api/jobs/{jid}/pdf/analyze-file')
@source_locked
def analyze_candidate_pdf_file(jid: str, file: UploadFile = File(...),
                               name: str = Form(...), profile_url: str = Form('')):
    job = job_or_404(jid)
    if not job['approved'] or job['provider'] != 'chatgpt':
        raise HTTPException(409, 'Approve a ChatGPT search first')
    filename = file.filename or ''
    if not filename.lower().endswith('.pdf'):
        raise HTTPException(400, 'Choose an individual exported PDF')
    data = file.file.read(MAX_FILE + 1)
    try:
        text = extract_text(filename, data)
        candidate = CandidateInput(name=name, profile_url=profile_url, profile_text=text)
        hints = profile_pdf_hints(filename,text,pdf_annotation_urls(data))
        if hints['multiple_urls'] and not candidate.profile_url:
            raise HTTPException(400, 'Multiple LinkedIn URLs found. Enter the confirmed individual profile URL.')
        if hints['profile_url'] and candidate.profile_url and canonical_profile_url(candidate.profile_url) != hints['profile_url']:
            raise HTTPException(400,'The PDF profile URL does not match the selected candidate')
        if not candidate.profile_url and hints['profile_url']:
            candidate = candidate.model_copy(update={'profile_url':hints['profile_url']})
    except HTTPException:
        raise
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, 'Invalid PDF or candidate metadata: ' + type(exc).__name__)
    except Exception as exc:
        raise HTTPException(400, 'Could not extract this PDF: ' + type(exc).__name__)
    return save_pdf_analysis(jid, candidate, pdf_bytes=data)

@app.get('/api/jobs/{jid}/candidates/{cid}/pdf')
def candidate_pdf(jid: str, cid: str):
    data = store.get_candidate_pdf(jid, cid)
    if data is None:
        raise HTTPException(404, 'Original PDF not attached')
    # Download instead of executing active PDF content in the application's origin.
    record = next((r for r in store.candidates(jid) if r['id']==cid),None)
    filename = (record or {}).get('pdf_filename','candidate-profile.pdf')
    return Response(data, media_type='application/pdf',
                    headers={'Content-Disposition':"attachment; filename*=UTF-8''"+quote(filename,safe='')})

@source_locked
def save_pdf_analysis(jid, candidate, pdf_bytes=None, *, records=None, pdf_name=None):
    job = job_or_404(jid)
    if not job['approved'] or job['provider'] != 'chatgpt':
        raise HTTPException(409, 'Approve a ChatGPT search first')
    url = canonical_profile_url(candidate.profile_url) if candidate.profile_url else ''
    if candidate.profile_url and not url:
        raise HTTPException(400, 'Use a valid LinkedIn individual profile URL, or leave the URL blank')
    if not candidate.name.strip() or not candidate.profile_text.strip():
        raise HTTPException(400, 'Review the name and PDF text before analyzing')
    # The automatic path has already checked the file and text under SOURCE_LOCK.
    if records is None:
        records = store.candidates(jid, reconcile_pdfs=pdf_bytes is not None)
        if pdf_bytes is not None:
            repeated = existing_pdf(records, digest=hashlib.sha256(pdf_bytes).hexdigest(),
                                    url=url, content=profile_text_digest(candidate.profile_text))
            if repeated:
                return dict(decorate_record(repeated,source_state(job,records)), duplicate=True)
    existing = next((x for x in records
                     if url and canonical_profile_url(x['candidate'].get('profile_url', '')) == url), None)
    candidate = candidate.model_copy(update={'profile_url': url})
    if pdf_bytes is None and existing and existing.get('has_pdf'):
        # Pasted text must not detach or overwrite a stored original's evidence.
        return decorate_record(existing,source_state(job,records))
    # Preserve locally entered contact information; it is not used for scoring.
    if existing and existing['candidate'].get('email'):
        candidate = candidate.model_copy(update={'email': existing['candidate']['email']})
    started = datetime.now(timezone.utc)
    result = analyze_candidate(candidate, RoleAnalysis.model_validate(job['role']),
                               RoleSettings.model_validate(job['settings']),
                               job_provider(job),
                               source_kind='recruiter_pdf')
    if pdf_bytes is not None:  # Also timestamp PDFs uploaded manually.
        result['pdf_started_at'] = started.isoformat()
        result['pdf_finished_at'] = datetime.now(timezone.utc).isoformat()
    result['headline'] = existing.get('headline', '') if existing else ''
    if existing:
        origin = existing.get('acquired_via') or (existing.get('retrieval') or {}).get('source')
        if origin in ('connection','public'):
            result['acquired_via'] = origin
    result = preserve_initial(result,existing)
    key = ('linkedin.com' + urlsplit(url).path.rstrip('/') if url else
           hashlib.sha256(normalized(candidate.name+'\n'+candidate.profile_text).encode()).hexdigest())
    saved = store.save_candidate(jid, key, {'candidate': candidate.model_dump(), **result},
                                 pdf_bytes=pdf_bytes, preferred_pdf_filename=pdf_name)
    return decorate_record(saved,source_state(job,store.candidates(jid)))


@app.delete('/api/jobs/{jid}/candidates/{cid}')
@source_locked
def delete_candidate(jid:str,cid:str):
    job = job_or_404(jid)
    records = store.candidates(jid)
    record = next((r for r in records if r['id'] == cid),None)
    if record is None:
        raise HTTPException(404,'Candidate not found')
    url = canonical_profile_url(record['candidate'].get('profile_url',''))
    state = source_state(job,records)
    if url:
        state['registry'].pop(url,None)
        job['discovery'] = [x for x in job.get('discovery',[]) if canonical_profile_url(x.get('url','')) != url]
    job['sourcing'] = state
    store.delete_candidate(jid,cid)
    store.update_job(jid,job)
    return {'deleted':True,'source_stats':counts(state),'sourcing':state,'links':job.get('discovery',[])}


# The server, not a visiting computer, owns and controls this Chromium instance.
from .linkedin_account import ACCOUNT_VIEWER
from .public_reader import AccessStop, PublicReader
from .remote_browser import RemoteBrowser, RemoteBrowserError, PdfUnavailable, IncompleteProfile, InsufficientProfile, export_filename
# Keep the legacy unattended collector disconnected from the signed-in session.
# The manual viewer starts Chromium lazily and persists its own local profile.
REMOTE_BROWSER: RemoteBrowser | None = None
MANUAL_BROWSER = RemoteBrowser(ROOT, require_sign_in=True)


def manual_viewer():
    return REMOTE_BROWSER if REMOTE_BROWSER is not None else MANUAL_BROWSER

@app.exception_handler(RemoteBrowserError)
async def remote_browser_error(request: Request, exc: RemoteBrowserError):
    return JSONResponse({'detail':str(exc)}, status_code=409)

class BrowserOpen(Strict):
    candidate_id: str = Field(min_length=1)

class BrowserSession(Strict):
    session: str = Field(min_length=32, max_length=64)

class BrowserDownload(BrowserSession):
    outstanding_candidate_id: str | None = Field(default=None, min_length=1)

class BrowserInteraction(BrowserSession):
    action: Literal['click','scroll','type','key','login','profile','focus-email','focus-password','switch-tab']
    x: int = 0
    y: int = 0
    delta: int = 0
    text: str = Field(default='', max_length=2000)
    key: str = ''

class BrowserConfirm(BrowserSession):
    confirmed: Literal[True]

class LinkedInOpen(Strict):
    action: Literal['signin', 'switch', 'check']
    confirmed: bool = False


class LinkedInLogout(Strict):
    confirmed: Literal[True]


@app.post('/api/linkedin/status')
def linkedin_status():
    return manual_viewer().account('status')


@app.post('/api/linkedin/logout')
def linkedin_logout(body: LinkedInLogout):
    collection_job.require_browser()
    return manual_viewer().account('logout')


@app.post('/api/linkedin/browser/open')
def linkedin_open(body: LinkedInOpen):
    collection_job.require_browser()
    if body.action == 'switch' and not body.confirmed:
        raise HTTPException(400, 'Confirm signing out of the current LinkedIn account.')
    return manual_viewer().account(body.action)


@app.get('/api/linkedin/browser/screenshot')
def linkedin_screenshot(session: str):
    return Response(manual_viewer().screenshot(ACCOUNT_VIEWER, session), media_type='image/jpeg',
                    headers={'Cache-Control':'no-store'})


@app.post('/api/linkedin/browser/interact')
def linkedin_interact(body: BrowserInteraction):
    if body.action == 'profile':
        raise HTTPException(400, 'No candidate is open in this viewer.')
    return manual_viewer().interact(ACCOUNT_VIEWER, body.session, body.action, body.model_dump())


@app.post('/api/linkedin/browser/close')
def linkedin_close(body: BrowserSession):
    return manual_viewer().close(ACCOUNT_VIEWER, body.session)


# Connections are independent of jobs. Resolve names and destinations from the
# local CSV catalogue on every request, including after a pause or a list change.
CONNECTION_VIEWER = 'connection-viewer'
connection_visit = Lock()
collection_job = CollectionJob()


class ConnectionList(Strict):
    owner: str = Field(min_length=1, max_length=100)


class ConnectionTarget(ConnectionList):
    url: str = Field(min_length=1)
    name: str = Field(min_length=1)


class ConnectionCapture(ConnectionTarget):
    confirmed: Literal[True]
    preview_only: bool = False


@app.post('/api/connections/collection/plan')
def connection_plan(body: ConnectionList):
    with store.connect() as db:
        people = db.execute('''SELECT profile_url AS url,name FROM connections
                               WHERE owner=? ORDER BY name COLLATE NOCASE,profile_url''',
                            (body.owner,)).fetchall()
        if not people:
            raise HTTPException(404, 'This list is no longer available.')
        known = set()
        saved_contacts = set()
        for doc in retrieval.sources(db, ''):
            known.add(doc.url)
            if doc.source == 'connection':
                saved_contacts.add(doc.url)
        # Never visit a URL again just because a PDF is waiting for verification.
        pending = {connections.profile_link(row[0] or '') for row in db.execute('''
            SELECT json_extract(c.payload,'$.candidate.profile_url')
            FROM downloaded_pdfs d JOIN candidates c ON c.id=d.candidate_id
            WHERE d.analyzed_at IS NULL''')} - known
    return dict(total=len(people), pending=sum(p['url'] in pending for p in people),
                retests=[dict(p) for p in people if p['url'] in saved_contacts],
                items=[dict(p) for p in people if p['url'] not in known and p['url'] not in pending])


def connection_target(db, body):
    row = db.execute('''SELECT c.profile_url,c.name,c.imported_ns,t.saved FROM connections c
                        LEFT JOIN connection_text t USING(profile_url)
                        WHERE c.owner=? AND c.profile_url=? AND c.name=?''',
                     (body.owner, body.url, body.name)).fetchone()
    if not row or connections.profile_link(row['profile_url']) != row['profile_url']:
        raise HTTPException(409, 'Connection changed. Reopen the list to refresh it.')
    return row


@app.post('/api/connections/collection/capture')
def collect_connection(body: ConnectionCapture):
    collection_job.require_browser()
    return capture_connection(body)


def connection_file_exists(db, url):
    # Other searches can add files after the collection plan was built. Check
    # only file-backed candidates and load profile text only for matching URLs.
    rows = db.execute('''SELECT c.id, json_extract(c.payload,'$.candidate.profile_url'),
                                d.candidate_id IS NOT NULL AND d.analyzed_at IS NULL
                         FROM candidates c LEFT JOIN downloaded_pdfs d ON d.candidate_id=c.id
                         WHERE c.id IN (SELECT candidate_id FROM reviewed_pages
                                        UNION SELECT candidate_id FROM candidate_pdfs
                                        UNION SELECT candidate_id FROM downloaded_pdfs)''')
    for cid, link, pending in rows:
        if connections.profile_link(link or '') == url:
            if pending or any(retrieval.sources(db, '', 'candidate:' + cid)):
                return True
    return False


@app.post('/api/public/connections/plan')
def public_plan(body: ConnectionList):
    plan = connection_plan(body)
    with store.connect() as db:
        restricted = {r[0] for r in db.execute('SELECT profile_url FROM public_restrictions')}
    plan['restricted'] = [p for p in plan['items'] if p['url'] in restricted]
    plan['items'] = [p for p in plan['items'] if p['url'] not in restricted]
    return plan


@app.post('/api/public/connections/capture')
def public_capture(body: ConnectionCapture):
    collection_job.require_browser()
    try:
        with PublicReader() as reader:
            return capture_connection(body, reader=reader)
    except AccessStop as exc:
        return dict(status='blocked', reason=str(exc), first_view=exc.view)


def capture_connection(body, *, background=False, reader=None):
    if not connection_visit.acquire(blocking=False):
        raise HTTPException(409, 'Another connection is being collected.')
    try:
        with store.connect() as db:
            row = connection_target(db, body)
            if body.preview_only and not row['saved']:
                raise HTTPException(409, 'Saved text changed. Reopen the profile to review it.')
            if not body.preview_only and (row['saved'] or ((background or reader is not None) and connection_file_exists(db, body.url))):
                return dict(status='already_saved')
        try:
            if reader is None:
                captured = REMOTE_BROWSER.collect_connection(row['name'], row['profile_url'])
            else:
                captured = reader.read(row['name'], row['profile_url'], preview=not background)
                if captured['status'] == 'restricted':
                    if not body.preview_only:
                        with store.connect() as db:
                            db.execute('BEGIN IMMEDIATE')
                            latest = connection_target(db, body)
                            if latest['imported_ns'] != row['imported_ns']:
                                raise HTTPException(409, 'List changed. Refresh the list.')
                            if latest['saved'] or connection_file_exists(db, body.url):
                                return dict(status='already_saved')
                            db.execute('INSERT OR REPLACE INTO public_restrictions(profile_url,reason) VALUES (?,?)',
                                       (body.url, captured['reason']))
                    return captured
        except IncompleteProfile as exc:
            if reader is not None or not background:
                raise
            with store.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                latest = connection_target(db, body)
                if latest['imported_ns'] != row['imported_ns']:
                    raise HTTPException(409, 'List changed during collection. Refresh the list.')
                if latest['saved'] or connection_file_exists(db, body.url):
                    return dict(status='already_saved')
                if not isinstance(exc, InsufficientProfile):
                    raise
                connections.record_removal(db, body, str(exc))
            return dict(status='removed')
        text = captured['text'].strip()
        if not text or len(text.encode()) > MAX_FILE:
            raise HTTPException(409, 'Profile text is empty or too large.')
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if connection_target(db, body)['imported_ns'] != row['imported_ns']:
                raise HTTPException(409, 'List changed during collection. Refresh the list.')
            if (background or reader is not None) and not body.preview_only and connection_file_exists(db, body.url):
                return dict(status='already_saved')
            coverage = {'details': captured['details']}
            if reader is not None:
                coverage.update({k:captured[k] for k in ('first_view', 'after_view', 'dismissed') if k in captured})
            if captured.get('totals'):
                coverage['totals'] = captured['totals']
            if body.preview_only:
                return dict(status='preview', text=text, **coverage)
            db.execute('DELETE FROM public_restrictions WHERE profile_url=?', (body.url,))
            added = db.execute('INSERT OR IGNORE INTO connection_text(profile_url,text) VALUES (?,?)',
                               (row['profile_url'], text)).rowcount
        return dict(status='saved' if added else 'already_saved', **coverage)
    finally:
        connection_visit.release()


class StartCollection(ConnectionList):
    confirmed: Literal[True]
    expected: int = Field(ge=1)


class CollectionAction(Strict):
    id: str
    action: Literal['pause','resume','skip','stop','dismiss']


@app.post('/api/connections/collection/start')
def start_collection(body: StartCollection):
    plan = connection_plan(body)
    if len(plan['items']) != body.expected:
        raise HTTPException(409, 'The list changed. Reopen collection and check the updated count.')
    def visit(person):
        return capture_connection(ConnectionCapture(owner=body.owner, **person, confirmed=True), background=True)
    return collection_job.start(body.owner, plan['items'], visit)


@app.post('/api/public/connections/start')
def start_public_collection(body: StartCollection):
    plan = public_plan(body)
    if len(plan['items']) != body.expected:
        raise HTTPException(409, 'List changed. Refresh the count before starting.')
    def visit(person, reader):
        return capture_connection(ConnectionCapture(owner=body.owner, **person, confirmed=True),
                                  background=True, reader=reader)
    return collection_job.start(body.owner, plan['items'], visit, session_factory=PublicReader)


@app.get('/api/public/connections/stopped-view')
def public_stopped_view(run_id: str):
    return collection_job.stopped_view(run_id)


@app.get('/api/public/connections/status')
@app.get('/api/connections/collection/status')
def collection_status(details: bool = False):
    return collection_job.status(details)


@app.post('/api/public/connections/control')
@app.post('/api/connections/collection/control')
def collection_control(body: CollectionAction):
    return collection_job.control(body.id, body.action)


@app.post('/api/connections/browser/open')
def connection_open(body: ConnectionTarget):
    collection_job.require_browser()
    with store.connect() as db:
        row = connection_target(db, body)
    return REMOTE_BROWSER.open(CONNECTION_VIEWER, row['profile_url'], row['name'], row['profile_url'])


@app.get('/api/connections/browser/screenshot')
def connection_screenshot(session: str):
    return Response(REMOTE_BROWSER.screenshot(CONNECTION_VIEWER, session), media_type='image/jpeg',
                    headers={'Cache-Control':'no-store'})


@app.post('/api/connections/browser/interact')
def connection_interact(body: BrowserInteraction):
    return REMOTE_BROWSER.interact(CONNECTION_VIEWER, body.session, body.action, body.model_dump())


@app.post('/api/connections/browser/close')
def connection_close(body: BrowserSession):
    return REMOTE_BROWSER.close(CONNECTION_VIEWER, body.session)


def browser_job(jid):
    job = job_or_404(jid)
    if not job['approved'] or job['provider'] != 'chatgpt':
        raise HTTPException(409,'Approve a ChatGPT job first.')
    return job

def browser_candidate(jid, cid):
    return next((r for r in store.candidates(jid) if r['id'] == cid), None)

class ConnectionProfile(Strict):
    url: str = Field(min_length=1, max_length=2048)


def pending_connection(jid, url):
    person = pdf_inbox_people(jid, connections.Filters()).get(url)
    if not person:
        raise HTTPException(404, 'Connection no longer available.')
    if person['status'] != 'missing':
        raise HTTPException(409, 'This profile is already saved. Refresh the list.')
    return person


@app.post('/api/jobs/{jid}/browser/connection')
def open_connection_pdf(jid: str, body: ConnectionProfile):
    collection_job.require_browser()
    browser_job(jid)
    person = pending_connection(jid, body.url)
    return manual_viewer().open(jid, 'connection:' + body.url, person['name'], body.url)


@app.post('/api/jobs/{jid}/browser/open')
def browser_open(jid: str, body: BrowserOpen):
    collection_job.require_browser()
    browser_job(jid)
    record = browser_candidate(jid, body.candidate_id)
    if record is None:
        raise HTTPException(404,'Candidate not found.')
    c = record['candidate']
    if not c.get('profile_url'):
        raise HTTPException(400,'No LinkedIn URL for this candidate.')
    return manual_viewer().open(jid, record['id'], c['name'], c['profile_url'])

@app.get('/api/jobs/{jid}/browser/screenshot')
def browser_screenshot(jid: str, session: str):
    browser_job(jid)
    return Response(manual_viewer().screenshot(jid, session), media_type='image/jpeg',
                    headers={'Cache-Control':'no-store'})

@app.post('/api/jobs/{jid}/browser/interact')
def browser_interact(jid: str, body: BrowserInteraction):
    browser_job(jid)
    return manual_viewer().interact(jid, body.session, body.action, body.model_dump())

def browser_pdf_evidence(data, filename, expected_url, expected_name):
    """Check exported identity before attaching it to an existing scored lead."""
    from .pdf_profiles import profile_pdf_hints, pdf_annotation_urls, pdf_header_name, identity_key
    text = extract_text(filename, data)
    hints = profile_pdf_hints(filename, text, pdf_annotation_urls(data))
    header = pdf_header_name(data)
    if hints['multiple_urls']:
        raise RemoteBrowserError('Export mentions multiple LinkedIn profiles. Import manually after checking identity.')
    if hints['profile_url'] and canonical_profile_url(hints['profile_url']) != canonical_profile_url(expected_url):
        raise RemoteBrowserError('Export identifies a different LinkedIn URL. No PDF was attached.')
    # Matching URL is independently sufficient. Conflicting visible headers
    # require a human check instead of a silent reassignment.
    header_matches = bool(header and identity_key(header) == identity_key(expected_name))
    confident = bool(hints['profile_url'] and (not header or header_matches)) or header_matches
    return text, confident

class BrowserPage(BrowserSession):
    outstanding_candidate_id: str = Field(min_length=1)


@app.post('/api/jobs/{jid}/public-text')
def retired_public_text(jid: str):
    # Stop old tabs before they can open a separate signed-out browser.
    raise HTTPException(410, 'Reload this search. Sign in to LinkedIn, then use Open profile and Save PDF.')


@app.post('/api/jobs/{jid}/browser/page')
def browser_page(jid: str, body: BrowserPage):
    browser_job(jid)
    cid = body.outstanding_candidate_id
    record = browser_candidate(jid, cid)
    if not record:
        raise HTTPException(404,'Candidate not found.')
    person = record['candidate']
    try:
        captured = REMOTE_BROWSER.capture_profile(jid, body.session, cid, person['name'], person['profile_url'])
    except IncompleteProfile as exc:
        return {'status':'unavailable', 'reason':str(exc)}
    if len(captured['text'].encode()) > MAX_FILE:
        raise HTTPException(400,'Profile text exceeds the file size limit.')
    saved = store.queue_page(jid, cid, captured['text'])
    try:
        REMOTE_BROWSER.close(jid, body.session)
        closed = True
    except Exception:
        closed = False
    return {'status':'downloaded' if saved else 'already_saved', 'candidate_id':cid,
            'closed':closed, 'items':store.downloaded_pdfs(jid), 'details':captured['details']}


# Save PDF is download-only: NO extraction or model calls before explicit batch selection.
@app.post('/api/jobs/{jid}/browser/download')
def browser_download(jid: str, body: BrowserDownload):
    browser_job(jid)
    expected = body.outstanding_candidate_id
    if expected is not None and REMOTE_BROWSER is None:
        raise HTTPException(403, 'Open one profile and choose Save PDF.')
    try:
        downloaded = manual_viewer().export(jid, body.session)
    except PdfUnavailable:
        if expected is None:
            raise
        return {'status':'unavailable'}  # Batch caller closes this tab.
    if expected is not None and expected != downloaded['candidate_id']:
        raise HTTPException(409,'Server browser candidate changed. No PDF was saved.')
    cid = downloaded['candidate_id']
    connection = None
    if cid.startswith('connection:'):
        url = cid.removeprefix('connection:')
        person = pending_connection(jid, url)
        cid = person['candidate_id']
        if not cid:
            connection = (url, person['name'], url)
    elif not browser_candidate(jid, cid):
        raise HTTPException(404,'Candidate was removed during export.')
    try:
        saved = store.queue_downloaded_pdf(
            jid, cid, downloaded['filename'], downloaded['data'],
            only_if_missing=expected is not None or REMOTE_BROWSER is None, connection=connection)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    # The original bytes are durable before touching the tab. A browser-close
    # failure must not turn a saved PDF into a misleading "download failed".
    closed = True
    try:
        manual_viewer().close(jid, body.session)
    except Exception:
        closed = False
    # Send an authoritative snapshot in the SAME successful response. The UI
    # can update immediately even if a later GET /downloads request fails.
    items = store.downloaded_pdfs(jid)
    if saved is None:
        return {'status':'already_saved','candidate_id':cid,'closed':closed,'items':items}
    return {'status':'downloaded','queue_status':saved['status'],
            'candidate_id':saved['candidate_id'],'filename':saved['filename'],
            'duplicate':saved['duplicate'],'closed':closed,'items':items,
            'queue_count':len(items)}


# Old clients also download only; never silently invoke ChatGPT.
@app.post('/api/jobs/{jid}/browser/save')
def browser_save(jid: str, body: BrowserSession):
    return browser_download(jid, BrowserDownload(session=body.session))


@app.post('/api/jobs/{jid}/browser/confirm')
def browser_confirm(jid: str, body: BrowserConfirm):
    raise HTTPException(409,'Choose downloaded PDFs in Stage 4 for batch analysis.')


def pdf_inbox_people(jid, filters):
    """Match the selected connection list against files already in this search."""
    with store.connect() as db:
        db.execute('BEGIN')
        people = {}
        where, args, _ = connections.filtered(db, filters, filters.needs_pdf)
        for url, name in db.execute('SELECT profile_url,min(name) FROM connections' +
                                    where + ' GROUP BY profile_url ORDER BY min(name) COLLATE NOCASE', args):
            if connections.profile_link(url) == url:
                people[url] = dict(url=url, name=name, status='missing', candidate_id=None)
        rows = db.execute("""SELECT c.id,json_extract(c.payload,'$.candidate.name'),
                      json_extract(c.payload,'$.candidate.profile_url'),
                      CASE WHEN d.candidate_id IS NOT NULL AND d.analyzed_at IS NULL THEN 'pending'
                           WHEN d.candidate_id IS NOT NULL OR p.candidate_id IS NOT NULL THEN 'analyzed'
                           WHEN t.candidate_id IS NOT NULL THEN 'page'
                           ELSE 'missing' END
                 FROM candidates c LEFT JOIN downloaded_pdfs d ON d.candidate_id=c.id
                 LEFT JOIN candidate_pdfs p ON p.candidate_id=c.id
                 LEFT JOIN reviewed_pages t ON t.candidate_id=c.id
                 WHERE c.job_id=? ORDER BY c.rowid""", (jid,))
        for cid, name, link, status in rows:
            url = connections.profile_link(link or '')
            if url in people and people[url]['status'] == 'missing':
                people[url] = dict(url=url, name=name, status=status, candidate_id=cid)
        return people


@app.post('/api/jobs/{jid}/connection-pdfs')
@source_locked
def pdf_inbox(jid: str,
              owner: str = Form('',max_length=100), query: str = Form('',max_length=250),
              needs_pdf: bool = Form(False), file: UploadFile | None = File(None)):
    """Local import only. Never fetch a profile or run an assessment here."""
    browser_job(jid)
    filters = connections.Filters(owner=owner, query=query, needs_pdf=needs_pdf)
    people = pdf_inbox_people(jid, filters)
    if file is None:
        return {'people':list(people.values())}
    data = file.file.read(20_000_001)
    if len(data)>20_000_000 or not data.startswith(b'%PDF-') or not (file.filename or '').lower().endswith('.pdf'):
        raise HTTPException(400, 'Choose a PDF of 20 MB or less.')
    try:
        text = extract_text('profile.pdf',data)
        hints = profile_pdf_hints('profile.pdf',text,pdf_annotation_urls(data))
        header = pdf_header_name(data)
    except Exception:
        raise HTTPException(400, 'Cannot read this PDF. Check that it is complete and unlocked.')
    url = connections.profile_link(hints['profile_url'] or '')
    if not text.strip() or not url or hints['multiple_urls']:
        raise HTTPException(409, 'Need readable text and one LinkedIn profile URL. Check the file manually.')
    person = people.get(url)
    if not person:
        raise HTTPException(409, 'The PDF profile URL is outside the selected list.')
    if person['status'] != 'missing':
        return dict(person, duplicate=True)
    if header and identity_key(header) != identity_key(person['name']):
        raise HTTPException(409, 'The PDF name differs from the profile. Check the identity manually.')
    cid = person['candidate_id']
    # Keep the spelling used by the PDF for the stricter review-time identity check.
    pdf_url = canonical_profile_url(hints['profile_url'])
    if cid:
        lead = browser_candidate(jid, cid)
        if not lead or canonical_profile_url(lead['candidate']['profile_url']) != pdf_url:
            raise HTTPException(409, 'The URL differs from the existing lead. Check it before importing manually.')
    try:
        queued = store.queue_downloaded_pdf(jid, cid, export_filename(person['name']), data,
            only_if_missing=True, connection=None if cid else (url,person['name'],pdf_url))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if not queued:
        raise HTTPException(409, 'Already saved. Reopen the PDF list to refresh.')
    return dict(person, candidate_id=queued['candidate_id'], status='pending', duplicate=False)


@app.get('/api/jobs/{jid}/downloads')
def list_downloaded_pdfs(jid: str):
    browser_job(jid)
    return {'items':store.downloaded_pdfs(jid)}


@app.get('/api/jobs/{jid}/downloads/{cid}/pdf')
def download_queued_pdf(jid: str, cid: str):
    browser_job(jid)
    queued = store.get_downloaded_pdf(jid, cid)
    if queued is None:
        raise HTTPException(404,'Downloaded PDF not found')
    return Response(queued['data'], media_type='application/pdf',
                    headers={'Content-Disposition':
                             "attachment; filename*=UTF-8''"+
                             quote(queued['filename'],safe='')})


class DownloadAnalyze(Strict):
    authorized: Literal[True]
    confirmed: bool = False


@app.post('/api/jobs/{jid}/downloads/{cid}/analyze')
@source_locked
def analyze_downloaded_pdf(jid: str, cid: str, body: DownloadAnalyze):
    browser_job(jid)
    queued = store.get_downloaded_pdf(jid, cid)
    if queued is None:
        raise HTTPException(404,'Downloaded PDF not found')
    if queued['status']=='analyzed':
        return {'status':'already_analyzed','filename':queued['filename']}
    candidate = queued['candidate']
    text, confident = browser_pdf_evidence(
        queued['data'], queued['filename'],
        candidate.get('profile_url',''), candidate['name'])
    if not confident and not body.confirmed:
        return {'status':'review','filename':queued['filename'],
                'reason':'PDF identity is ambiguous. Review the saved PDF and '
                         'check Confirm identity before analyzing.'}
    attempt = store.begin_pdf_attempt(cid, queued['sha256'])
    outcome = 'failed'
    try:
        record = save_pdf_analysis(jid, CandidateInput(
            name=candidate['name'], profile_url=candidate.get('profile_url',''),
            profile_text=text), pdf_bytes=queued['data'], pdf_name=queued['filename'])
        if not store.mark_download_analyzed(jid, cid, queued['sha256']):
            raise HTTPException(409,'PDF was replaced during analysis. Review the download queue.')
        outcome = 'duplicate' if record.get('duplicate') else 'analyzed'
    finally:
        store.finish_pdf_attempt(attempt, outcome)
    return {'status':outcome,
            'filename':queued['filename'], 'score':record.get('score'),
            'record':record}


@app.post('/api/jobs/{jid}/browser/close')
def browser_close(jid: str, body: BrowserSession):
    browser_job(jid)
    return manual_viewer().close(jid, body.session)


# Manual HTML import. The server parses the uploaded bytes once and discards
# the markup. Only reviewed text can enter the pending analysis queue.
@app.post('/api/jobs/{jid}/pages/preview')
def preview_saved_page(jid: str, file: UploadFile = File(...)):
    from .saved_pages import preview_page_text
    browser_job(jid)
    if Path(file.filename or '').suffix.lower() not in {'.html','.htm'}:
        raise HTTPException(400, 'Choose a saved HTML page.')
    data = file.file.read(MAX_FILE + 1)
    if len(data)>MAX_FILE:
        raise HTTPException(400,'File exceeds the 20 MB upload limit.')
    try:
        return preview_page_text(data)
    except UnicodeError:
        raise HTTPException(400,'Save the page with UTF-8 encoding.')
    except (ValueError,AssertionError) as exc:
        raise HTTPException(400,str(exc) if isinstance(exc,ValueError) else 'Invalid HTML file.')


class ReviewedPage(Strict):
    text: str = Field(min_length=1, max_length=MAX_FILE)
    profile_url: str = ''
    confirmed: Literal[True]


@app.post('/api/jobs/{jid}/pages/{cid}')
@source_locked
def queue_saved_page(jid: str, cid: str, body: ReviewedPage):
    browser_job(jid)
    record = browser_candidate(jid,cid)
    if not record:
        raise HTTPException(404,'Candidate not found.')
    if body.profile_url and canonical_profile_url(body.profile_url) != canonical_profile_url(
            record['candidate'].get('profile_url','')):
        raise HTTPException(409,'This page identifies a different LinkedIn profile.')
    if not store.queue_page(jid,cid,body.text):
        raise HTTPException(409,'This candidate already has a PDF or saved page. Refresh the list.')
    return {'items':store.downloaded_pdfs(jid)}


@app.get('/api/jobs/{jid}/pages/{cid}/text')
def page_text(jid: str, cid: str):
    browser_job(jid)
    page = store.reviewed_page(jid,cid)
    if not page:
        raise HTTPException(404,'Saved text not found.')
    return Response(page['text'],media_type='text/plain',
                    headers={'Content-Disposition':'attachment; filename="profile.txt"'})


class PageAnalyze(Strict):
    authorized: Literal[True]
    sha256: str


@app.post('/api/jobs/{jid}/pages/{cid}/analyze')
@source_locked
def analyze_saved_page(jid: str, cid: str, body: PageAnalyze):
    import json
    job = browser_job(jid)
    page = store.reviewed_page(jid,cid)
    if not page or page['sha256'] != body.sha256:
        raise HTTPException(409,'The source changed. Refresh the list before analyzing.')
    if page['analyzed_at']:
        return {'status':'already_analyzed'}
    previous = json.loads(page['payload'])
    person = previous['candidate']
    candidate = CandidateInput(name=person['name'],profile_url=person.get('profile_url',''),
                               profile_text=page['text'])
    attempt = store.begin_pdf_attempt(cid,body.sha256)
    outcome = 'failed'
    try:
        result = analyze_candidate(candidate,RoleAnalysis.model_validate(job['role']),
                                   RoleSettings.model_validate(job['settings']),
                                   job_provider(job),source_kind='reviewed_page')
        payload = {**previous, **preserve_initial(result,previous),
                   'candidate':{**person,'profile_text':page['text']}}
        if not store.save_page_result(jid,cid,body.sha256,payload):
            raise HTTPException(409,'The source changed during analysis. Check the saved files.')
        outcome = 'analyzed'
        return {'status':outcome,'score':result['score']}
    finally:
        store.finish_pdf_attempt(attempt,outcome)


@app.get('/api/jobs/{jid}/report.zip')
@source_locked
def recruiter_report(jid: str):
    from fastapi.responses import StreamingResponse
    from starlette.background import BackgroundTask
    from .recruiter_report import package
    job = browser_job(jid)
    try:
        data, filename = package(jid,job)
    except ValueError as exc:
        raise HTTPException(409,str(exc))
    return StreamingResponse(iter(lambda:data.read(256*1024),b''),media_type='application/zip',
        headers={'Content-Disposition':f'attachment; filename="{filename}"'},
        background=BackgroundTask(data.close))


@app.get('/api/jobs/{jid}/report.xlsx')
@source_locked
def recruiter_workbook(jid: str):
    from .recruiter_report import report_data, excel_report
    job = browser_job(jid)
    try:
        title, rows, context, when = report_data(jid, job)
    except ValueError as exc:
        raise HTTPException(409,str(exc))
    data = excel_report(title, rows, context, include_files=False)
    return Response(data, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition':f'attachment; filename="Candidates-{when:%Y-%m-%d-%H%M}.xlsx"'})


@app.exception_handler(embeddings.EmbeddingError)
async def embedding_error(request, exc):
    return JSONResponse({'detail': str(exc)}, status_code=503)


@app.post('/api/connections/index')
def index_saved_connections():
    remaining = retrieval.prepare_downloads('', browser_pdf_evidence, team_only=True)
    if remaining:
        return dict(complete=False, pending_pdfs=remaining)
    return retrieval.index_connections()


@app.post('/api/jobs/{jid}/saved/index')
def index_reviewed_public(jid: str):
    browser_job(jid)
    return retrieval.index_reviewed_public(jid)


@app.post('/api/jobs/{jid}/saved/search')
def search_saved(jid: str, options: retrieval.Search):
    import sqlite3
    job = browser_job(jid)
    try:
        enabled = not options.limits or options.limits.connections or options.limits.public
        remaining = retrieval.prepare_downloads(jid, browser_pdf_evidence) if enabled else 0
        if remaining:
            return dict(complete=False, pending_pdfs=remaining)
        result = retrieval.search(jid, job['role'], options)
        if result['complete'] and options.combined:
            with SOURCE_LOCK:
                current = browser_job(jid)
                if current['role'] != job['role']:
                    raise HTTPException(409, 'The requirements changed. Resume the search.')
                current['saved_first'] = {k:result[k] for k in ('total','missing','unverified')}
                if options.limits:
                    current['saved_limits'] = options.limits.model_dump()
                else:
                    current['saved_first']['limit'] = options.limit
                with store.connect() as db:
                    import json
                    retrieval.save_matches(db, jid, result['items'])
                    db.execute('UPDATE jobs SET payload=? WHERE id=?',(json.dumps(current,ensure_ascii=False),jid))
                    result['items'] = retrieval.pending_matches(db, jid)
        return result
    except sqlite3.IntegrityError:
        raise HTTPException(409, 'Saved profiles changed. Refresh the search.')


@app.post('/api/jobs/{jid}/saved/analyze')
@source_locked
def analyze_retrieved(jid: str, selected: retrieval.Selection):
    from uuid import uuid4
    if not selected.authorized:
        raise HTTPException(400, 'Confirm permission to analyze this profile.')
    job = browser_job(jid)
    with store.connect() as db:
        db.execute('BEGIN')
        doc, passages, model = retrieval.resolve(db, jid, job['role'], selected)
        vector_id = db.execute('SELECT vector_id FROM profile_vector_sources WHERE source_key=?',
                               (doc.key,)).fetchone()[0]
        if vector_id in retrieval.reviewed_ids(db, jid):
            return dict(status='already_saved')
    records = store.candidates(jid)
    existing = next((r for r in records if connections.profile_link(
        r['candidate'].get('profile_url', '')) == doc.url), None)
    if existing and any(f['candidate_id'] == existing['id'] for f in store.downloaded_pdfs(jid)):
        return dict(status='already_saved')
    state = source_state(job, records)
    url = next((u for u in state['registry'] if connections.profile_link(u) == doc.url), doc.url)
    if add_source(state, url, 'internal') == 'limit':
        raise HTTPException(409, 'Internal profile limit reached. Adjust the limit under Advanced settings.')
    job['sourcing'] = state
    candidate = doc.candidate()
    if existing and existing['candidate'].get('email'):
        candidate = candidate.model_copy(update={'email':existing['candidate']['email']})
    started = datetime.now(timezone.utc).isoformat()
    result = analyze_candidate(candidate, RoleAnalysis.model_validate(job['role']),
                               RoleSettings.model_validate(job['settings']), job_provider(job),
                               source_kind='reviewed_page', retrieved=passages)
    finished = datetime.now(timezone.utc).isoformat()
    payload = dict(preserve_initial(result, existing), candidate=candidate.model_dump(),
                   retrieval=dict(model=model, vector_id=vector_id, source=doc.source, origin=doc.origin, saved=doc.date, fingerprint=doc.digest()))
    cid = existing['id'] if existing else str(uuid4())
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        retrieval.resolve(db, jid, job['role'], selected)
        if db.execute('''SELECT 1 FROM downloaded_pdfs WHERE candidate_id=?
                      UNION ALL SELECT 1 FROM candidate_pdfs WHERE candidate_id=?
                      UNION ALL SELECT 1 FROM reviewed_pages WHERE candidate_id=?''',(cid,cid,cid)).fetchone():
            raise HTTPException(409, 'A profile was collected during review. Refresh the search.')
        retrieval.save_review(db, jid, cid, payload, job, started, finished)
    return dict(status='analyzed', id=cid, score=result['score'])
