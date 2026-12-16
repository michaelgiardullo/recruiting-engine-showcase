"""Download-only workflow: two consecutive exports, persistent queue, explicit selection.

All tests use synthetic PDFs/profiles; NO LinkedIn requests or ChatGPT usage.
"""
import base64
import io
from pathlib import Path
import shutil

import pytest

from recruiting import store
from recruiting.remote_browser import linkedin_pdf_download

PDF_A = b'%PDF-1.4\n% fixture A\n%%EOF'
PDF_B = b'%PDF-1.4\n% fixture B\n%%EOF'


def test_download_queue_persists_and_does_not_create_analysis(tmp_path, monkeypatch):
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'download-queue.sqlite3'))
    jid = store.save_job({})
    c1 = store.save_candidate(jid,'first',{'candidate':{'name':'Alex Kim'}})['id']
    c2 = store.save_candidate(jid,'second',{'candidate':{'name':'Alex Kim'}})['id']
    one = store.queue_downloaded_pdf(jid,c1,'2026-12-12-alex_kim.pdf',PDF_A)
    two = store.queue_downloaded_pdf(jid,c2,'2026-12-12-alex_kim.pdf',PDF_B)
    assert one['filename']=='2026-12-12-alex_kim.pdf'
    assert two['filename']=='2026-12-12-alex_kim-2.pdf'
    queued = store.downloaded_pdfs(jid)
    assert len(queued)==2 and all(r['status']=='pending' for r in queued)
    assert all(not r['has_analysis_pdf'] for r in queued)
    assert store.get_candidate_pdf(jid,c1) is None
    assert store.get_candidate_pdf(jid,c2) is None
    assert store.get_downloaded_pdf(jid,c1)['data']==PDF_A
    assert store.get_downloaded_pdf(jid,c2)['data']==PDF_B
    # Reconnecting to the database from a new call is how restart persistence works.
    assert store.downloaded_pdfs(jid)==queued
    assert store.queue_downloaded_pdf(jid,c1,'2026-12-12-alex_kim.pdf',PDF_A)['duplicate']
    assert store.mark_download_analyzed(jid,c1,store.get_downloaded_pdf(jid,c1)['sha256'])
    assert store.get_downloaded_pdf(jid,c1)['status']=='analyzed'
    assert store.get_downloaded_pdf(jid,c2)['status']=='pending'
    assert store.queue_downloaded_pdf(jid,c1,'2026-12-12-alex_kim.pdf',PDF_B)['status']=='pending'
    assert store.get_downloaded_pdf(jid,c1)['status']=='pending'
    store.delete_candidate(jid,c2)
    assert store.get_downloaded_pdf(jid,c2) is None
    assert store.get_downloaded_pdf(jid,c1)['data']==PDF_B


def test_two_downloads_then_analyze_only_selected(tmp_path, monkeypatch):
    import importlib
    from fastapi.testclient import TestClient
    appmod = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'queued-api.sqlite3'))
    jid = store.save_job({'approved':True,'provider':'chatgpt','model':'fixture'})
    profiles = [
      ('Alex Kim','alex-kim',PDF_A),
      ('Jamie Lee','jamie-lee',PDF_B),
    ]
    ids = []
    for name,slug,_ in profiles:
        row=store.save_candidate(jid,'linkedin.com/in/'+slug,{'candidate':{
            'name':name,'profile_url':'https://www.linkedin.com/in/'+slug+'/',
            'profile_text':'Public professional evidence'},'score':62})
        ids.append(row['id'])
    session_ids={('s'*31)+'1':0, ('s'*31)+'2':1}
    browser_calls=[]
    def fake_export(jid_arg,sid):
        browser_calls.append(('download',sid))
        index=session_ids[sid]
        return {'candidate_id':ids[index],'filename':
            '2026-12-12-'+profiles[index][1]+'.pdf','data':profiles[index][2]}
    def fake_close(jid_arg,sid):
        browser_calls.append(('close',sid))
        return {'closed':True}
    from unittest.mock import Mock
    monkeypatch.setattr(appmod,'REMOTE_BROWSER',Mock())
    monkeypatch.setattr(appmod.REMOTE_BROWSER,'export',fake_export)
    monkeypatch.setattr(appmod.REMOTE_BROWSER,'close',fake_close)
    calls=[]
    def analyze_stub(jid_arg, candidate, pdf_bytes=None, **kwargs):
        calls.append((jid_arg,candidate.name,pdf_bytes))
        return {'score':87,'duplicate':False}
    monkeypatch.setattr(appmod,'save_pdf_analysis',analyze_stub)
    monkeypatch.setattr(appmod,'browser_pdf_evidence',
                        lambda data,filename,url,name:('Verified professional experience',True))
    client=TestClient(appmod.app)
    for sid in session_ids:
        response=client.post(f'/api/jobs/{jid}/browser/download',json={'session':sid})
        assert response.status_code==200, response.text
        assert response.json()['status']=='downloaded'
    assert calls==[], 'The download button MUST NOT trigger any model analysis.'
    assert [x[0] for x in browser_calls]==['download','close','download','close']
    assert len(client.get(f'/api/jobs/{jid}/downloads').json()['items'])==2
    assert client.get(f'/api/jobs/{jid}/downloads/{ids[0]}/pdf').content==PDF_A
    assert client.post(f'/api/jobs/{jid}/downloads/{ids[0]}/analyze',
                       json={'confirmed':False}).status_code==422
    assert calls==[]
    selected=client.post(f'/api/jobs/{jid}/downloads/{ids[1]}/analyze',
                         json={'authorized':True})
    assert selected.status_code==200,selected.text
    assert selected.json()['status']=='analyzed'
    assert calls==[(jid,'Jamie Lee',PDF_B)]
    listing=client.get(f'/api/jobs/{jid}/downloads').json()['items']
    assert [(x['candidate_id'],x['status']) for x in listing if x['candidate_id']==ids[0]]==[(ids[0],'pending')]
    assert [(x['candidate_id'],x['status']) for x in listing if x['candidate_id']==ids[1]]==[(ids[1],'analyzed')]
    repeat=client.post(f'/api/jobs/{jid}/downloads/{ids[1]}/analyze',
                       json={'authorized':True})
    assert repeat.json()['status']=='already_analyzed'
    assert len(calls)==1


def test_uncertain_pdf_requires_identity_confirmation(tmp_path,monkeypatch):
    import importlib
    from fastapi.testclient import TestClient
    appmod=importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'identity.sqlite3'))
    jid=store.save_job({'approved':True,'provider':'chatgpt'})
    candidate=store.save_candidate(jid,'one',{'candidate':{
        'name':'Person One','profile_url':'https://www.linkedin.com/in/person-one/',
        'profile_text':'Public evidence'}})
    cid=candidate['id']
    store.queue_downloaded_pdf(jid,cid,'2026-12-12-person_one.pdf',PDF_A)
    calls=[]
    monkeypatch.setattr(appmod,'browser_pdf_evidence',
                        lambda data,filename,url,name:('Verified text',False))
    monkeypatch.setattr(appmod,'save_pdf_analysis',
                        lambda *args,**kw:calls.append(1) or {'score':77})
    client=TestClient(appmod.app)
    response=client.post(f'/api/jobs/{jid}/downloads/{cid}/analyze',
                         json={'authorized':True})
    assert response.json()['status']=='review'
    assert calls==[]
    assert store.get_downloaded_pdf(jid,cid)['status']=='pending'
    confirmed=client.post(f'/api/jobs/{jid}/downloads/{cid}/analyze',
                          json={'authorized':True,'confirmed':True})
    assert confirmed.status_code==200 and confirmed.json()['status']=='analyzed'
    assert len(calls)==1


CHROME = shutil.which('chromium') or shutil.which('google-chrome')
BRAVE = shutil.which('brave-browser') or shutil.which('brave-browser-stable')


@pytest.mark.parametrize('executable',[
    pytest.param(CHROME,id='Chromium',marks=pytest.mark.skipif(not CHROME,reason='Chromium unavailable')),
    pytest.param(BRAVE,id='Brave',marks=pytest.mark.skipif(not BRAVE,reason='Brave unavailable')),
])
def test_actual_two_consecutive_profile_pdf_exports_with_second_slow(executable,tmp_path):
    from playwright.sync_api import sync_playwright

    def html(pdf_bytes,delay=0):
        payload=base64.b64encode(pdf_bytes).decode()
        return f'''<!doctype html><html><body>
        <main id="main">
          <div id="actions"></div>
          <div id="option" hidden><a download="candidate.pdf"
             href="data:application/pdf;base64,{payload}">Save to PDF</a></div>
        </main>
        <script>
          setTimeout(()=>{{
            const button=document.createElement('button');
            button.setAttribute('aria-label','More');
            button.textContent='More';
            button.onclick=()=>document.getElementById('option').hidden=false;
            document.getElementById('actions').append(button);
          }},{delay});
        </script>
        </body></html>'''

    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox'])
        try:
            context=browser.new_context(accept_downloads=True)
            first=context.new_page()
            first.set_content(html(PDF_A))
            assert linkedin_pdf_download(first,tmp_path/'first.pdf')==PDF_A
            first.close()
            second=context.new_page()
            second.set_content(html(PDF_B,delay=850))
            assert linkedin_pdf_download(second,tmp_path/'second.pdf')==PDF_B
            second.close()
            context.close()
        finally:
            browser.close()
