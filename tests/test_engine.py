import json
from io import BytesIO
from urllib.parse import urlsplit, parse_qs
import httpx
import pytest
from fastapi.testclient import TestClient
from docx import Document
from recruiting.app import app
from recruiting.sample import DEMO_JD, DEMO_CANDIDATES
from recruiting.provider import Provider, ModelError
from recruiting.schemas import CandidateInput, RoleSettings, RoleAnalysis, ProfileAnalysis
from recruiting.engine import analyze_role, analyze_candidate, candidate_source, demo_profile

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'test.sqlite3'))
    with TestClient(app) as c:
        yield c


def new_job(c):
    r=c.post('/api/jobs',json={'jd':DEMO_JD,'settings':{},'provider':'demo'})
    assert r.status_code==200,r.text
    return r.json()


def approve(c,j):
    r=c.post(f'/api/jobs/{j["id"]}/approve',json={'terms':{'terms':j['role']['search_terms']}})
    assert r.status_code==200,r.text
    return r.json()


def test_full_demo(client,monkeypatch):
    def forbid_network(*a,**kw):
        raise AssertionError('Demo mode must not make outbound HTTP calls')
    monkeypatch.setattr(httpx.Client,'post',forbid_network)
    # TestClient derives from httpx.Client, so use request() for local endpoints.
    c=client
    demo=c.get('/api/demo').json()
    j=c.request('POST','/api/jobs',json={'jd':demo['jd'],'settings':{},'provider':'demo'}).json()
    path=f'/api/jobs/{j["id"]}'
    assert c.request('POST',path+'/candidates',json=demo['candidates'][0]).status_code==409
    j=c.request('POST',path+'/approve',json={'terms':{'terms':j['role']['search_terms']}}).json()
    assert parse_qs(urlsplit(j['search_url']).query)['keywords']==['"project manager" AND "fintech" AND "payments"']
    records=[c.request('POST',path+'/candidates',json=x).json() for x in demo['candidates']]
    assert [r['score'] for r in records]==[100,60,10]
    assert [x['status'] for x in records[2]['analysis']['languages']]==['not_stated','inferred']
    assert records[0]['analysis']['current']['company']=='Example Payments'
    assert records[0]['analysis']['previous']['company']=='Example Software'
    assert len(c.get(path+'/candidates').json())==3
    duplicate=c.request('POST',path+'/candidates',json=demo['candidates'][0]).json()
    assert duplicate['id']==records[0]['id']
    assert len(c.get(path+'/candidates').json())==3
    assert c.delete(path+'/candidates/'+duplicate['id']).status_code==200
    assert len(c.get(path+'/candidates').json())==2
    assert c.delete(path).status_code==200
    assert c.get(path).status_code==404
    assert c.get('/api/jobs').json()==[]


def test_reject_demo_real_data(client):
    assert client.post('/api/jobs',json={'jd':'A real JD','settings':{},'provider':'demo'}).status_code==502
    j=approve(client,new_job(client))
    assert client.post(f'/api/jobs/{j["id"]}/candidates',json={'name':'Somebody','profile_text':'A real profile'}).status_code==400


def test_document_uploads(client):
    r=client.post('/api/extract',files={'file':('jd.txt',DEMO_JD.encode(),'text/plain')})
    assert r.json()['text']==DEMO_JD
    b=BytesIO();doc=Document();doc.add_paragraph('Fintech Project Manager');doc.add_table(rows=1,cols=1).cell(0,0).text='Payments';doc.save(b)
    r=client.post('/api/extract',files={'file':('jd.docx',b.getvalue())})
    assert r.json()['text']=='Fintech Project Manager\nPayments'
    assert client.post('/api/extract',files={'file':('bad.exe',b'bad')}).status_code==400


def test_guardrails(client):
    r=client.get('/')
    assert r.status_code==200
    assert "connect-src 'self'" in r.headers['content-security-policy']
    assert client.post('/api/jobs',headers={'Origin':'https://untrusted.example'},json={}).status_code==403
    assert client.get('/',headers={'Host':'external.example'}).status_code==400
    with pytest.raises(ValueError): CandidateInput(name='Test',profile_text='text',profile_url='javascript:alert(1)')


def test_provider_contract_and_verified_evidence(monkeypatch):
    from recruiting import chatgpt_auth
    monkeypatch.setattr(chatgpt_auth,'access_token',lambda:'oauth-test-token')
    settings=RoleSettings();role=analyze_role(DEMO_JD,settings,Provider('demo'))
    cand=CandidateInput(**DEMO_CANDIDATES[0]);profile=demo_profile(cand,role,settings,candidate_source(cand)).model_dump()
    profile['evidence'][0]['quote']='invented quote';profile['languages'][0]['quote']='invented language claim'
    outputs=[role.model_dump(),profile];requests=[]
    def respond(req):
        requests.append(req);payload=json.loads(req.content)
        assert req.url.host=='api.openai.com'
        assert req.headers['Authorization']=='Bearer oauth-test-token'
        assert payload['store'] is False and payload['stream'] is True
        assert payload['text']['format']['strict'] is True
        events=[{'type':'response.output_text.delta','delta':json.dumps(outputs.pop(0))},{'type':'response.completed'}]
        return httpx.Response(200,text=''.join('data: '+json.dumps(e)+'\n\n' for e in events),headers={'content-type':'text/event-stream'})
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        provider=Provider('chatgpt',client=c,model='gpt-6.2-sol')
        real_role=analyze_role(DEMO_JD,settings,provider)
        result=analyze_candidate(cand,real_role,settings,provider)
        assert result['score']==70
        assert result['analysis']['evidence'][0]['status']=='not_stated'
        assert result['analysis']['languages'][0]['status']=='not_stated'
    assert len(requests)==2


def test_bad_jd_quote_rejected():
    settings=RoleSettings()
    role=analyze_role(DEMO_JD,settings,Provider('demo'))
    role.criteria[0].jd_evidence='invented requirement'
    class Fake:
        mode='ollama'
        def generate(self,*args):return role
    with pytest.raises(ModelError):analyze_role(DEMO_JD,settings,Fake())


def test_bilingual_groups_and_language_setting():
    from recruiting.engine import search_query
    assert search_query(['Project Manager OR プロジェクトマネージャー', 'banking OR 金融', 'delivery']) == '("Project Manager" OR "プロジェクトマネージャー") AND ("banking" OR "金融") AND "delivery"'
    assert RoleSettings().output_language == 'English'
    assert RoleSettings(output_language='Japanese').output_language == 'Japanese'
    with pytest.raises(ValueError):
        RoleSettings(output_language='French')


def test_public_search_cited_links_only(monkeypatch):
    from recruiting import chatgpt_auth
    monkeypatch.setattr(chatgpt_auth, 'access_token', lambda: 'oauth-test-token')
    def respond(req):
        body = json.loads(req.content)
        assert req.url.host == 'api.openai.com'
        assert body['tools'][0]['type'] == 'web_search'
        assert body['tools'][0]['external_web_access'] is False
        assert body['tools'][0]['filters']['allowed_domains'] == ['linkedin.com']
        assert body['tool_choice'] == 'required'
        assert body['store'] is False and body['stream'] is True
        assert req.headers['Authorization'] == 'Bearer oauth-test-token'
        annotations = [
            {'type':'url_citation','url':'https://jp.linkedin.com/in/example/?tracking=123','title':'Example Person'},
            {'type':'url_citation','url':'https://www.linkedin.com/in/example/','title':'Example Person'},
            {'type':'url_citation','url':'https://www.linkedin.com/company/example/','title':'Company'},
            {'type':'url_citation','url':'https://linkedin.com.evil.test/in/example/','title':'Invalid'},
        ]
        event = {'type':'response.completed','response':{'output':[{'content':[{'text':'https://www.linkedin.com/in/not-cited/','annotations':annotations}]}]}}
        return httpx.Response(200,text='data: '+json.dumps(event)+'\n\n')
    with httpx.Client(transport=httpx.MockTransport(respond)) as c:
        result = Provider('chatgpt', client=c, model='test').discover('PM', 'Japan', 'Tokyo', 'English')
        assert result == [{'url':'https://www.linkedin.com/in/example/','title':'Example Person'}]


def test_discovery_rejects_demo(client):
    j=approve(client,new_job(client))
    assert client.post(f'/api/jobs/{j["id"]}/discover').status_code==400


def test_discovery_never_falls_back_to_live_access(monkeypatch):
    from recruiting import chatgpt_auth
    monkeypatch.setattr(chatgpt_auth, 'access_token', lambda: 'oauth-test-token')
    requests = []
    def respond(req):
        requests.append(req)
        assert req.url.host == 'api.openai.com'
        assert json.loads(req.content)['tools'][0]['external_web_access'] is False
        return httpx.Response(400, json={'error': 'unsupported tool configuration'})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ModelError, match='No live browsing'):
            Provider('chatgpt', client=client, model='test').discover('PM','Japan','Tokyo','English')
    assert len(requests) == 1


def test_python_keyword_indicators_are_grouped_and_literal():
    from recruiting.keyword_match import keyword_indicators
    r=keyword_indicators('JavaScript, PMO, core banking and 勘定系', ['Java','PM','core banking OR 勘定系','cloud'])
    assert r['score']==25
    assert r['matched_count']==1 and r['total_count']==4
    assert r['groups'][2]['matched']==['core banking','勘定系']


def test_original_language_hints_are_not_proficiency():
    from recruiting.keyword_match import original_text_language_flags
    r=original_text_language_flags('I have led teams and managed delivery for banks.\n銀行のシステムを開発していました。')
    assert set(r)=={'english','japanese'}
    assert original_text_language_flags('Tokyo, Japan | FinTech | PMO')=={}
