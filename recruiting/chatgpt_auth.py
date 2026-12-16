"""Official Sign in with ChatGPT for local clients. Secrets stay server-side."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode
import httpx
import jwt
from .thinking import supported_efforts

ISSUER = 'https://auth.openai.com'
AUTHORIZE = ISSUER + '/api/accounts/authorize'
TOKEN = ISSUER + '/api/accounts/oauth/token'
RESOURCE = 'https://api.openai.com/v1'
CALLBACK = 'http://127.0.0.1:8765/auth/callback'
SCOPE = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'
PLAN_SCOPE = 'chatgpt.tokens.use.direct'
LOCK = threading.RLock()
PENDING = {}

class AuthError(Exception):
    def __init__(self, message, code=''):
        super().__init__(message)
        self.code = code

TERMINAL_REFRESH = {'invalid_grant','invalid_refresh_token','token_expired','refresh_token_expired','refresh_token_invalidated','refresh_token_reused'}

def path():
    return Path(os.getenv('RECRUITING_AUTH_FILE', str(Path.home()/'.config/recruiting-engine/chatgpt.json')))

def load():
    p=path()
    if not p.exists(): return {'host_id':'urn:uuid:'+str(uuid.uuid4()),'active':'','accounts':{}}
    return json.loads(p.read_text())

def save(data):
    p=path(); p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=p.parent,prefix='.auth-')
    try:
        os.fchmod(fd,0o600)
        with os.fdopen(fd,'w') as f: json.dump(data,f); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,p)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def active(data): return data['accounts'].get(data['active'],{})

def status():
    with LOCK:
        d=load(); a=active(d)
        return {'connected':bool(a.get('refresh_token') or a.get('access_token')) and PLAN_SCOPE in a.get('scopes',[]),'email':a.get('email',''),'accounts':[{'id':k,'email':v.get('email','ChatGPT account'),'active':k==d['active']} for k,v in d['accounts'].items()]}

def begin(account_id=''):
    with LOCK:
        d=load(); save(d)
        a=d['accounts'].get(account_id,{})
        if account_id and not a: raise AuthError('Unknown saved account')
        verifier=secrets.token_urlsafe(64); state=secrets.token_urlsafe(32); nonce=secrets.token_urlsafe(32)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        PENDING.clear()
        PENDING[state]={'expires':time.monotonic()+600,'verifier':verifier,'nonce':nonce,'account_id':account_id,'client_id':a.get('client_id','')}
        params={'client_id':a.get('client_id','dynamic_agent_client'),'ext_agent_host_id':d['host_id'],'response_type':'code','redirect_uri':CALLBACK,'scope':SCOPE,'resource':RESOURCE,'state':state,'nonce':nonce,'code_challenge_method':'S256','code_challenge':challenge}
        if not a: params['agent_name_hint']='Recruiting Engine'
        else:
            if a.get('email'): params['login_hint']=a['email']
            if a.get('id_token'): params['id_token_hint']=a['id_token']
        return AUTHORIZE+'?'+urlencode(params)

def exchange(form):
    try:
        r=httpx.post(TOKEN,data=form,timeout=20,follow_redirects=False)
        if r.status_code!=200:
            try:
                error=r.json().get('error','')
                code=error.get('code','') if isinstance(error,dict) else str(error)
            except (ValueError,AttributeError): code=''
            raise AuthError(f'ChatGPT authorization failed (HTTP {r.status_code}, {code or "unknown"}).',code)
        return r.json()
    except httpx.RequestError as e: raise AuthError('Could not reach ChatGPT authorization. Saved credentials preserved; retry.') from e

def verify_id(id_token, client_id, nonce):
    try:
        keys=jwt.PyJWKClient(ISSUER+'/.well-known/jwks.json',timeout=15)
        key=keys.get_signing_key_from_jwt(id_token)
        claims=jwt.decode(id_token,key.key,algorithms=['RS256','ES256'],audience=client_id,issuer=ISSUER,options={'require':['exp','iat','sub','iss','aud','nonce']})
        if not hmac.compare_digest(str(claims['nonce']),nonce): raise AuthError('Invalid sign-in nonce')
        return claims
    except (jwt.PyJWTError, ValueError, TypeError) as e: raise AuthError('ChatGPT identity could not be verified') from e

def token_fields(t):
    scopes=str(t.get('scope','')).split()
    if PLAN_SCOPE not in scopes: raise AuthError('ChatGPT plan usage was not authorized. No AI requests will be sent.')
    if not t.get('access_token') or not t.get('refresh_token') or str(t.get('token_type','')).lower()!='bearer': raise AuthError('Incomplete ChatGPT token response')
    return {'access_token':t['access_token'],'refresh_token':t['refresh_token'],'scopes':scopes,'expires_at':time.time()+int(t['expires_in'])}

def finish(state,code,client_id,error=''):
    with LOCK:
        p=PENDING.pop(state,None)
        if not p or p['expires']<time.monotonic(): raise AuthError('Sign-in expired or invalid. Start again.')
        if error or not code: raise AuthError('Sign-in was cancelled or refused')
        issued=p['client_id'] or client_id
        if not issued or issued=='dynamic_agent_client' or (p['client_id'] and client_id and client_id!=issued): raise AuthError('Invalid issued client ID')
        t=exchange({'grant_type':'authorization_code','client_id':issued,'code':code,'code_verifier':p['verifier'],'redirect_uri':CALLBACK,'resource':RESOURCE})
        claims=verify_id(t.get('id_token',''),issued,p['nonce']); fields=token_fields(t)
        d=load(); old=d['accounts'].get(p['account_id'],{})
        if old and old['subject']!=claims['sub']: raise AuthError('Different ChatGPT identity. Use Add account instead.')
        key=p['account_id'] or str(uuid.uuid4())
        d['accounts'][key]={'client_id':issued,'subject':claims['sub'],'email':claims.get('email','ChatGPT account'),'id_token':t['id_token'],**fields}
        d['active']=key;save(d)

def access_token():
    with LOCK:
        d=load();a=active(d)
        if PLAN_SCOPE not in a.get('scopes',[]) or not a.get('access_token'): raise AuthError('Continue with ChatGPT first and allow plan usage.')
        if time.time()+30>=a['expires_at']:
            try:
                t=exchange({'grant_type':'refresh_token','client_id':a['client_id'],'refresh_token':a['refresh_token'],'resource':RESOURCE})
                a.update(token_fields(t))
                if t.get('id_token'): a['id_token']=t['id_token']
                save(d)
            except AuthError as exc:
                if exc.code in TERMINAL_REFRESH:
                    for k in ['access_token','refresh_token','scopes','expires_at']: a.pop(k,None)
                    save(d)
                    raise AuthError('Saved ChatGPT session expired or was revoked. Reconnect once.',exc.code) from exc
                raise
        return a['access_token']

def models():
    try:
        r=httpx.get(RESOURCE+'/models',headers={'Authorization':'Bearer '+access_token()},timeout=20,follow_redirects=False)
        if r.status_code!=200: raise AuthError(f'ChatGPT models unavailable (HTTP {r.status_code}). Check plan access.')
        models = []
        for x in r.json().get('models', []):
            if x.get('visibility') != 'list' or not x.get('slug'):
                continue
            option = {'id':x['slug'], 'name':x.get('display_name') or x['slug']}
            efforts = supported_efforts(x)
            if efforts:
                option['reasoning_efforts'] = efforts
            models.append(option)
        return models
    except httpx.RequestError as e: raise AuthError('Could not load ChatGPT models') from e

def sign_out():
    with LOCK:
        d=load(); a=active(d); confirmed=True
        if a.get('refresh_token'):
            try:
                discovery=httpx.get(ISSUER+'/.well-known/openid-configuration',timeout=10); discovery.raise_for_status()
                url=discovery.json()['revocation_endpoint']
                if not url.startswith(ISSUER+'/'): raise ValueError('Invalid revocation endpoint')
                r=httpx.post(url,data={'token':a['refresh_token'],'token_type_hint':'refresh_token','client_id':a['client_id']},timeout=15,follow_redirects=False)
                confirmed=r.status_code==200
            except (httpx.HTTPError,ValueError,KeyError): confirmed=False
        for k in ['access_token','refresh_token','id_token','scopes','expires_at']: a.pop(k,None)
        d['active']='';save(d);PENDING.clear()
        return {'revoked':confirmed}
