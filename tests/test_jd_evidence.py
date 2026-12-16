"""Job evidence stays tied to the original text even for bilingual PDF extracts."""
import json

from fastapi.testclient import TestClient
import httpx
import pytest

from recruiting.app import app
from recruiting import chatgpt_auth, store
from recruiting.engine import analyze_role
from recruiting.jd_evidence import JDSource
from recruiting.provider import Provider
from recruiting.schemas import RoleAnalysis, RoleSettings


JD = '募集要項\r\n- 顧客ニーズを特\r\n定し、開発を支援する。\n- 金融業界の経験\n歓迎：ＰＭＰ資格'


def draft(*citations):
    return {
        'title': 'Project Manager', 'role_summary': 'Manage projects',
        'search_terms': ['project manager', 'fintech', 'delivery'],
        'related_keywords': ['delivery'],
        'criteria': [
            {'id': f'c{i}', 'requirement': f'Requirement {i}',
             'importance': 'required', 'jd_evidence': cite}
            for i, cite in enumerate(citations, 1)
        ]
    }


def test_numbered_passages_resolve_to_exact_source():
    source = JDSource(JD)
    assert source.numbered().splitlines()[1] == 'L2: - 顧客ニーズを特'
    assert source.resolve('L2-L3') == '- 顧客ニーズを特\r\n定し、開発を支援する。'
    assert source.resolve('L4') == '- 金融業界の経験'
    assert source.resolve('L2–3') == source.resolve('L2-L3')
    for ref in ('L0', 'L-1', 'L6', 'L3-L1', 'L2-L999', 'L2,L5', 'L2-L3 plus invented text'):
        assert not source.resolve(ref)
    pasted = JDSource('First sentence. Second sentence! 日本語。続き。')
    assert pasted.resolve('L2') == 'Second sentence!'
    assert pasted.resolve('L3-L4') == '日本語。続き。'


def test_literal_compatibility_preserves_whitespace_and_full_width_text():
    source = JDSource(JD)
    assert source.resolve('顧客ニーズを特定し、開発を支援する。') == '顧客ニーズを特\r\n定し、開発を支援する。'
    assert source.resolve('歓迎:PMP資格') == '歓迎：ＰＭＰ資格'
    assert source.resolve('金融業界の知識') == ''
    assert source.resolve('Financial experience') == ''
    english = JDSource('Must lead\nprojects for 15 years. Experience in JavaScript.')
    assert english.resolve('LEAD projects') == 'lead\nprojects'
    for altered in ('5 years', 'Java', 'leadprojects', 'Must not lead', 'projects for 10 years', '...'):
        assert not english.resolve(altered)


def test_streamed_role_uses_source_labels_in_one_request(monkeypatch):
    monkeypatch.setattr(chatgpt_auth, 'access_token', lambda:'fixture')
    calls = []

    def respond(request):
        body = json.loads(request.content)
        calls.append(body)
        assert body['text']['format']['strict']
        data = json.loads(body['input'][0]['content'])
        assert data['job_description'] == JDSource(JD).numbered()
        assert data['settings']['output_language'] == 'English'
        events = [{'type':'response.output_text.delta','delta':json.dumps(draft('L2-L3','L4'))},
                  {'type':'response.completed'}]
        return httpx.Response(200, text=''.join('data: '+json.dumps(e)+'\n\n' for e in events))

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        role = analyze_role(JD, RoleSettings(), Provider('chatgpt', client=client, model='test'))
    assert len(calls)==1
    assert isinstance(role, RoleAnalysis)
    assert [c.jd_evidence for c in role.criteria] == [
        '- 顧客ニーズを特\r\n定し、開発を支援する。', '- 金融業界の経験']


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'jd.sqlite3'))
    with TestClient(app) as c:
        yield c


def test_verified_criteria_survive_mixed_response_and_reload(client, monkeypatch):
    calls = []

    def output(self, system, payload, schema):
        calls.append(payload)
        return schema.model_validate(draft('顧客ニーズを特定', 'L999', 'L4', 'invented claim', ''))

    monkeypatch.setattr(Provider, 'generate', output)
    uploaded = client.post('/api/extract',files={'file':('jd.txt',JD.encode(),'text/plain')})
    r = client.post('/api/jobs', json={'jd':uploaded.json()['text'],'model':'test','settings':{}})
    assert r.status_code == 200, r.text
    job = r.json()
    assert job['jd'] == JD
    assert not job['approved']
    assert job['excluded_requirements'] == ['Requirement 2', 'Requirement 4', 'Requirement 5']
    assert [c['id'] for c in job['role']['criteria']] == ['c1', 'c3']
    assert all(c['jd_evidence'] in JD for c in job['role']['criteria'])
    path = '/api/jobs/' + job['id']
    assert client.post(path+'/approve', json={'terms':{'terms':job['role']['search_terms']}}).status_code==200
    loaded = client.get(path).json()
    assert loaded['approved'] and loaded['excluded_requirements']==job['excluded_requirements']
    assert loaded['role']==job['role'] and 'excluded_requirements' not in loaded['role']
    assert len(calls)==1


def test_nothing_verified_never_creates_empty_rubric(client, monkeypatch):
    def output(self, system, payload, schema):
        return schema.model_validate(draft('missing evidence', 'L98765', ''))
    monkeypatch.setattr(Provider, 'generate', output)
    r = client.post('/api/jobs', json={'jd':JD,'model':'test','settings':{}})
    assert r.status_code == 502
    assert 'No requirements could be verified' in r.json()['detail']
    assert not store.jobs()
