import json
import os
import time
from urllib.parse import urlsplit,parse_qs
import httpx
import pytest
from recruiting import chatgpt_auth as a
from recruiting.provider import Provider,ModelError
from recruiting.schemas import RoleAnalysis

@pytest.fixture(autouse=True)
def sandbox(tmp_path,monkeypatch):
    monkeypatch.setenv('RECRUITING_AUTH_FILE',str(tmp_path/'auth.json'));a.PENDING.clear()
    yield
    a.PENDING.clear()

def start(): return {k:v[0] for k,v in parse_qs(urlsplit(a.begin()).query).items()}

def tokens(): return {'access_token':'test-access','refresh_token':'test-refresh','id_token':'fake-id','token_type':'Bearer','scope':a.SCOPE,'expires_in':3600}

def connected(monkeypatch):
    q=start();monkeypatch.setattr(a,'exchange',lambda form:tokens());monkeypatch.setattr(a,'verify_id',lambda token,cid,nonce:{'sub':'test-user','email':'test@example.com'})
    a.finish(q['state'],'test-code','oaiapp_test')
    return q

def test_oauth_state_pkce_and_permissions(monkeypatch):
    q=start();assert q['client_id']=='dynamic_agent_client' and q['redirect_uri']==a.CALLBACK and q['code_challenge_method']=='S256'
    assert a.PLAN_SCOPE in q['scope'];assert 'client_secret' not in q
    with pytest.raises(a.AuthError):a.finish('wrong-state','code','oaiapp_test')
    def exchange(form):
        assert form['client_id']=='oaiapp_test' and form['redirect_uri']==q['redirect_uri']
        import base64,hashlib
        assert base64.urlsafe_b64encode(hashlib.sha256(form['code_verifier'].encode()).digest()).decode().rstrip('=')==q['code_challenge']
        return tokens()
    monkeypatch.setattr(a,'exchange',exchange);monkeypatch.setattr(a,'verify_id',lambda token,cid,nonce:{'sub':'test-user','email':'test@example.com'} if nonce==q['nonce'] else {})
    a.finish(q['state'],'code','oaiapp_test');assert a.status()['connected'];assert a.access_token()=='test-access';assert a.path().stat().st_mode&0o777==0o600
    with pytest.raises(a.AuthError):a.finish(q['state'],'code','oaiapp_test')
    repeat=parse_qs(urlsplit(a.begin(a.load()['active'])).query)
    assert repeat['client_id']==['oaiapp_test'];assert repeat['ext_agent_host_id']==[q['ext_agent_host_id']]

def test_refused_scope(monkeypatch):
    q=start();t=tokens();t['scope']='openid profile email';monkeypatch.setattr(a,'exchange',lambda _:t);monkeypatch.setattr(a,'verify_id',lambda *args:{'sub':'test-user'})
    with pytest.raises(a.AuthError,match='not authorized'):a.finish(q['state'],'code','oaiapp_test')
    assert not a.status()['connected']

def test_refresh_rotation(monkeypatch):
    connected(monkeypatch);d=a.load();a.active(d)['expires_at']=time.time()-1;a.save(d)
    def refresh(form):
        assert form['grant_type']=='refresh_token' and form['refresh_token']=='test-refresh';t=tokens();t['access_token']='new-access';t['refresh_token']='new-refresh';return t
    monkeypatch.setattr(a,'exchange',refresh);assert a.access_token()=='new-access';assert a.active(a.load())['refresh_token']=='new-refresh'

def test_no_api_key_fallback(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY','ignored')
    def forbid(req):raise AssertionError('must not send a request without OAuth')
    with httpx.Client(transport=httpx.MockTransport(forbid)) as c:
        with pytest.raises(ModelError,match='Continue with ChatGPT'):Provider('chatgpt',client=c,model='test-model').generate('x',{},RoleAnalysis)
        with pytest.raises(ModelError,match='read-only'):Provider('openai',client=c,model='test-model').generate('x',{},RoleAnalysis)

@pytest.mark.parametrize('stream',[{'type':'response.failed','response':{'error':{'code':'subscription_sharing_usage_limit_exceeded'}}},{'type':'response.output_text.delta','delta':'{}'}])
def test_incomplete_and_usage_limit(monkeypatch,stream):
    connected(monkeypatch)
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,text='data: '+json.dumps(stream)+'\n\n'))) as c:
        with pytest.raises(ModelError,match='usage limit|before completion'):Provider('chatgpt',client=c,model='test-model').generate('x',{},RoleAnalysis)


def test_saved_session_survives_process_restart(monkeypatch):
    import subprocess
    import sys
    connected(monkeypatch)
    result = subprocess.run([sys.executable, '-c', 'import json; from recruiting import chatgpt_auth as a; print(json.dumps(a.status()))'], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)['connected'] is True


def test_temporary_refresh_error_preserves_session(monkeypatch):
    connected(monkeypatch)
    d=a.load(); a.active(d)['expires_at']=time.time()-1; a.save(d)
    def fail(form):
        raise a.AuthError('Temporary failure', 'temporarily_unavailable')
    monkeypatch.setattr(a, 'exchange', fail)
    with pytest.raises(a.AuthError, match='Temporary failure'):
        a.access_token()
    assert a.status()['connected']
    assert a.active(a.load())['refresh_token']=='test-refresh'


def test_terminal_refresh_error_requires_reconnection(monkeypatch):
    connected(monkeypatch)
    d=a.load(); a.active(d)['expires_at']=time.time()-1; a.save(d)
    def fail(form):
        raise a.AuthError('Revoked', 'invalid_grant')
    monkeypatch.setattr(a, 'exchange', fail)
    with pytest.raises(a.AuthError, match='Reconnect once'):
        a.access_token()
    assert not a.status()['connected']
    assert a.active(a.load())['client_id']=='oaiapp_test'
    assert 'refresh_token' not in a.active(a.load())
