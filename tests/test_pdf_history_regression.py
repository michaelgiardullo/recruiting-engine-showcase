"""Regression for PDFs seemingly disappearing after the download-only upgrade.

Synthetic PDF bytes; no LinkedIn account, AI model or remote web requests.
"""
import importlib
from fastapi.testclient import TestClient
from recruiting import store

def build_history(monkeypatch,tmp_path):
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'history.sqlite3'))
    jid=store.save_job({'approved':True,'provider':'chatgpt','model':'fixture'})
    legacy={}
    for n in range(6):
        name=f'Previously Analyzed {n}'
        data=(f'%PDF-1.4\\nLEGACY {n}\\n%%EOF').encode()
        row=store.save_candidate(jid,f'old-{n}',{
            'candidate':{'name':name,'profile_url':f'https://www.linkedin.com/in/old-{n}/',
                         'profile_text':f'Old professional evidence {n}'},
            'score':65-n},pdf_bytes=data)
        legacy[row['id']]=data
    pending={}
    for n in range(2):
        name=f'New Download {n}'
        row=store.save_candidate(jid,f'new-{n}',{
            'candidate':{'name':name,'profile_url':f'https://www.linkedin.com/in/new-{n}/',
                         'profile_text':f'Public professional evidence {n}'},
            'score':42-n})
        cid=row['id']
        blob=(f'%PDF-1.4\\nPENDING {n}\\n%%EOF').encode()
        pending[cid]=blob
        store.queue_downloaded_pdf(jid,cid,f'2026-12-12-new_download_{n}.pdf',blob)
    return jid,legacy,pending


def test_six_legacy_and_two_pending_pdf_files_appear_together(tmp_path,monkeypatch):
    jid,legacy,pending=build_history(monkeypatch,tmp_path)
    rows=store.downloaded_pdfs(jid)
    assert len(rows)==8
    assert sum(x['status']=='analyzed' for x in rows)==6
    assert sum(x['status']=='pending' for x in rows)==2
    assert {x['candidate_id'] for x in rows}==set(legacy)|set(pending)
    assert {x['candidate_id'] for x in rows if x['source']=='previous_analysis'}==set(legacy)
    assert {x['candidate_id'] for x in rows if x['source']=='server_download'}==set(pending)
    for cid, data in legacy.items():
        original=store.get_downloaded_pdf(jid,cid)
        assert original['data']==data
        assert original['status']=='analyzed'
        assert store.get_candidate_pdf(jid,cid)==data
    for cid,data in pending.items():
        new=store.get_downloaded_pdf(jid,cid)
        assert new['data']==data and new['status']=='pending'
        assert store.get_candidate_pdf(jid,cid) is None
    # A new connection reproduces a server restart; no migration, deletes or copy.
    assert store.downloaded_pdfs(jid)==rows


def test_save_response_verifies_history_and_never_runs_analysis(tmp_path,monkeypatch):
    appmod=importlib.import_module('recruiting.app')
    jid,legacy,pending=build_history(monkeypatch,tmp_path)
    row=store.save_candidate(jid,'just-added',{
        'candidate':{'name':'Newly Saved',
                     'profile_url':'https://www.linkedin.com/in/just-added/',
                     'profile_text':'Public evidence'},
        'score':22})
    cid=row['id']
    original_legacy={k:store.get_candidate_pdf(jid,k) for k in legacy}
    new_pdf=b'%PDF-1.4\\nNEWLY SAVED\\n%%EOF'
    seen=[]
    from unittest.mock import Mock
    monkeypatch.setattr(appmod,'REMOTE_BROWSER',Mock())
    monkeypatch.setattr(appmod.REMOTE_BROWSER,'export',
        lambda job,sid:{'candidate_id':cid,
                        'filename':'2026-12-12-newly_saved.pdf','data':new_pdf})
    def close_fails(job,sid):
        seen.append(('close',sid))
        raise RuntimeError('Browser tab became unavailable after saving')
    monkeypatch.setattr(appmod.REMOTE_BROWSER,'close',close_fails)
    def forbid_scoring(*args,**kwargs):
        raise AssertionError('PDF download triggered analysis!')
    monkeypatch.setattr(appmod,'save_pdf_analysis',forbid_scoring)
    client=TestClient(appmod.app,raise_server_exceptions=False)
    reply=client.post(f'/api/jobs/{jid}/browser/download',json={'session':'x'*32})
    assert reply.status_code==200,reply.text
    body=reply.json()
    assert body['status']=='downloaded' and body['filename']=='2026-12-12-newly_saved.pdf'
    assert body['closed'] is False
    assert body['queue_count']==9
    assert len(body['items'])==9
    assert next(x for x in body['items'] if x['candidate_id']==cid)['status']=='pending'
    assert sum(x['status']=='analyzed' for x in body['items'])==6
    assert store.get_downloaded_pdf(jid,cid)['data']==new_pdf
    assert store.get_candidate_pdf(jid,cid) is None
    assert {k:store.get_candidate_pdf(jid,k) for k in legacy}==original_legacy
    assert client.get(f'/api/jobs/{jid}/downloads').json()['items']==body['items']
    for old_cid,data in legacy.items():
        url=f'/api/jobs/{jid}/downloads/{old_cid}/pdf'
        assert client.get(url).content==data
    assert client.get(f'/api/jobs/{jid}/downloads/{cid}/pdf').content==new_pdf
    # No reanalysis from a second visit; same bytes remain.
    result=client.post(f'/api/jobs/{jid}/browser/save',json={'session':'y'*32})
    assert result.status_code==200
    assert result.json()['duplicate'] is True
    assert len(result.json()['items'])==9
