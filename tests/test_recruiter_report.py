"""Exercise the recruiter ZIP and reviewed-text workflow with fictional records."""
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
import os
import shutil
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from threading import Thread, Event
from time import monotonic, sleep
import socket
import uvicorn
from zipfile import ZipFile

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from playwright.sync_api import sync_playwright, expect
from recruiting import app as api, store
from recruiting.provider import ModelError


PAGE = """<!doctype html><html><head><link rel="canonical" href="https://www.linkedin.com/in/first/">
<title>Ignore</title><style>.example{}</style></head>
<body><nav>Ignore</nav><main><h1>山田 花子</h1><div><span aria-hidden="true">Banking</span><span>&amp; IT</span><span class="visually-hidden">Banking &amp; IT</span></div>
<p hidden>Ignore</p><script>throw Error('Ignore')</script><aside>Ignore</aside>
<img src="https://invalid.example/private"><p>Tokyo</p></main>Ignore</body></html>""".encode()
URL = 'https://www.linkedin.com/in/first/'


def result(score, kind):
    return {'source_kind':kind,'score':score,'coverage':75,'initial_score':60,
            'analysis':{'current':{'title':'PM','company':'Example'},'previous':{},
            'summary':'実務経験 <script>unsafe()</script>', 'location':'Tokyo',
            'languages':[{'language':'Japanese','status':'inferred'}],
            'evidence':[{'criterion_id':'a','status':'partial','quote':'Banking',
                         'explanation':'Verify financial services scope'}]}}


class ReportTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.tmp = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ,RECRUITING_DB=str(self.tmp/'report.sqlite3')))
        stack.enter_context(patch.object(api.chatgpt_auth,'status',return_value={'connected':False,'accounts':[]}))
        self.mock = stack.enter_context(patch.object(api,'analyze_candidate',return_value=result(95,'reviewed_page')))
        self.job = store.save_job({'provider':'chatgpt','model':'fixture','approved':True,'jd':'PM job',
            'role':{'title':'Tokyo PM','role_summary':'PM','search_terms':['PM','IT','bank'],
                    'criteria':[{'id':'a','requirement':'Banking','importance':'required','jd_evidence':'Banking'}],
                    'related_keywords':[]},'settings':{'title':'PM','city':'Tokyo','country':'Japan','languages':[]}})
        self.base = '/api/jobs/'+self.job
        self.cid = self.add('first','山田 花子',60)
        self.path = self.base+'/pages/'+self.cid
        self.client = stack.enter_context(TestClient(api.app))

    def add(self,key,name,score,original=None):
        return store.save_candidate(self.job,'linkedin.com/in/'+key,{
            'candidate':{'name':name,'profile_url':'https://www.linkedin.com/in/'+key+'/',
                         'profile_text':'private initial text','email':'private@example.org'},
            **result(score,'recruiter_pdf' if original else 'cached_search_summary')},
            pdf_bytes=original)['id']

    def test_review_retry_and_report(self):
        self.assertEqual(self.client.get(self.base+'/report.zip').status_code,409)
        self.add('second','=2+2',70,b'%PDF-original')
        self.add('notready','Pending only',100)
        preview = self.client.post(self.base+'/pages/preview',files={'file':('profile.html',PAGE)}).json()
        self.assertEqual(preview,{'profile_url':URL,'text':'山田 花子\nBanking & IT\nTokyo'})
        self.assertEqual(self.client.post(self.path,json=preview).status_code,422)
        self.assertEqual(self.client.post(self.path,json=dict(preview,confirmed=True,
                         profile_url=URL.replace('first','second'))).status_code,409)
        text = 'Banking & IT — 東京'
        reply = self.client.post(self.path,json=dict(preview,text=text,confirmed=True))
        self.assertEqual(reply.status_code,200,reply.text)
        item = next(r for r in reply.json()['items'] if r['candidate_id']==self.cid)
        self.assertEqual(self.client.get(self.path+'/text').text,text)
        self.assertEqual(self.client.post(self.path,json=dict(preview,confirmed=True)).status_code,409)
        self.assertEqual(self.client.post(self.path+'/analyze',json={}).status_code,422)
        self.mock.assert_not_called()
        body = {'authorized':True,'sha256':item['sha256']}
        self.mock.side_effect = [ModelError('simulated failure'),result(95,'reviewed_page')]
        self.assertEqual(self.client.post(self.path+'/analyze',json=body).status_code,502)
        self.assertEqual(store.candidates(self.job)[0]['score'],60)
        self.assertEqual(self.client.post(self.path+'/analyze',json=body).json()['score'],95)
        self.assertEqual(self.client.post(self.path+'/analyze',json=body).json()['status'],'already_analyzed')
        self.assertEqual(self.mock.call_args.args[0].profile_text,text)
        rows = self.client.get(self.base+'/downloads').json()['items']
        self.assertEqual([a['outcome'] for r in rows for a in r['analysis_attempts']],['failed','analyzed'])
        response = self.client.get(self.base+'/report.zip')
        self.assertEqual(response.status_code,200)
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read('profiles/001.txt').decode(),text)
            self.assertEqual(archive.read('profiles/002.pdf'),b'%PDF-original')
            html = archive.read('Report.html').decode()
            self.assertIn('2 of 3 profiles reviewed',html)
            self.assertIn('山田 花子',html)
            for forbidden in ('<script>','127.0.0.1','private initial text','private@example.org','Pending only'):
                self.assertNotIn(forbidden,html)
            wb = load_workbook(BytesIO(archive.read('Candidates.xlsx')))
            sheet = wb['Ranking']
            self.assertEqual([sheet.cell(4,col).value for col in range(1,6)],[1,'山田 花子',95,60,35])
            self.assertEqual(sheet['B5'].data_type,'s')
            self.assertEqual(sheet['I4'].hyperlink.target,URL)
            self.assertEqual(wb['Evidence']['D4'].value,'Banking')
            for row in (4,5):
                self.assertIn(sheet.cell(row,8).hyperlink.target,archive.namelist())
        self.assertEqual(self.mock.call_count,2)

    def test_fifty_originals_and_pending_replacement(self):
        for i in range(50):
            self.add('review'+str(i),'Same Name',40+i,b'%PDF-'+str(i).encode())
        cid=self.add('stale','Stale',100,b'%PDF-prior')
        store.queue_downloaded_pdf(self.job,cid,'2026-12-12-stale.pdf',b'%PDF-replacement')
        with ZipFile(BytesIO(self.client.get(self.base+'/report.zip').content)) as archive:
            self.assertEqual(len(archive.namelist()),52)
            sheet=load_workbook(BytesIO(archive.read('Candidates.xlsx')))['Ranking']
            self.assertEqual(sheet.max_row,53)
            for i in range(50):
                self.assertEqual(sheet.cell(4+i,3).value,89-i)
                path=sheet.cell(4+i,8).hyperlink.target
                self.assertEqual(archive.read(path),b'%PDF-'+str(49-i).encode())
            self.assertNotIn(b'Stale',archive.read('Report.html'))
        self.mock.assert_not_called()

    def test_identical_review_vectors_show_once_and_preserve_source_files(self):
        from recruiting.recruiter_report import report_data
        from recruiting import embeddings
        self.add('first-123','Another name',60,b'%PDF-2')
        self.add('first','山田 花子',60,b'%PDF-1')
        with store.connect() as db:
            for row in db.execute('SELECT id FROM candidates WHERE job_id=?',(self.job,)).fetchall():
                embeddings.cache(db, 'candidate:'+row[0], 'digest', 'model', embeddings.np.ones((2,3),dtype='<f4'))
        rows = self.client.get(self.base+'/candidates').json()
        self.assertEqual(1,len(rows))
        self.assertEqual(1,len(report_data(self.job,store.get_job(self.job))[1]))
        self.assertEqual(2,len(store.candidates(self.job)))
        with store.connect() as db:
            self.assertEqual(2,db.execute('SELECT count(*) FROM candidate_pdfs').fetchone()[0])
            self.assertEqual(1,db.execute('SELECT count(*) FROM profile_vectors').fetchone()[0])

    def test_progress_and_workbook(self):
        self.assertEqual(self.client.get(self.base+'/report.xlsx').status_code,409)
        self.add('second','Other',75,b'%PDF-other')
        cid=self.add('stale','Pending',99,b'%PDF-old')
        store.queue_downloaded_pdf(self.job,cid,'2026-12-13-pending.pdf',b'%PDF-replacement')
        self.assertTrue(store.queue_page(self.job,self.cid,'Banking'))
        saved=self.client.get('/api/jobs').json()[0]
        self.assertEqual([saved[k] for k in ['found','collected','analyzed']],[3,3,1])
        response=self.client.get(self.base+'/report.xlsx')
        sheet=load_workbook(BytesIO(response.content))['Ranking']
        self.assertEqual(sheet.max_row,4)
        self.assertEqual(sheet['B4'].value,'Other')
        self.assertIsNone(sheet['H4'].hyperlink)
        self.assertTrue(sheet['I4'].hyperlink.target.endswith('/second/'))
        self.mock.assert_not_called()

    def test_role_dates(self):
        from recruiting.role_dates import role_dates
        positions={'current':{'dates':'2023年4月 – 2024年9月'},
                   'previous':{'dates':'January 2021 - Dec 2022'}}
        dates=role_dates(positions)
        self.assertEqual(dates['previous'],'2 yr')
        self.assertEqual(dates['current'],'1 yr 6 mo')
        self.assertIn('3 mo between',dates['interval'])
        positions['previous']['dates']='2021-01 – 2023-03'
        self.assertNotIn('interval',role_dates(positions))
        positions['previous']['dates']='2020 – 2022'
        self.assertNotIn('previous',role_dates(positions))
        self.assertNotIn('interval',role_dates(positions))
        positions['previous']['dates']='2023/02 - 2023/11'
        self.assertNotIn('interval',role_dates(positions))

    @patch.object(api, 'PublicReader')
    def test_stale_public_text_requests_do_not_visit_linkedin(self, factory):
        with patch.object(api,'MANUAL_BROWSER') as viewer:
            reply = self.client.post(self.base+'/public-text',json=dict(candidate_id=self.cid,confirmed=True))
            self.assertEqual(410,reply.status_code)
            factory.assert_not_called()
            viewer.open.assert_not_called()
            self.assertFalse(store.downloaded_pdfs(self.job))
            self.mock.assert_not_called()

    def test_no_guest_fallback_when_signed_out_or_blocked(self):
        from recruiting.remote_browser import RemoteBrowser, RemoteBrowserError
        viewer=RemoteBrowser(self.tmp,require_sign_in=True)
        self.addCleanup(viewer.worker.shutdown)
        from unittest.mock import Mock
        from recruiting import linkedin_account
        context = Mock()
        page = context.new_page.return_value
        page.url = linkedin_account.LOGIN
        page.is_closed.return_value = False
        with patch.object(viewer, '_start', side_effect=lambda: setattr(viewer, '_context', context)):
            opened = viewer.open(self.job, self.cid, 'Sample', URL)
        self.assertEqual('signed_out', opened['account_state'])
        page.goto.assert_called_once_with(linkedin_account.LOGIN, wait_until='domcontentloaded', timeout=30000)
        with self.assertRaisesRegex(RemoteBrowserError, 'sign-in'):
            viewer.export(self.job, opened['session'])
        viewer.close(self.job, opened['session'])
        context.reset_mock()
        viewer._verified=True
        page=viewer._context.new_page.return_value
        page.is_closed.return_value=False
        page.goto.return_value.status=999
        with self.assertRaisesRegex(RemoteBrowserError,'999'):
            viewer.open(self.job,self.cid,'Sample',URL)
        with self.assertRaisesRegex(RemoteBrowserError,'Sign in'):
            viewer.open(self.job,self.cid,'Sample',URL)
        page.goto.assert_called_once()
        page.close.assert_called_once()

    def test_profile_rechecks_saved_browser_and_keeps_verification_interactive(self):
        from unittest.mock import Mock
        from recruiting import linkedin_account as account
        from recruiting.remote_browser import RemoteBrowser
        viewer = RemoteBrowser(self.tmp, require_sign_in=True)
        self.addCleanup(viewer.worker.shutdown)
        context = viewer._context = Mock()
        tab = context.new_page.return_value
        tab.is_closed.return_value = False
        tab.screenshot.return_value = b'fixture'
        tab.evaluate.return_value = {'state':'connected', 'name':'Test Member'}
        destinations = []
        def visit(url, **kwargs):
            destinations.append(url)
            tab.url = url
            return Mock(ok=True, status=200)
        tab.goto.side_effect = visit
        path = self.base+'/browser/'
        with patch.object(api, 'MANUAL_BROWSER', viewer):
            opened = self.client.post(path+'open', json={'candidate_id':self.cid}).json()
            self.assertEqual('connected', opened['account_state'])
            self.assertEqual([account.FEED, URL], destinations)
            self.client.post(path+'close', json={'session':opened['session']}).raise_for_status()
            def challenge(url, **kwargs):
                response = visit(url)
                tab.url = 'https://www.linkedin.com/checkpoint/challenge'
                return response
            tab.goto.side_effect = challenge
            opened = self.client.post(path+'open', json={'candidate_id':self.cid}).json()
            self.assertEqual('verification', opened['account_state'])
            sid = opened['session']
            self.assertEqual(b'fixture', self.client.get(path+'screenshot', params={'session':sid}).content)
            self.assertEqual(409, self.client.post(path+'download', json={'session':sid}).status_code)
            tab.goto.side_effect = visit
            tab.url = account.FEED
            with patch.object(account,'viewer_status',return_value='unknown'):
                reply = self.client.post(path+'interact', json={'session':sid,'action':'profile'})
                self.assertEqual('unknown', reply.json()['account_state'])
                self.assertEqual([account.FEED, URL, URL], destinations)
            reply = self.client.post(path+'interact', json={'session':sid,'action':'profile'})
            self.assertEqual('connected', reply.json()['account_state'])
            self.assertEqual([account.FEED, URL, URL, URL], destinations)
            self.assertEqual(2, context.new_page.call_count)
            self.assertFalse(store.downloaded_pdfs(self.job))
            self.mock.assert_not_called()

    @patch.object(api, 'PublicReader')
    def test_legacy_collection_off(self, factory):
        for path in ('/api/public/connections/start',
                     '/api/public/connections/capture'):
            self.assertEqual(410, self.client.post(path, json={}).status_code)
        factory.assert_not_called()
        self.mock.assert_not_called()

    def test_manual_browser_stores_only_selected_profile_in_chosen_search(self):
        url = 'https://www.linkedin.com/in/second/'
        data = 'Name,URL,Connected On\nSecond Person,'+url+',2026'
        self.client.post('/api/connections/import',data={'owner':'Team'},
                         files={'file':('Connections.csv',data)}).raise_for_status()
        base = self.base+'/browser/'
        sid = 'x'*32
        with patch.object(api,'MANUAL_BROWSER') as browser:
            browser.open.return_value={'session':sid,'candidate':'Sample'}
            self.assertEqual(404,self.client.post(base+'connection',json={'url':URL}).status_code)
            browser.open.assert_not_called()
            for route, target, link in [('open',{'candidate_id':self.cid},URL),('connection',{'url':url},url)]:
                browser.reset_mock()
                self.client.post(base+route,json=target).raise_for_status()
                browser.open.assert_called_once()
                jid,cid,name,opened = browser.open.call_args.args
                self.assertEqual((self.job,link),(jid,opened))
                self.assertEqual(403,self.client.post(base+'download',json={
                    'session':sid,'outstanding_candidate_id':cid}).status_code)
                browser.export.assert_not_called()
                pdf=b'%PDF-original-'+route.encode()
                browser.export.return_value=dict(candidate_id=cid,filename='2026-12-14-'+route+'.pdf',data=pdf)
                saved=self.client.post(base+'download',json={'session':sid})
                self.assertEqual(200,saved.status_code,saved.text)
                browser.export.assert_called_once_with(self.job,sid)
                browser.close.assert_called_once_with(self.job,sid)
                stored=store.get_downloaded_pdf(self.job,saved.json()['candidate_id'])
                self.assertEqual((pdf,'pending',link),(stored['data'],stored['status'],stored['candidate']['profile_url']))
                self.mock.assert_not_called()
            self.assertEqual(409,self.client.post(base+'connection',json={'url':url}).status_code)
            self.assertEqual(2,len(store.downloaded_pdfs(self.job)))
            self.assertFalse(list(self.tmp.rglob('*.pdf')))

    def test_private_search_description_is_editable_without_changing_role(self):
        payload = dict(jd=api.DEMO_JD,settings={},provider='demo',search_description='  Client A  ')
        created = self.client.post('/api/jobs',json=payload)
        self.assertEqual(200,created.status_code,created.text)
        jid=created.json()['id']
        self.assertEqual('Client A',created.json()['search_description'])
        self.assertEqual('Client A',next(j for j in store.jobs() if j['id']==jid)['search_description'])
        before=store.get_job(self.job)
        self.client.post(self.base+'/description',json={'search_description':'Client B'}).raise_for_status()
        self.assertEqual(dict(before,search_description='Client B'),store.get_job(self.job))
        self.assertEqual(422,self.client.post(self.base+'/description',json={'search_description':'x'*241}).status_code)
        self.assertEqual('Client A',store.get_job(jid)['search_description'])
        self.mock.assert_not_called()

    def test_candidate_import_has_no_csv_path(self):
        html = self.client.get('/').text
        self.assertNotIn('Download CSV template', html)
        self.assertNotIn('example.csv', html)
        self.assertIn('id="batch" type="file" accept=".json,application/json"', html)
        self.assertIn('id="candidatePdfs" accept=".pdf,application/pdf" multiple', html)
        self.assertNotIn('parseCSV', self.client.get('/static/app.js').text)
        self.assertEqual(self.client.get('/static/example.csv').status_code, 404)
        for route in ('/pdf/preview', '/connection-pdfs'):
            response = self.client.post(self.base+route, files={'file':('Recruiter.csv',b'name,profile_text')})
            self.assertEqual(response.status_code, 400, response.text)
        self.mock.assert_not_called()

    def test_filtered_inbox_rejects_uncertain_files_and_preserves_queue(self):
        url = 'https://www.linkedin.com/in/person-two/'
        self.client.post('/api/connections/import', data={'owner':'Team'},
            files={'file':('Connections.csv','Name,URL,Connected On\nSecond Person,'+url+',2026')}).raise_for_status()
        path = self.base+'/connection-pdfs'
        def upload(text, owner='Team', name=''):
            with patch.object(api,'extract_text',return_value=text), patch.object(api,'pdf_header_name',return_value=name), patch.object(api,'pdf_annotation_urls',return_value=[]):
                return self.client.post(path,data=dict(owner=owner),
                    files={'file':('Profile.pdf',b'%PDF-fixture')})
        for invalid in ('Second Person', URL, url+'\n'+URL, 'https://www.linkedin.com/in/person/'):
            self.assertEqual(409, upload(invalid).status_code)
        self.assertEqual(409, upload(url,owner='Other').status_code)
        self.assertEqual(409, upload(url,name='Another Person').status_code)
        self.assertEqual(1,len(store.candidates(self.job)))
        self.assertFalse(store.downloaded_pdfs(self.job))
        printed_url = 'https://jp.linkedin.com/in/PERSON-TWO/'
        first=upload(printed_url)
        self.assertEqual('pending', first.json()['status'])
        self.assertTrue(upload(url).json()['duplicate'])
        self.assertEqual(1,len(store.downloaded_pdfs(self.job)))
        self.assertEqual(2,len(store.candidates(self.job)))
        self.mock.assert_not_called()
        with patch.object(api,'extract_text',return_value=printed_url), patch('recruiting.pdf_profiles.pdf_header_name',return_value='Second Person'), patch('recruiting.pdf_profiles.pdf_annotation_urls',return_value=[]):
            review = self.client.post(self.base+'/downloads/'+first.json()['candidate_id']+'/analyze',
                                      json={'authorized':True})
        self.assertEqual('analyzed', review.json().get('status'), review.text)
        self.assertEqual(2,len(store.candidates(self.job)))
        self.assertTrue(upload(url).json()['duplicate'])

    def test_mixed_ranking_provenance(self):
        from recruiting.recruiter_report import report_data
        self.add('second','Other',75,b'%PDF-other')
        self.add('third','Third',60,b'%PDF-third')
        contacts = 'Name,URL,Connected On\nOther,https://www.linkedin.com/in/second/,2025\nThird,https://www.linkedin.com/in/third/,2026'
        self.client.post('/api/connections/import',data={'owner':'Team'},
                         files={'file':('Connections.csv',contacts)}).raise_for_status()
        job = store.get_job(self.job)
        job['sourcing'] = {'registry':{'https://www.linkedin.com/in/second/':{'owner':'public'}}}
        store.update_job(self.job,job)
        labels = ['Connection + Public','Connection']
        self.assertEqual(labels,[r['found'] for r in report_data(self.job,job)[1]])
        sheet=load_workbook(BytesIO(self.client.get(self.base+'/report.xlsx').content))['Ranking']
        self.assertEqual(['Source',*labels],[sheet['Q'+str(i)].value for i in (3,4,5)])
        self.mock.assert_not_called()

    def test_Chromium_signed_out_and_file_import(self):
        self.inbox_browser(shutil.which('chromium') or shutil.which('google-chrome'))

    def test_Brave_pdf_inbox(self):
        self.inbox_browser(shutil.which('brave-browser') or shutil.which('brave'))

    def inbox_browser(self, executable):
        if not executable:
            self.skipTest('Browser unavailable')
        contacts = 'Name,URL,Connected On\nFirst Person,'+URL+',2025\nSecond Person,https://www.linkedin.com/in/person-two/,2026'
        self.client.post('/api/connections/import', data={'owner':'Team'},
                         files={'file':('Connections.csv',contacts)}).raise_for_status()
        unexpected = []
        viewer = patch.object(api,'MANUAL_BROWSER')
        browser_api=viewer.start()
        self.addCleanup(viewer.stop)
        browser_api.account.return_value={'state':'connected','name':'Example Recruiter'}
        browser_api.open.return_value={'session':'x'*32,'candidate':'Sample','filename':'sample.pdf'}
        browser_api.close.return_value={'closed':True}
        browser_api.screenshot.return_value=b''
        def local(route):
            req = route.request
            if not req.url.startswith('http://testserver/') or '/collection/' in req.url:
                unexpected.append(req.url)
                return route.abort()
            response = self.client.request(req.method, req.url, content=req.post_data_buffer,
                                           headers={'content-type':req.headers.get('content-type','')})
            route.fulfill(status=response.status_code,body=response.content,
                          content_type=response.headers.get('content-type','text/plain'))
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox'])
            page = browser.new_page()
            page.add_init_script('''window.fixtureFiles=[new File(['old'], 'old.pdf')];
                window.showDirectoryPicker=async()=>({name:'Fixture',async *values(){
                  for(const file of window.fixtureFiles)yield {kind:'file',name:file.name,getFile:async()=>file};
                }});''')
            page.on('pageerror',lambda e:unexpected.append(str(e)))
            page.route('**/*',local)
            page.goto('http://testserver/')
            expect(page.locator('#home')).to_be_visible()
            expect(page.locator('#linkedinIdentity')).to_have_text('Example Recruiter')
            expect(page.locator('#linkedinRefresh')).to_be_enabled()
            page.locator('.jobRow').first.click()
            browser_api.screenshot.return_value=page.screenshot(type='jpeg')
            expect(page.locator('#manualList button')).to_have_text('Open profile')
            page.locator('#manualList button').click()
            expect(page.locator('#remoteSave')).to_be_enabled()
            self.assertEqual(URL,browser_api.open.call_args.args[-1])
            page.locator('#remoteClose').click()
            expect(page.locator('#remoteDialog')).not_to_be_visible()
            browser_api.export.assert_not_called()
            page.locator('#changeDescription').click()
            page.locator('#editDescription').fill('Tokyo · Payments team')
            page.locator('#descriptionEditor button').first.click()
            expect(page.locator('#jobDescription')).to_have_text('Tokyo · Payments team')
            expect(page.locator('#collectProfiles')).to_be_hidden()
            expect(page.locator('#manualCount')).to_have_text('1 profile to save')
            with patch.object(api.retrieval,'search',return_value=dict(
                    total=0,missing=1,unverified=0,complete=True,items=[])) as lookup:
                page.locator('#addConnections').click()
                expect(page.locator('#localStatus')).to_contain_text('1 team connection still needs')
                expect(page.locator('#localExternal')).to_have_value('0')
                self.assertEqual(0,lookup.call_args.args[2].limits.public)
                page.locator('#closeLocal').click()
            page.locator('#goConnections').click()
            expect(page.locator('#queueOpen')).to_be_hidden()
            expect(page.locator('#queueCollect')).to_be_hidden()
            page.locator('#openProfileImport').click()
            expect(page.locator('#inboxJob option:checked')).to_contain_text('Tokyo · Payments team')
            expect(page.locator('#inboxList button')).to_have_count(2)
            expect(page.locator('#inboxList button').first).to_have_attribute('aria-label','Open profile for 山田 花子')
            page.set_viewport_size({'width':390,'height':800})
            self.assertTrue(page.locator('#pdfInbox').evaluate('el=>el.scrollWidth<=el.clientWidth'))
            source=browser.new_page()
            files=[]
            for slug, name in [('first','First Person'),('person-two','Second Person')]:
                source.set_content(f'<p>www.linkedin.com/in/{slug}/</p><p>{name}</p><p>Experience</p><p>Banking</p>')
                files.append({'name':slug+'.pdf','mimeType':'application/pdf','buffer':source.pdf()})
            page.locator('#inboxWatch').click()
            expect(page.locator('#inboxWatchState')).to_contain_text('Watching Fixture')
            from base64 import b64encode
            page.evaluate('''data=>window.fixtureFiles.push(new File([
                Uint8Array.from(atob(data),x=>x.charCodeAt(0))], 'new.pdf',{type:'application/pdf'}))''',
                b64encode(files[0]['buffer']).decode())
            expect(page.locator('#inboxCount')).to_contain_text('1 ready',timeout=10000)
            expect(page.locator('#inboxErrors')).to_be_empty()
            page.locator('#inboxWatch').click()
            browser_api.export.return_value=dict(candidate_id='connection:https://www.linkedin.com/in/person-two/',
                                                  filename='2026-12-14-second_person.pdf',data=files[1]['buffer'])
            page.locator('#inboxList button').click()
            expect(page.locator('#remoteSave')).to_be_enabled()
            self.assertEqual('https://www.linkedin.com/in/person-two/',browser_api.open.call_args.args[-1])
            browser_api.export.assert_not_called()
            page.locator('#remoteSave').click()
            expect(page.locator('#inboxProgress')).to_contain_text('Saved in this search')
            browser_api.export.assert_called_once()
            self.assertEqual(2,browser_api.open.call_count)
            with page.expect_file_chooser() as chooser:
                page.locator('#inboxChoose').click()
            chooser.value.set_files(files)
            expect(page.locator('#inboxProgress')).to_contain_text('0 saved · 2 already collected')
            expect(page.locator('#inboxList button')).to_have_count(0)
            self.assertEqual(2,len(store.candidates(self.job)))
            self.assertEqual(files[0]['buffer'],store.get_downloaded_pdf(self.job,self.cid)['data'])
            self.mock.assert_not_called()
            page.locator('#inboxReview').click()
            expect(page.locator('#runAnalysis')).to_have_text('Analyze 2 profiles')
            expect(page.locator('#runAnalysis')).to_be_disabled()
            page.locator('#allowAnalysis').check()
            self.mock.return_value=result(95,'recruiter_pdf')
            with patch.object(api.retrieval,'index_reviewed_public',return_value={'complete':True}):
                page.locator('#runAnalysis').click()
                expect(page.locator('#resultNote')).to_contain_text('2 of 2 reviewed')
            self.assertEqual(2,self.mock.call_count)
            self.assertEqual(['analyzed','analyzed'],[r['status'] for r in store.downloaded_pdfs(self.job)])
            self.assertEqual({'Connection','Connection + Public'},
                {p['source_label'] for p in self.client.get(self.base+'/candidates').json()})
            with store.connect() as db:
                self.assertEqual(2,len(list(api.retrieval.sources(db,'',reviewed_job=self.job))))
            page.locator('#enrichPdf').click()
            expect(page.locator('#recruiterPdf')).to_be_visible()
            expect(page.locator('#pdfBatch')).to_be_hidden()
            self.assertEqual([],unexpected)
            from recruiting.public_reader import inspect_public_page, AccessStop
            fixture = browser.new_page()
            html = '''<main><h1>First Person</h1><p>Business Analyst</p><h2>About</h2><p>Banking</p>
                <h2>Experience</h2><p>Analyst at Test</p></main>
                <div role="dialog">Sign in<button aria-label="Dismiss" onclick="this.parentElement.remove()">×</button></div>'''
            fixture.route('**/*', lambda route:route.fulfill(content_type='text/html',body=html))
            fixture.goto(URL)
            saved = inspect_public_page(fixture,'First Person',URL,preview=True)
            self.assertTrue(saved['dismissed'],saved.get('reason'))
            self.assertNotEqual(saved['first_view'],saved['after_view'])
            self.assertIn('Analyst at Test',saved['text'])
            self.assertEqual('complete',saved['status'])
            fixture.set_content('<div role="dialog">Sign in to continue</div>')
            self.assertEqual('restricted',inspect_public_page(fixture,'First Person',URL)['status'])
            fixture.set_content('<main>Multiple instances of unusual activity detected</main>')
            with self.assertRaisesRegex(AccessStop,'unusual activity'):
                inspect_public_page(fixture,'First Person',URL)
            from recruiting.public_reader import _inspect
            fixture.set_content('<main><h1>First Person</h1><p>I investigate unusual activity in bank records.</p></main>')
            self.assertEqual('',_inspect(fixture,URL))
            fixture.set_content('<main><h1>First Person</h1><div role="alert">Please complete security verification.</div></main>')
            with self.assertRaisesRegex(AccessStop,'security verification'):
                _inspect(fixture,URL)
            browser.close()

    def test_Chromium(self):
        self.browser(shutil.which('chromium') or shutil.which('google-chrome'))

    def test_Brave(self):
        self.browser(shutil.which('brave-browser') or shutil.which('brave-browser-stable'))

    def browser(self, executable):
        if not executable:
            self.skipTest('Browser unavailable')
        # Exercise the legacy UI only against an injected browser double.
        viewer = patch.object(api, 'REMOTE_BROWSER')
        viewer.start().account.return_value = {"state":"signed_out"}
        self.addCleanup(viewer.stop)
        self.add('second','Other',75,b'%PDF-second')
        external = []
        # Use real loopback HTTP, including the streamed response and attachment
        # headers. A mocked Playwright route can cancel browser downloads.
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(('127.0.0.1',0))
        host = 'http://127.0.0.1:'+str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(api.app,log_level='error',lifespan='off'))
        worker = Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
        worker.start()
        def shutdown():
            server.should_exit = True
            worker.join(timeout=5)
        self.addCleanup(shutdown)
        deadline = monotonic()+10
        while not server.started and worker.is_alive() and monotonic()<deadline:
            sleep(0.02)
        self.assertTrue(server.started)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox'])
            page = browser.new_page(accept_downloads=True)
            page.on('request',lambda req: external.append(req.url) if not req.url.startswith(host+'/') else None)
            page.goto(host+'/')
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            expect(page.locator('#home')).to_be_visible()
            page.locator('#goConnections').click()
            expect(page.locator('#connectionCount')).to_have_text('No connections imported yet')
            test_one = page.locator('#connections').get_by_role('button', name='Test one profile', exact=True)
            expect(test_one).to_be_visible()
            expect(test_one).to_be_disabled()

            data = ('First Name,Last Name,URL,Email Address,Company,Position,Connected On\n'
                    'Test,One,https://www.linkedin.com/in/example-one,,Example,Project Manager,14 Mar 2024\n'
                    'Test,Two,https://www.linkedin.com/in/example-two,,Bank,QA,12 Apr 2022\n'
                    'Test,Zed,https://www.linkedin.com/in/example-zed,,Example,Analyst,12 Apr 2024')
            page.locator('#listFile').set_input_files([
                {'name':'Sample Owner.csv','mimeType':'text/csv','buffer':data.encode()},
                {'name':'Team.csv','mimeType':'text/csv','buffer':(data.splitlines()[0]+'\n'+data.splitlines()[1]).encode()}])
            page.locator('#fileOwners input').nth(0).fill('Sample Owner')
            page.locator('#fileOwners input').nth(1).fill('Teammate')
            page.locator('#importList').click()
            expect(page.locator('#connectionNote')).to_contain_text('3 new')
            expect(test_one).to_be_enabled()
            expect(page.locator('#connectionRows a')).to_have_count(3)
            page.locator('#connectionQuery').fill('project manager')
            expect(page.locator('#connectionRows a')).to_have_count(1)
            expect(page.locator('#connectionRows a')).to_have_attribute('href','https://www.linkedin.com/in/example-one/')
            expect(page.locator('#connectionRows')).to_contain_text('Sample Owner (14 Mar 2024)')
            page.locator('#profileBatch summary').click()
            html = PAGE.replace(b'/in/first/', b'/in/example-one/')
            page.locator('#profileFiles').set_input_files({'name':'one.html','mimeType':'text/html','buffer':html})
            page.locator('#saveProfileFiles').click()
            expect(page.locator('#batchNote')).to_contain_text('1 saved')
            page.locator('.profileActions button').first.click()
            expect(page.locator('#attachedText')).to_have_value('山田 花子\nBanking & IT\nTokyo')
            page.locator('#cancelText').click()
            page.locator('#closeConnections').click()
            expect(page.locator('#jobs')).not_to_be_visible()
            expect(page.locator('#model')).not_to_be_visible()
            expect(page.locator('.jobRow')).to_contain_text('2 found · 1 collected · 1 analyzed')
            page.locator('.jobRow').click()
            expect(page.locator('#workView')).to_be_visible()
            expect(page.locator('#collectProfiles')).to_contain_text('Collect 1 profile')
            page.locator('#collectProfiles').click()
            expect(page.locator('#collectDialog')).to_contain_text('restrict')
            page.locator('#cancelCollect').click()
            page.locator('#changeView').click()
            expect(page.locator('.rankRow')).to_have_count(1)
            expect(page.locator('.rankRow')).to_contain_text('Other')
            page.locator('#resultScope').select_option('other')
            expect(page.locator('.rankRow')).to_contain_text('山田 花子')
            page.locator('#goAdvanced').click()

            expect(page.locator('#reviewCount')).to_contain_text('1 of 2')
            page.locator('#pageImport summary').click()
            page.locator('#pageFile').set_input_files({'name':'candidate.html','mimeType':'text/html','buffer':PAGE})
            expect(page.locator('#pageText')).to_have_value('山田 花子\nBanking & IT\nTokyo')
            page.locator('#pageText').fill('Banking IT in Tokyo')
            page.locator('#pageConfirm').check()
            page.locator('#pageSave').click()
            expect(page.locator('#pageNote')).to_contain_text('Reviewed text saved')
            self.mock.assert_not_called()
            page.locator('#selectPending').click()
            page.locator('#downloadAuthorized').check()
            with patch.object(api.embeddings,'model_id',side_effect=api.embeddings.EmbeddingError('Offline')):
                with page.expect_response(lambda r: r.url.endswith('/saved/index')) as indexed:
                    page.locator('#analyzeSelected').click()
                self.assertEqual(indexed.value.status,503)
            expect(page.locator('#reviewCount')).to_contain_text('2 of 2')
            expect(page.locator('#reviewList strong').first).to_contain_text('山田 花子')
            with page.expect_download() as download:
                page.locator('#reviewZip').click()
            self.assertTrue(download.value.suggested_filename.endswith('.zip'))
            target = self.tmp/'package.zip'
            download.value.save_as(target)
            with ZipFile(target) as archive:
                archive.extractall(self.tmp/'review')
            offline = browser.new_page(viewport={'width':390,'height':800})
            offline.on('request',lambda r: external.append(r.url) if r.url.startswith('http') else None)
            offline.goto((self.tmp/'review'/'Report.html').as_uri())
            expect(offline.locator('article')).to_have_count(2)
            expect(offline.locator('article h2').first).to_have_text('山田 花子')
            self.assertTrue(offline.evaluate('document.body.scrollWidth <= innerWidth'))
            for link in offline.locator('nav a[href^="profiles/"]').all():
                self.assertTrue((self.tmp/'review'/link.get_attribute('href')).is_file())
            page.locator('#returnRecruiter').click()
            expect(page.locator('#resultView')).to_be_visible()
            page.locator('#goHome').click()
            expect(page.locator('.jobRow')).to_contain_text('2 analyzed')
            page.reload()
            page.locator('.jobRow').click()
            expect(page.locator('.rankRow')).to_have_count(2)
            expect(page.locator('.rankRow').first).to_contain_text('山田 花子')
            expect(page.locator('.rankRow').first).to_contain_text('Text only')
            expect(page.locator('.rankHead')).to_contain_text('Source')
            expect(page.locator('.rankRow .origin').first).to_have_text('Public')
            source = page.locator('#resultSource')
            expect(source).to_contain_text('Public (1)')
            source.select_option('public')
            expect(page.locator('.rankRow')).to_have_count(1)
            expect(page.locator('.rankRow')).to_contain_text('山田 花子')
            source.select_option('connection')
            expect(page.locator('.rankRow')).to_have_count(0)
            source.select_option('other')
            expect(page.locator('.rankRow .rankNo')).to_have_text('#2')
            page.locator('#findPerson').fill('missing-name')
            expect(page.locator('.rankRow')).to_have_count(0)
            page.locator('#findPerson').fill('')
            source.select_option('all')
            expect(page.locator('.rankRow')).to_have_count(2)
            with page.expect_download() as single:
                page.locator('#getExcel').click()
            self.assertTrue(single.value.suggested_filename.endswith('.xlsx'))
            self.assertEqual(load_workbook(BytesIO(single.value.path().read_bytes()))['Ranking']['B4'].value,'山田 花子')
            page.set_viewport_size({'width':390,'height':800})
            self.assertTrue(page.evaluate('document.body.scrollWidth <= innerWidth'))
            with patch.object(api.embeddings,'model_id',return_value='test'), patch.object(
                    api.embeddings,'embed',side_effect=lambda client, texts: api.embeddings.np.ones((len(texts),2),dtype='<f4')):
                page.locator('#searchSaved').click()
                expect(page.locator('.localHit')).to_have_count(1)
                expect(page.locator('#localReviewMode')).to_contain_text('Model default')
                expect(page.locator('.localHit')).to_contain_text('Test One')
                page.locator('.localHit summary').click()
                expect(page.locator('.localHit blockquote')).to_contain_text('Banking')
                page.locator('#selectLocal').click()
                expect(page.locator('#analyzeLocal')).to_be_disabled()
                page.locator('#localConsent').check()
                expect(page.locator('#analyzeLocal')).to_be_enabled()
                self.assertTrue(page.locator('#localResults').evaluate('el=>el.scrollWidth<=el.clientWidth'))
                page.locator('#closeLocal').click()
            page.locator('#showSearchInfo').click()
            expect(page.locator('#savedDescription')).to_have_text('PM job')
            page.locator('#viewConfiguration').click()
            expect(page.locator('#configurationPane')).to_contain_text('Model default')
            self.assertTrue(page.locator('#searchInfo').evaluate('el=>el.scrollWidth<=el.clientWidth'))
            page.locator('#dismissInfo').click()
            page.locator('.rankRow').first.click()
            expect(page.locator('#personName')).to_have_text('山田 花子')
            expect(page.locator('#personInfo')).to_contain_text('Verify financial services scope')
            expect(page.locator('#personInfo script')).to_have_count(0)
            page.locator('#nextPerson').click()
            expect(page.locator('#personName')).to_have_text('Other')
            page.keyboard.press('Escape')
            page.locator('#findPerson').fill('Other')
            expect(page.locator('.rankRow')).to_have_count(1)
            expect(page.locator('.rankRow')).to_contain_text('#2')
            page.locator('#goNew').click()
            expect(page.locator('#welcome')).to_be_visible()
            expect(page.locator('#modelNote')).not_to_be_visible()
            self.assertTrue(page.evaluate('document.body.scrollWidth <= innerWidth'))
            page.locator('#findCandidates').click()
            expect(page.locator('#deskMessage')).to_contain_text('Upload or paste')
            page.locator('#jdFile').set_input_files({'name':'role.txt','mimeType':'text/plain','buffer':b'Banking job'})
            expect(page.locator('#docState')).to_have_text('role.txt')
            expect(page.locator('#jd')).to_have_value('Banking job')
            page.locator('#goConnections').click()
            expect(page.locator('#connectionCount')).to_have_text('3 of 3 profiles')
            page.locator('#connectionQuery').fill('')
            with patch.object(api.embeddings,'model_id',return_value='test'), patch.object(api.embeddings,'embed') as embed:
                page.locator('#indexConnections').click()
                expect(page.locator('#indexStatus')).to_contain_text('1 indexed locally · 2 still need profile text')
                embed.assert_not_called()
            with patch.object(api,'REMOTE_BROWSER') as viewer:
                page.locator('#queueCollect').click()
                page.locator('#queueList').select_option('Sample Owner')
                expect(page.locator('#queuePerson')).to_be_hidden()
                expect(page.locator('#queueSampleName')).to_be_hidden()
                expect(page.locator('#queueState')).to_contain_text('2 remaining')
                expect(page.locator('#queueRemaining')).to_be_disabled()
                page.locator('#queueConsent').check()
                expect(page.locator('#queueRemaining')).to_be_enabled()
                viewer.collect_connection.assert_not_called()
                page.locator('#queueClose').click()
                viewer.collect_connection.return_value = {'text':'Test Two\nQA at Bank','details':False}
                test_one.click()
                page.locator('#queueList').select_option('Sample Owner')
                expect(page.locator('#queueState')).to_contain_text('2 missing')
                expect(page.locator('#queueViewer')).to_have_text('View profile in app')
                picker = page.locator('#queuePerson')
                expect(picker).to_have_value('')
                page.locator('#queueConsent').check()
                expect(page.locator('#queueStart')).to_be_disabled()
                viewer.collect_connection.assert_not_called()
                # Test an already saved contact while other people remain in the queue.
                picker.select_option(label='Test One (saved)')
                expect(page.locator('#queueConsent')).not_to_be_checked()
                expect(page.locator('#queueUrl')).to_contain_text('example-one')
                expect(page.locator('#queueStart')).to_have_text('Retest Test One')
                page.locator('#queueConsent').check()
                viewer.collect_connection.return_value = {
                    'text':'Test One\nAnalyst\nSummary\nBanking\nExperience\nBank',
                    'details':True, 'totals':{'Education':3,'Skills':25}}
                page.locator('#queueStart').click()
                expect(page.locator('#queueSampleName')).to_contain_text('Test One')
                expect(page.locator('#queueIssues')).to_contain_text('Skills (25)')
                expect(page.locator('#queueIssues')).to_contain_text('Education (3)')
                expect(page.locator('#queueRemaining')).to_be_hidden()
                page.locator('#queueReplace').click()
                expect(page.locator('#queueState')).to_contain_text('Saved the reviewed text for Test One')
                expect(page.locator('#queueRemaining')).to_be_visible()
                viewer.collect_connection.assert_called_once_with('Test One','https://www.linkedin.com/in/example-one/')
                page.locator('#queueClose').click()
                viewer.collect_connection.reset_mock()
                viewer.collect_connection.return_value = {'text':'Test Two\nQA at Bank','details':False}
                test_one.click()
                page.locator('#queueList').select_option('Sample Owner')
                picker.select_option(label='Test Two')
                expect(page.locator('#queueStart')).to_have_text('Test Test Two')
                page.locator('#queueConsent').check()
                viewer.collect_connection.side_effect = api.RemoteBrowserError('The app browser could not find the profile name.')
                page.locator('#queueStart').click()
                expect(page.locator('#queueState')).to_contain_text('View profile in app')
                expect(page.locator('#queueState')).to_contain_text('2 remaining')
                expect(page.locator('#queueRemaining')).to_be_hidden()
                expect(page.locator('#queueStart')).to_have_text('Retry Test Two')
                viewer.collect_connection.assert_called_once_with('Test Two','https://www.linkedin.com/in/example-two/')
                viewer.collect_connection.reset_mock(side_effect=True)
                page.locator('#queueStart').click()
                expect(page.locator('#queueState')).to_contain_text('1 remaining')
                expect(page.locator('#queueSampleText')).to_have_value('Test Two\nQA at Bank')
                expect(page.locator('#queueSampleName')).to_contain_text('Test Two')
                expect(page.locator('#queueStart')).to_be_hidden()
                viewer.collect_connection.assert_called_once_with('Test Two','https://www.linkedin.com/in/example-two/')
                page.locator('#queueClose').click()
                page.locator('#queueCollect').click()
                page.locator('#queueList').select_option('Sample Owner')
                expect(page.locator('#queueState')).to_contain_text('1 remaining')
                reason = 'The profile heading does not match the selected name.'
                viewer.collect_connection.side_effect = api.IncompleteProfile(reason)
                page.locator('#queueConsent').check()
                page.locator('#queueRemaining').click()
                expect(page.locator('#queueState')).to_contain_text('Finished.')
                expect(page.locator('#collectionBanner')).to_have_attribute('data-tone','running')
                expect(page.locator('#collectionStatus')).to_contain_text('Finished.')
                expect(page.locator('#collectionStatus')).not_to_contain_text('Test Zed')
                page.locator('#collectionSkipped summary').click()
                expect(page.locator('#skippedList')).to_contain_text('Test Zed')
                expect(page.locator('#skippedList')).to_contain_text(reason)
                page.locator('#queueClose').click()
                page.locator('#queueCollect').click()
                page.locator('#queueList').select_option('Sample Owner')
                expect(page.locator('#queueState')).to_contain_text('1 remaining')
                release = Event()
                def delayed(*args):
                    release.wait(20)
                    raise api.RemoteBrowserError('LinkedIn requested verification.')
                viewer.collect_connection.side_effect = delayed
                page.locator('#queueConsent').check()
                page.locator('#queueRemaining').click()
                try:
                    expect(page.locator('#queueClose')).to_be_enabled()
                    expect(page.locator('#queueSampleText')).to_be_hidden()
                    expect(page.locator('#collectionCurrent')).to_contain_text('Test Zed')
                    page.locator('#queueClose').click()
                    page.locator('#closeConnections').click()
                    expect(page.locator('#collectionBanner')).to_have_attribute('data-tone','running')
                    page.locator('#goHome').click()
                    expect(page.locator('#home')).to_be_visible()
                    page.reload()
                    expect(page.locator('#home')).to_be_visible()
                    page.locator('#goJobs').click()
                    expect(page.locator('#jobRunState')).to_contain_text('Test Zed')
                finally:
                    release.set()
                expect(page.locator('#collectionBanner')).to_have_attribute('data-tone','error')
                expect(page.locator('#collectionStatus')).to_contain_text('verification')
                page.locator('#jobRunOpen').click()
                viewer.collect_connection.side_effect = None
                viewer.collect_connection.return_value = {'text':'Test Zed\nAnalyst\nExperience\nAnalyst at Example','details':False}
                page.locator('#queueResume').click()
                expect(page.locator('#queueState')).to_contain_text('Finished.')
                expect(page.locator('#queueSampleName')).to_contain_text('Latest saved · Test Zed')
                expect(page.locator('#queueSampleText')).to_have_value('Test Zed\nAnalyst\nExperience\nAnalyst at Example')
                self.assertEqual(viewer.collect_connection.call_count, 4)
                viewer.collect_connection.assert_called_with('Test Zed','https://www.linkedin.com/in/example-zed/')
                page.locator('#queueClose').click()
                page.locator('#collectionDismiss').click()
                expect(page.locator('#collectionBanner')).to_be_hidden()
                page.locator('#goNew').click()
                page.locator('#jdDetails summary').click()
                page.locator('#jd').fill('Banking job')
                page.locator('#goConnections').click()
                expect(page.locator('#connectionRows button').filter(has_text='Review text')).to_have_count(3)
                viewer.collect_connection.reset_mock()
                viewer.collect_connection.return_value = {
                    'text':'Test Two\nExperience\nQA at Bank\nEducation\nExample University', 'details':True}
                review = page.locator('#connectionRows > div').filter(has_text='Test Two').get_by_text('Review text')
                review.click()
                page.once('dialog', lambda d: d.accept())
                page.locator('#retestProfile').click()
                expect(page.locator('#attachError')).to_contain_text('Show all')
                expect(page.locator('#attachError')).to_contain_text('Skills')
                expect(page.locator('#saveText')).to_be_disabled()
                page.locator('#cancelText').click()
                review.click()
                expect(page.locator('#attachedText')).to_have_value('Test Two\nQA at Bank')
                page.locator('#cancelText').click()
                viewer.collect_connection.assert_called_once_with('Test Two','https://www.linkedin.com/in/example-two/')
                page.locator('#queueOpen').click()
                page.locator('#queueList').select_option('Sample Owner')
                expect(page.locator('#queueState')).to_contain_text('No missing')
                page.locator('#queueClose').click()
            page.locator('#connectionOwner').select_option('Teammate')
            expect(page.locator('#connectionCount')).to_have_text('1 of 3 profiles')
            page.once('dialog', lambda d: d.accept())
            page.locator('#removeList').click()
            expect(page.locator('#connectionCount')).to_have_text('3 of 3 profiles')
            page.locator('#connectionOwner').select_option('Sample Owner')
            expect(page.locator('#removeList')).to_be_visible()
            self.assertTrue(page.locator('#connections').evaluate('el=>el.scrollWidth<=el.clientWidth'))
            page.once('dialog', lambda d: d.accept())
            page.locator('#removeList').click()
            expect(page.locator('#connectionCount')).to_have_text('No connections imported yet')
            page.keyboard.press('Escape')
            expect(page.locator('#jd')).to_have_value('Banking job')
            self.assertFalse(errors)
            self.assertFalse(external)
            self.mock.assert_called_once()
            browser.close()


class HomepageAccountTests(TestCase):
    """Two isolated browsers. The server sees only intercepted fictional pages."""
    def test_Chromium_accounts(self):
        self.exercise(shutil.which('chromium') or shutil.which('google-chrome'))

    def test_Brave_accounts(self):
        self.exercise(shutil.which('brave-browser') or shutil.which('brave-browser-stable'))

    def exercise(self, executable):
        from urllib.parse import urlsplit
        from recruiting.remote_browser import RemoteBrowser
        if not executable:
            self.skipTest('Browser unavailable')
        stack=ExitStack()
        self.addCleanup(stack.close)
        tmp=Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ,RECRUITING_DB=str(tmp/'empty.db')))
        stack.enter_context(patch.object(api.chatgpt_auth,'status',return_value={
            'connected':True,'email':'test@example.invalid','accounts':[]}))
        stack.enter_context(patch.object(api.chatgpt_auth,'models',return_value=[{'id':'test','name':'Test'}]))
        remote=RemoteBrowser(tmp, require_sign_in=True)
        stack.enter_context(patch.object(api,'REMOTE_BROWSER',remote))
        client=stack.enter_context(TestClient(api.app))
        member=['First Member']
        layout=[None]
        logouts=[]
        profiles=[]
        unexpected=[]

        def fictional_site(route):
            url=urlsplit(route.request.url)
            if url.hostname!='www.linkedin.com':
                unexpected.append(url.hostname)
                return route.abort()
            if url.path=='/login':
                html="""<button style="width:100vw;height:100vh" onclick="
                  document.cookie='fictional=yes; path=/; max-age=3600; Secure';
                  location.href='/feed/';">Sign in</button>"""
            elif url.path=='/feed/' and layout[0] is not None:
                html=layout[0]
            elif url.path=='/feed/':
                html="""<header><nav><button aria-label="Me">Me</button>
                  <a href="/m/logout">Sign out</a></nav></header>
                  <main><h1>Unrelated candidate</h1><article>Another member</article></main>
                  <div class="profile-card-member-details"><h3>"""+member[0]+"""</h3></div>
                  <script>if(!document.cookie.includes('fictional=yes'))
                    document.body.innerHTML='<input name="session_password" type="password">';</script>"""
            elif url.path=='/in/first/':
                profiles.append(url.path)
                html='<main><h1>First Person</h1><a download="profile.pdf" href="data:application/pdf;base64,JVBERi0xLjQKJSVFT0Y=">Save to PDF</a></main>'
            elif url.path=='/m/logout':
                logouts.append(True)
                html='<p>Signed out</p>'
            else:
                return route.abort()
            route.fulfill(content_type='text/html; charset=utf-8',body='<!doctype html><body>'+html+'</body>')

        def start():
            if remote._context is not None:
                return
            remote._playwright=sync_playwright().start()
            remote._context=remote._playwright.chromium.launch_persistent_context(
                str(remote._profile_dir()),executable_path=executable,headless=True,
                args=['--no-sandbox'],service_workers='block')
            remote._context.route('**/*',fictional_site)

        def stop():
            if remote._context:
                remote._context.close()
                remote._context=None
            if remote._playwright:
                remote._playwright.stop()
                remote._playwright=None

        remote._start=start
        stack.callback(remote.worker.shutdown)
        stack.callback(remote._call,stop)

        def local(route):
            request=route.request
            parts=urlsplit(request.url)
            if parts.hostname!='testserver':
                unexpected.append(parts.hostname)
                return route.abort()
            response=client.request(request.method,parts.path+('?'+parts.query if parts.query else ''),
                                    content=request.post_data,headers={'content-type':'application/json'})
            route.fulfill(status=response.status_code,body=response.content,
                          content_type=response.headers.get('content-type','text/plain'))

        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox'])
            page=browser.new_page()
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.route('**/*',local)
            page.goto('http://testserver/')
            chat=page.locator('#chatIdentity')
            who=page.locator('#linkedinIdentity')
            expect(chat).to_have_text('test@example.invalid')
            expect(who).to_have_text('Signed out')
            self.assertIsNone(remote._context)
            self.assertEqual(store.jobs(),[])

            def login():
                expect(page.locator('#remoteScreen')).to_be_visible(timeout=15000)
                expect(page.locator('#remoteSave')).not_to_be_visible()
                expect(page.locator('#remoteProfile')).not_to_be_visible()
                page.locator('#remoteScreen').click(position={'x':55,'y':65})
                expect(page.locator('#remoteStatus')).to_contain_text('Click delivered')
                page.locator('#remoteClose').click()
                expect(who).to_have_text(member[0],timeout=15000)

            page.locator('#linkedinSignIn').click()
            login()
            remote._call(stop)
            page.reload()
            expect(who).to_have_text('First Member',timeout=15000)
            # No member name is exposed on this layout. Ignore feed authors
            # and a hidden copy of the previous user's profile card.
            layout[0] = """<div role="navigation"><a href="/mynetwork/">My network</a>
                <a href="/messaging/">Messaging</a></div>
                <div hidden class="profile-card-member-details"><h3>Stale account</h3></div>
                <article><a href="/in/other/">Wrong person</a><h3>Wrong person</h3></article>"""
            page.locator('#linkedinRefresh').click()
            expect(who).to_have_text('Signed in · name unavailable',timeout=10000)
            expect(page.locator('#linkedinLabel')).to_have_class('signedIn')
            expect(page.locator('#linkedinCheck')).to_be_visible()
            # A delayed Japanese menu can be outside the header. The menu
            # button identifies its owner, without relying on CSS class names.
            layout[0] = """<header><button aria-controls="self" aria-label="自分"
                onclick="setTimeout(()=>document.querySelector('#self').hidden=false,200)">自分</button></header>
                <div id="self" role="menu" hidden><a href="/in/fixture-two/"><h2>テスト 二郎</h2></a></div>
                <main><h1>Unrelated candidate</h1></main>"""
            page.locator('#linkedinRefresh').click()
            expect(who).to_have_text('テスト 二郎',timeout=10000)
            layout[0] = """<div data-view-name="identity-module-actor-profile-view">
                <a href="/in/fixture-two/?trk=test">View profile</a></div>"""
            page.locator('#linkedinRefresh').click()
            expect(who).to_have_text('@fixture-two',timeout=10000)
            layout[0] = None
            page.locator('#linkedinRefresh').click()
            expect(who).to_have_text('First Member',timeout=10000)
            page.once('dialog',lambda d:d.dismiss())
            page.locator('#linkedinLogout').click()
            expect(who).to_have_text('First Member')
            self.assertEqual(logouts,[])
            member[0]='二人目 テスト'
            page.once('dialog',lambda d:d.accept())
            page.locator('#linkedinSwitch').click()
            login()
            page.set_viewport_size({'width':390,'height':800})
            self.assertTrue(page.evaluate('document.body.scrollWidth<=innerWidth'))
            expect(chat).to_have_text('test@example.invalid')
            page.once('dialog',lambda d:d.accept())
            page.locator('#linkedinLogout').click()
            expect(who).to_have_text('Signed out',timeout=12000)
            self.assertEqual(len(logouts),2)
            page.reload()
            expect(who).to_have_text('Signed out')
            expect(chat).to_have_text('test@example.invalid')
            # Open a connection while signed out. Exercise the actual remote
            # screenshot and keep the original search through the login.
            jid = store.save_job({'provider':'chatgpt','approved':True,'role':{'title':'Test'}})
            contacts = 'Name,URL,Connected On\nFirst Person,'+URL+',2025'
            client.post('/api/connections/import',data={'owner':'Team'},
                        files={'file':('Connections.csv',contacts)}).raise_for_status()
            page.evaluate("""([id,url]) => window.openConnectionPdf(id,url,r=>window.saved=r)""",[jid,URL])
            picture = page.locator('#remoteScreen')
            expect(picture).to_be_visible(timeout=15000)
            expect(page.locator('#remoteContinue')).to_be_visible()
            expect(page.locator('#remoteSave')).to_be_disabled()
            self.assertEqual([], profiles)
            previous = picture.get_attribute('src')
            page.locator('#remoteLogin').click()
            expect(picture).not_to_have_attribute('src',previous,timeout=10000)
            picture.click(position={'x':55,'y':65})
            expect(page.locator('#remoteStatus')).to_contain_text('Click delivered')
            page.locator('#remoteContinue').click()
            expect(page.locator('#remoteSave')).to_be_enabled(timeout=15000)
            expect(page.locator('#remoteContinue')).to_be_hidden()
            self.assertEqual(['/in/first/'], profiles)
            page.locator('#remoteSave').click()
            page.wait_for_function("window.saved?.status==='downloaded'",timeout=15000)
            self.assertEqual('pending',store.downloaded_pdfs(jid)[0]['status'])
            expect(who).to_have_text(member[0],timeout=15000)
            self.assertFalse(errors)
            self.assertFalse(unexpected)
            browser.close()
