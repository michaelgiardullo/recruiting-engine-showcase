"""End-to-end regression for successive PDF exports and retryable analysis.

Synthetic LinkedIn-like pages only. Uses real Chromium/Brave download events,
and real FastAPI endpoint calls for a failed-then-retried scoring pass.
"""
import base64
import shutil

import pytest

from recruiting.remote_browser import RemoteBrowser, linkedin_pdf_download

CHROMIUM=shutil.which('chromium') or shutil.which('google-chrome')
BRAVE=shutil.which('brave-browser') or shutil.which('brave-browser-stable')


@pytest.mark.parametrize('executable', [
    pytest.param(CHROMIUM, id='Chromium',
                 marks=pytest.mark.skipif(not CHROMIUM,reason='Chromium unavailable')),
    pytest.param(BRAVE, id='Brave',
                 marks=pytest.mark.skipif(not BRAVE,reason='Brave unavailable')),
])
def test_three_successive_profiles_including_slow_second_page(executable,tmp_path):
    from playwright.sync_api import sync_playwright
    pdf=b'%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n%%EOF'
    base64_pdf=base64.b64encode(pdf).decode()
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=executable,
                                  args=['--no-sandbox'])
        try:
            context=browser.new_context(accept_downloads=True,
                                        viewport={'width':1280,'height':900})
            for i,delay in enumerate((50,1800,250),start=1):
                page=context.new_page()
                markup=(
                    '<main id="actions"></main>'
                    '<div id="option" hidden><a download="profile.pdf"'
                    ' href="data:application/pdf;base64,'+base64_pdf+'">'
                    'Save to PDF</a></div>'
                    '<script>setTimeout(()=>{'
                    'const btn=document.createElement("button");'
                    'btn.textContent="More";'
                    'btn.onclick=()=>document.querySelector("#option").hidden=false;'
                    'document.querySelector("#actions").appendChild(btn);'
                    '},'+str(delay)+');</script>'
                )
                page.set_content(markup)
                target=tmp_path/f'candidate-{i}.pdf'
                assert linkedin_pdf_download(page,target)==pdf, 'candidate '+str(i)
                assert not target.exists()
                page.close()
            context.close()
        finally:
            browser.close()


def test_same_session_export_caches_original_pdf_after_scoring_failure(monkeypatch,tmp_path):
    from recruiting import remote_browser
    page=type('Page',(),{'url':'https://www.linkedin.com/in/fixture/'})()
    rb=RemoteBrowser.__new__(RemoteBrowser)
    rb.root=tmp_path
    rb._page=page
    rb._active=lambda job,session:page
    rb._url=page.url
    rb._cid='c1'
    rb._name='Fixture Candidate'
    rb._pdf=None
    calls=[]
    def synthetic_export(page,target):
        calls.append(1)
        return b'%PDF-1.4\nsynthetic'
    monkeypatch.setattr(remote_browser,'linkedin_pdf_download',synthetic_export)
    first=rb._export('job','sid')
    second=rb._export('job','sid')
    assert first['cached'] is False
    assert second['cached'] is True
    assert first['data']==second['data']
    assert len(calls)==1


def test_separate_download_queue_survives_failed_scoring_without_reexport(monkeypatch,tmp_path):
    """Download closes the tab, then explicit analysis may fail/retry from SQLite."""
    from fastapi.testclient import TestClient
    from recruiting import app as backend, store

    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'queue.sqlite3'))
    jid=store.save_job({'approved':True,'provider':'chatgpt'})
    candidate=store.save_candidate(jid,'fixture',{
        'candidate':{'name':'Fixture Candidate',
                     'profile_url':'https://www.linkedin.com/in/fixture/',
                     'profile_text':'Public professional evidence'}})
    cid=candidate['id']
    class FakeBrowser:
        def __init__(self):
            self.downloads=0
            self.closed=0
            self.pdf=b'%PDF-1.4\\nfixture'
        def export(self,jid_arg,sid):
            self.downloads+=1
            return {'candidate_id':cid,'filename':'2026-12-12-fixture.pdf',
                    'cached':self.downloads>1,'data':self.pdf}
        def close(self,jid_arg,sid):
            self.closed+=1
            return {'closed':True}

    fake=FakeBrowser()
    monkeypatch.setattr(backend,'REMOTE_BROWSER',fake)
    monkeypatch.setattr(backend,'browser_pdf_evidence',
                        lambda data,name,url,person:('Documented experience',True))
    analyses=[]
    def fake_analysis(jid_arg,candidate_input,**kwargs):
        analyses.append(1)
        if len(analyses)==1:
            raise RuntimeError('Simulated temporary AI scoring failure')
        return {'duplicate':False,'score':88}
    monkeypatch.setattr(backend,'save_pdf_analysis',fake_analysis)

    with TestClient(backend.app,raise_server_exceptions=False) as client:
        downloaded=client.post(f'/api/jobs/{jid}/browser/download',
                               json={'session':'s'*32})
        assert downloaded.status_code==200
        assert downloaded.json()['status']=='downloaded'
        assert fake.closed==1
        assert not analyses  # No scoring or extraction during download.
        assert store.get_downloaded_pdf(jid,cid)['status']=='pending'

        endpoint=f'/api/jobs/{jid}/downloads/{cid}/analyze'
        first=client.post(endpoint,json={'authorized':True})
        assert first.status_code==500
        assert fake.downloads==1
        assert store.get_downloaded_pdf(jid,cid)['status']=='pending'

        # Retry uses the same persisted PDF; no browser session needed.
        second=client.post(endpoint,json={'authorized':True})
        assert second.status_code==200
        assert second.json()['status']=='analyzed'
        assert len(analyses)==2
        assert fake.downloads==1
        assert fake.closed==1
        assert store.get_downloaded_pdf(jid,cid)['status']=='analyzed'
