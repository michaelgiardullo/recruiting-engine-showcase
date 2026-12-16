import importlib
import json
import httpx
from fastapi.testclient import TestClient
from recruiting import chatgpt_auth, store
from recruiting.engine import analyze_role
from recruiting.provider import Provider
from recruiting.sample import DEMO_JD, DEMO_CANDIDATES
from recruiting.schemas import RoleSettings


def test_public_discovery_stages_only_cited_matches_without_scoring(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'test.sqlite3'))
    monkeypatch.setattr(chatgpt_auth, 'access_token', lambda: 'fixture-token')
    settings = RoleSettings()
    role = analyze_role(DEMO_JD, settings, Provider('demo'))
    url = 'https://www.linkedin.com/in/example-candidate/'
    no_text = 'https://www.linkedin.com/in/no-evidence/'
    evidence = DEMO_CANDIDATES[0]['profile_text'] + '\nCurrent role: Implementation Manager at Example Payments.\nPrevious role: Project Manager at Example Software.\nLocation: Tokyo, Japan.'
    text = f'PROFILE: {url}\nNAME: Sample Candidate A\nEVIDENCE: {evidence}\nROLE EVIDENCE: Implementation Manager\nDOMAIN EVIDENCE: Example Payments\nEND PROFILE\n\nPROFILE: {no_text}\nNAME: Another Example\nEVIDENCE: UNKNOWN\nEND PROFILE'
    annotations = [
        {'type':'url_citation','url':url,'title':'Sample Candidate A','start_index':text.index('EVIDENCE:')},
        {'type':'url_citation','url':no_text,'title':'Another Example','start_index':text.rindex('EVIDENCE:')},
    ]
    requests = []
    def respond(req):
        requests.append(json.loads(req.content))
        assert req.url.host == 'api.openai.com'
        assert requests[-1]['tools'][0]['external_web_access'] is False
        events = [{'type':'response.completed','response':{'output':[{'content':[{'text':text,'annotations':annotations}]}]}}]
        return httpx.Response(200, text=''.join('data: '+json.dumps(event)+'\n\n' for event in events))
    with httpx.Client(transport=httpx.MockTransport(respond)) as model_client:
        monkeypatch.setattr(app_module, 'Provider', lambda mode, model=None: Provider(mode, client=model_client, model=model))
        jid = store.save_job({'jd':DEMO_JD,'settings':settings.model_dump(),'role':role.model_dump(),'provider':'chatgpt','model':'test','approved':True})
        with TestClient(app_module.app) as client:
            path = f'/api/jobs/{jid}'
            leads = client.post(path+'/discover').json()['links']
            assert len(leads)==2 and leads[0]['evidence']==evidence
            assert 'evidence' not in leads[1]
            lead, = client.get(path+'/candidates').json()
            assert lead['candidate']['profile_url']==url
            assert lead['candidate']['profile_text']==evidence
            assert lead['source_kind']=='cached_search_summary'
            assert 'score' not in lead and 'analysis' not in lead
            assert client.post(path+'/discover/analyze',json={'url':url}).status_code==404
            client.post(path+'/discover/recover').raise_for_status()
            assert client.get(path+'/candidates').json()==[lead]
    assert len(requests)==1


def test_unmatched_profile_block_is_not_evidence():
    from recruiting.public_evidence import collect_citations, attach_public_evidence
    cited='https://www.linkedin.com/in/cited/'
    text='PROFILE: https://www.linkedin.com/in/uncited/\nNAME: Invented Example\nEVIDENCE: Invented experience\nEND PROFILE'
    output=[{'content':[{'text':text,'annotations':[{'type':'url_citation','url':cited,'title':'Cited Example'}]}]}]
    found={}
    collect_citations(output, found)
    attach_public_evidence(output, found)
    assert list(found)==[cited] and 'evidence' not in found[cited]


def test_headline_alone_is_usable_public_evidence():
    from recruiting.public_evidence import collect_citations, attach_public_evidence
    url = 'https://www.linkedin.com/in/fictional-pm/'
    text = f'PROFILE: {url}\nNAME: Fictional Project Manager\nEVIDENCE: Headline: Senior Project Manager | FinTech | Tokyo\nEND PROFILE'
    output = [{'content':[{'text':text,'annotations':[{'type':'url_citation','url':url,'title':'Fictional Project Manager'}]}]}]
    found = {}
    collect_citations(output, found)
    attach_public_evidence(output, found)
    assert found[url]['name'] == 'Fictional Project Manager'
    assert found[url]['headline'] == 'Senior Project Manager | FinTech | Tokyo'
    assert found[url]['evidence'].startswith('Headline:')


def test_accumulate_100_distinct_public_profiles(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'test.sqlite3'))
    settings = RoleSettings()
    role = analyze_role(DEMO_JD, settings, Provider('demo'))
    jid = store.save_job({'jd':DEMO_JD,'settings':settings.model_dump(),'role':role.model_dump(),'provider':'chatgpt','model':'test','approved':True})
    calls = []
    query = 'fintech japan project manager linkedin'

    class FakeProvider:
        def discover(self, q, country, city, language, exclude_urls=None, batch_size=20):
            assert q == query
            assert country == 'Japan' and city == 'Tokyo'
            assert batch_size == 20
            assert len(exclude_urls) == len(calls)*20
            start = len(calls)*20
            calls.append(q)
            items = [{'url':f'https://www.linkedin.com/in/fictional-{i}/','name':f'Fictional {i}','headline':'FinTech Project Manager','evidence':'Headline: FinTech Project Manager','role_evidence':'Project Manager','domain_evidence':'FinTech','source_kind':'cached_search_summary'} for i in range(start,start+20)]
            if start:
                items.append({'url': 'https://www.linkedin.com/in/fictional-0/','name':'Duplicate','evidence':'Duplicate evidence'})
            return items

    monkeypatch.setattr(app_module,'Provider',lambda mode,model=None:FakeProvider())
    with TestClient(app_module.app) as client:
        assert client.post(f'/api/jobs/{jid}/source-limits',json={'public':100,'internal':0}).status_code==200
        for i in range(5):
            result=client.post(f'/api/jobs/{jid}/discover',json={'query':query,'batch_size':20})
            assert result.status_code==200,result.text
            payload=result.json()
            assert payload['candidate_count']==(i+1)*20
        assert len({x['url'] for x in payload['links']})==100
        saved=client.get(f'/api/jobs/{jid}').json()
        assert len(saved['discovery'])==100
        records=client.get(f'/api/jobs/{jid}/candidates').json()
        assert len(records)==100 and all('score' not in r for r in records)
        assert [r['candidate']['profile_url'] for r in records]==[x['url'] for x in saved['discovery']]
        assert saved['discovery_query']==query


def test_candidate_cap_counts_matches_not_raw_links():
    from recruiting.public_evidence import merge_search_batch, is_candidate
    def lead(i, matched=True):
        return {'url':f'https://www.linkedin.com/in/fixture-{i}/','name':f'Fixture {i}',
                'evidence':'Headline: FinTech Project Manager' if matched else 'Headline: Designer',
                'role_evidence':'Project Manager' if matched else 'Fabricated role',
                'domain_evidence':'FinTech' if matched else '',
                'reviewed_for_relevance':True}
    raw = [lead(i, False) for i in range(110)]
    first = merge_search_batch([], raw)
    assert len(first)==110 and sum(is_candidate(x) for x in first)==0
    second = merge_search_batch(first, [lead(i) for i in range(200,315)])
    assert sum(is_candidate(x) for x in second)==100
    assert len({x['url'] for x in second})==len(second)
    assert merge_search_batch(second,[lead(200)])==second


def test_role_and_domain_quotes_must_be_in_public_summary():
    from recruiting.public_evidence import collect_citations, attach_public_evidence, is_candidate
    url='https://www.linkedin.com/in/fixture/'
    def parse(role_quote):
        text=f'PROFILE: {url}\nNAME: Fictional Candidate\nEVIDENCE: Headline: FinTech Implementation Lead\nROLE EVIDENCE: {role_quote}\nDOMAIN EVIDENCE: FinTech\nEND PROFILE'
        output=[{'content':[{'text':text,'annotations':[{'type':'url_citation','url':url}]}]}]
        found={}
        collect_citations(output,found)
        attach_public_evidence(output,found)
        return found[url]
    assert is_candidate(parse('Implementation Lead'))
    assert not is_candidate(parse('Project Manager'))
    assert 'ROLE EVIDENCE:' not in parse('Implementation Lead')['evidence']


def test_public_role_only_without_finance_evidence_is_accepted():
    from recruiting.public_evidence import collect_citations, attach_public_evidence, is_candidate
    url = 'https://www.linkedin.com/in/non-finance-pm/'
    text = f'PROFILE: {url}\nNAME: Fictional Candidate\nEVIDENCE: Headline: Project Manager at Example Construction\nROLE EVIDENCE: Project Manager\nEND PROFILE'
    output = [{'content':[{'text':text,'annotations':[{'type':'url_citation','url':url}]}]}]
    found = {}
    collect_citations(output, found)
    attach_public_evidence(output, found)
    assert is_candidate(found[url])
    assert not found[url].get('domain_evidence')


def test_public_search_defaults_to_broad_occupation_and_location():
    from recruiting.engine import public_search_query
    role = {'title':'FinTech Project Manager', 'search_terms':['プロジェクトマネージャー','金融システム','システムモダナイゼーション']}
    assert public_search_query(role, 'Tokyo', 'Japan') == 'プロジェクトマネージャー Tokyo'
    assert public_search_query({'title':'Data Engineer','search_terms':['Data Engineer OR データエンジニア','SQL','Python']}, 'Toronto', 'Canada') == 'Data Engineer Toronto'
    assert public_search_query(role, '', 'Japan') == 'プロジェクトマネージャー Japan'
    assert public_search_query({'title':'Senior Clinical Research Associate','search_terms':['Clinical Research Associate OR CRA','oncology','monitoring']}, 'Osaka', 'Japan') == 'Clinical Research Associate Osaka'
    assert public_search_query({'title':'Project Manager','search_terms':['Program Manager OR プログラムマネージャー','delivery','planning']}, 'London', 'UK') == 'Program Manager London'
    assert public_search_query({'title':'Field Service Technician','search_terms':['Field Service Technician','equipment','repair']}, '', '') == 'Field Service Technician'


def test_legacy_empty_public_search_retries_role_only_without_scoring(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'legacy.sqlite3'))
    settings = RoleSettings()
    role = analyze_role(DEMO_JD, settings, Provider('demo'))
    url = 'https://www.linkedin.com/in/role-only/'
    previous = {'url':url,'name':'Fictional PM','evidence':'Project Manager at Example Construction',
                'reviewed_for_relevance':True}
    jid = store.save_job({'jd':DEMO_JD,'settings':settings.model_dump(),'role':role.model_dump(),
                          'provider':'chatgpt','model':'test','approved':True,
                          'discovery_query':'overly narrow old query','discovery':[previous]})
    calls = []
    class FakeProvider:
        mode = 'chatgpt'
        model = 'test'
        def discover(self, query, country, city, language, exclude_urls=None, batch_size=20):
            calls.append(('discover',query))
            assert query == 'project manager Tokyo'
            assert url not in exclude_urls
            return [dict(previous, role_evidence='Project Manager')]
        def generate(self, system, payload, schema):
            raise AssertionError('Public discovery must never score a summary')
    monkeypatch.setattr(app_module, 'Provider', lambda *a, **kw: FakeProvider())
    with TestClient(app_module.app) as client:
        path = f'/api/jobs/{jid}'
        assert client.get(path).json()['public_query'] == 'project manager Tokyo'
        response = client.post(path+'/discover')
        assert response.status_code == 200, response.text
        assert response.json()['candidate_count'] == 1
        assert response.json()['batch_diagnostics'] == {'cited_profiles':1,'with_summary':1,'role_matched':1}
        assert response.json()['links'][0]['role_evidence'] == 'Project Manager'
        lead, = client.get(path+'/candidates').json()
        assert lead['candidate']['profile_url']==url and 'score' not in lead
        assert client.get(path).json()['public_query'] == 'project manager Tokyo'
        assert calls == [('discover','project manager Tokyo')]


def test_approved_jd_terms_control_public_query_without_new_model_call(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'approved-query.sqlite3'))
    settings = RoleSettings(city='Toronto', country='Canada')
    role = analyze_role(DEMO_JD, settings, Provider('demo')).model_dump()
    role.update(title='Software Engineer', search_terms=['Software Engineer OR ソフトウェアエンジニア', 'distributed systems', 'Python'])
    jid = store.save_job({'jd':'Software engineering role', 'settings':settings.model_dump(), 'role':role,
                          'provider':'chatgpt', 'model':'test', 'approved':True,
                          'discovery_query':'project manager Tokyo', 'public_search_version':2})
    calls = []
    class FakeProvider:
        def discover(self, query, country, city, language, exclude_urls=None, batch_size=20):
            calls.append(query)
            return []
    monkeypatch.setattr(app_module, 'Provider', lambda *a, **kw: FakeProvider())
    with TestClient(app_module.app) as client:
        path = f'/api/jobs/{jid}'
        assert client.get(path).json()['public_query'] == 'Software Engineer Toronto'
        r = client.post(path+'/approve', json={'terms':{'terms':['Backend Developer OR バックエンドエンジニア','distributed systems','Python']}})
        assert r.status_code == 200, r.text
        assert r.json()['public_query'] == 'Backend Developer Toronto'
        assert calls == []
        r = client.post(path+'/discover')
        assert r.status_code == 200, r.text
        assert calls == ['Backend Developer Toronto']
        assert client.post(path+'/discover', json={'query':'platform engineer Toronto'}).status_code == 200
        assert client.get(path).json()['public_query'] == 'platform engineer Toronto'
        r = client.post(path+'/approve', json={'terms':{'terms':['Data Engineer','distributed systems','Python']}})
        assert r.status_code == 200, r.text
        assert r.json()['public_query'] == 'Data Engineer Toronto'
        assert calls == ['Backend Developer Toronto','platform engineer Toronto']


def test_search_capture_recovers_streamed_citation_and_markdown_profile(monkeypatch):
    from recruiting import chatgpt_auth
    monkeypatch.setattr(chatgpt_auth, 'access_token', lambda: 'fixture')
    url = 'https://jp.linkedin.com/in/example-pm/'
    text = f'**PROFILE:** [{url}]({url})\n**NAME:** Fictional Person\n**EVIDENCE:**\nHeadline: Project Manager in Tokyo\n**ROLE EVIDENCE:** "Project Manager"\n**END PROFILE**'
    citation = {'type':'url_citation','url':url,'start_index':text.index('Headline:')}
    def respond(req):
        body = json.loads(req.content)
        assert body['include'] == ['web_search_call.action.sources']
        assert body['tools'][0]['external_web_access'] is False
        assert json.loads(body['input'][0]['content'])['query'] == 'project manager Tokyo site:linkedin.com/in/'
        events = [
            {'type':'response.output_item.done','output_index':0,'item':{'type':'web_search_call','status':'completed','action':{'type':'search','queries':['project manager Tokyo site:linkedin.com/in/'],'sources':[{'url':url}]}}},
            {'type':'response.output_text.delta','output_index':1,'content_index':0,'delta':text},
            {'type':'response.output_text.annotation.added','output_index':1,'content_index':0,'annotation_index':0,'annotation':citation},
            {'type':'response.completed','response':{'output':[]}},
        ]
        return httpx.Response(200,text=''.join('data: '+json.dumps(e)+'\n\n' for e in events))
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider = Provider('chatgpt', client=client, model='fixture')
        leads = provider.discover('project manager Tokyo','Japan','Tokyo','English')
        assert len(leads)==1
        assert leads[0]['role_evidence']=='Project Manager'
        trace = provider.last_discovery_trace
        assert trace['individual_profile_source_count']==1
        assert trace['individual_profile_citations']==1
        assert trace['role_matches_before_local_alias_check']==1
        assert trace['search_calls'][0]['queries']==['project manager Tokyo site:linkedin.com/in/']
        assert trace['model_output']==text
        assert 'fixture-token' not in json.dumps(trace)


def test_search_trace_distinguishes_sources_from_uncited_output():
    from recruiting.public_search_trace import SearchCapture
    url = 'https://www.linkedin.com/in/fictional-source/'
    capture = SearchCapture('role city', 'role city site:linkedin.com/in/')
    capture.observe({'type':'response.completed','response':{'output':[
        {'type':'web_search_call','status':'completed','action':{'type':'search','sources':[{'url':url}]}},
        {'type':'message','content':[{'text':f'PROFILE: {url}\nNAME: Invented Example\nEVIDENCE: An unsupported claim\nROLE EVIDENCE: An unsupported claim\nEND PROFILE','annotations':[]}]},
    ]}})
    leads, trace = capture.finish()
    assert leads==[]
    assert trace['individual_profile_source_count']==1
    assert trace['individual_profile_citations']==0
    assert trace['parser_rejections']=={'missing_matching_profile_citation':1}


def test_local_role_alias_recovers_cited_summary_and_preserves_trace(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'trace.sqlite3'))
    settings=RoleSettings()
    role=analyze_role(DEMO_JD,settings,Provider('demo'))
    url='https://www.linkedin.com/in/alias-only/'
    previous={'url':url,'name':'Fictional Candidate','evidence':'Headline: Project Manager','reviewed_for_role':True}
    jid=store.save_job({'jd':DEMO_JD,'settings':settings.model_dump(),'role':role.model_dump(),'provider':'chatgpt','model':'fixture','approved':True,'discovery':[previous]})
    class FakeProvider:
        def discover(self, query, country, city, language, exclude_urls=None, batch_size=20):
            assert url not in exclude_urls
            self.last_discovery_trace={'individual_profile_citations':1,'role_matches_before_local_alias_check':0}
            return [dict(previous)]
    monkeypatch.setattr(app_module,'Provider',lambda *a,**kw:FakeProvider())
    with TestClient(app_module.app) as client:
        path=f'/api/jobs/{jid}'
        result=client.post(path+'/discover')
        assert result.status_code==200,result.text
        payload=result.json()
        assert payload['candidate_count']==1
        assert payload['search_trace']['local_alias_recoveries']==1
        assert payload['search_trace']['role_matches_after_local_alias_check']==1
        assert client.get(path).json()['last_public_search_trace']==payload['search_trace']


def test_saved_citations_recover_without_any_model_calls(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'recover.sqlite3'))
    settings=RoleSettings()
    role=analyze_role(DEMO_JD,settings,Provider('demo'))
    role.search_terms=['プロジェクトマネージャー','finance','delivery']
    url='https://www.linkedin.com/in/fictional-person/'
    previous=[
        {'url':url,'title':'Fictional Person - Project Manager at Example Construction | LinkedIn'},
        {'url':'https://www.linkedin.com/in/unknown/','title':'Unknown Example | LinkedIn'},
        {'url':'https://www.linkedin.com/in/other/','title':'Another Person - Graphic Designer | LinkedIn'},
    ]
    jid=store.save_job({'jd':DEMO_JD,'settings':settings.model_dump(),'role':role.model_dump(),
                        'provider':'chatgpt','model':'fixture','approved':True,
                        'discovery':previous,'discovery_query':'project manager Tokyo'})
    def fail(*args, **kwargs):
        raise AssertionError('Recovery must not call the model')
    monkeypatch.setattr(app_module,'Provider',fail)
    with TestClient(app_module.app) as client:
        path=f'/api/jobs/{jid}'
        r=client.post(path+'/discover/recover')
        assert r.status_code==200,r.text
        result=r.json()
        assert result['model_calls']==0 and result['new_candidates']==1
        assert result['candidate_count']==1 and len(result['links'])==3
        item=next(x for x in result['links'] if x['url']==url)
        assert item['name']=='Fictional Person'
        assert item['role_evidence']=='project manager'
        assert item['evidence']=='Indexed profile title: Project Manager at Example Construction'
        assert item['evidence_from_citation_title']
        assert not item.get('domain_evidence')
        assert client.post(path+'/discover/recover').json()['new_candidates']==0
        assert len(store.get_job(jid)['discovery'])==3
        lead, = store.candidates(jid)
        assert lead['evidence_from_citation_title'] and 'score' not in lead
        assert lead['candidate']['profile_url']==url


def test_citation_title_does_not_invent_name_or_overwrite_richer_evidence():
    from recruiting.app import recover_public_titles
    job={'role':{'search_terms':['Data Engineer','SQL','Python']},'settings':{'city':'Toronto','country':'Canada'}}
    url='https://www.linkedin.com/in/fixture/'
    items=[
        {'url':url,'title':'Data Engineer | LinkedIn'},
        {'url':url,'title':'Data Engineer - Toronto | LinkedIn'},
        {'url':url,'title':'Someone Else - Data Engineer | LinkedIn','name':'Different Person','evidence':'Profile summary'},
        {'url':url,'title':url},
    ]
    assert recover_public_titles(items,job,'Data Engineer Toronto')==[]
    good={'url':url,'title':'Example Person - Data Engineer | LinkedIn','name':'Example Person','evidence':'About: Built data pipelines'}
    recovered=recover_public_titles([good],job,'Data Engineer Toronto')
    assert len(recovered)==1 and recovered[0]['evidence'].startswith(good['evidence'])


def test_citation_title_kept_when_first_annotation_has_no_title():
    from recruiting.public_evidence import collect_citations
    url='https://www.linkedin.com/in/fixture/'
    found={}
    collect_citations([{'type':'url_citation','url':url},{'type':'url_citation','url':url,'title':'Example Person - Data Engineer | LinkedIn'}],found)
    assert found[url]['title']=='Example Person - Data Engineer | LinkedIn'
