"""Run the actual app UI and FastAPI routes with temporary SQLite and synthetic exports."""
from contextlib import ExitStack
import os
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright, expect
from recruiting import app as backend, store
from recruiting.provider import stream_failure
from recruiting.remote_browser import PdfUnavailable, RemoteBrowserError, IncompleteProfile, capture_profile_text


class BatchTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, RECRUITING_DB=directory+'/test.sqlite3'))
        stack.enter_context(patch.object(backend.chatgpt_auth, 'status',
                                         return_value={'connected':False,'accounts':[]}))
        self.job = store.save_job({
            'provider':'chatgpt','approved':True,'model':'fixture','jd':'Fixture',
            'settings':{'title':'PM','languages':[],'city':'Tokyo','country':'Japan'},
            'role':{'title':'PM','criteria':[],'role_summary':'PM',
                    'related_keywords':[],'search_terms':['PM','IT','banking']}})
        self.events = []
        self.calls = []
        self.faults = {}
        self.sessions = {}
        stack.enter_context(patch.object(backend, 'REMOTE_BROWSER', self))
        stack.enter_context(patch.object(backend, 'browser_pdf_evidence', return_value=('text', True)))
        stack.enter_context(patch.object(backend, 'save_pdf_analysis', self.analyze))
        self.client = stack.enter_context(TestClient(backend.app))

    def account(self, action):
        self.assertEqual(action,'status')
        return {'state':'signed_out'}

    def candidate(self, name, score, legacy=False, pending=False, url=True):
        row = store.save_candidate(self.job, name, {
            'candidate':{'name':name, 'profile_url':'https://www.linkedin.com/in/'+name+'/' if url else ''},
            'score':score,'analysis':{'current':{},'previous':{},'languages':[],'evidence':[]}},
            pdf_bytes=b'%PDF-legacy' if legacy else None)
        if pending:
            store.queue_downloaded_pdf(self.job, row['id'], '2026-12-12-'+name+'.pdf',
                                       b'%PDF-'+name.encode())
        return row['id']

    def open(self, jid, cid, name, url):
        self.events.append('open '+name)
        sid = uuid4().hex
        self.sessions[sid] = (cid, name)
        return {'session':sid,'candidate':name}

    def export(self, jid, sid):
        cid, name = self.sessions[sid]
        self.events.append('save '+name)
        if name in self.faults:
            raise self.faults[name]
        return {'candidate_id':cid,'filename':'2026-12-12-'+name+'.pdf','data':b'%PDF-new-'+name.encode()}

    def capture_profile(self, jid, sid, cid, name, url):
        self.assertEqual(self.sessions[sid],(cid,name))
        self.events.append('text '+name)
        if name == 'Lake':
            return dict(self.snapshot, text=self.snapshot['text']+'\nExperience\nLed migrations')
        return self.snapshot

    def close(self, jid, sid):
        self.events.append('close '+self.sessions.pop(sid)[1])
        return {'closed':True}

    def analyze(self, jid, candidate, **kwargs):
        self.calls.append(candidate.name)
        if len(self.calls) == 6:
            raise stream_failure({'type':'error','error':{'code':'server_error',
                                  'message':'private text'}}, 'req_fixture')
        return {'score':88}

    def test_atomic_skip_and_identity(self):
        path = '/api/jobs/'+self.job+'/browser/download'
        for legacy in (True,False):
            cid = self.candidate(str(legacy),80,legacy=legacy,pending=not legacy)
            before = store.get_downloaded_pdf(self.job,cid)
            sid = self.open(self.job,cid,str(legacy),'')['session']
            mismatch = self.client.post(path,json={'session':sid,'outstanding_candidate_id':'other'})
            self.assertEqual(mismatch.status_code,409)
            result = self.client.post(path,json={'session':sid,'outstanding_candidate_id':cid})
            self.assertEqual(result.json()['status'],'already_saved')
            self.assertEqual(store.get_downloaded_pdf(self.job,cid),before)

    def test_capture_does_not_replace_a_saved_source(self):
        path = '/api/jobs/'+self.job+'/browser/page'
        cid = self.candidate('Existing',80,pending=True)
        before = store.get_downloaded_pdf(self.job,cid)
        sid = self.open(self.job,cid,'Existing','')['session']
        self.snapshot = {'text':'Existing', 'details':False}
        result = self.client.post(path,json={'session':sid,'outstanding_candidate_id':cid})
        self.assertEqual(result.json()['status'],'already_saved')
        self.assertEqual(store.get_downloaded_pdf(self.job,cid),before)
        self.assertIsNone(store.reviewed_page(self.job,cid))
        self.assertFalse(self.sessions)
        self.assertFalse(self.calls)

    def test_diagnostics(self):
        for event, expected in [
            ({'type':'error','error':{'code':'rate_limit_exceeded'}},'rate limit'),
            ({'type':'error','message':'Usage limit reached private text'},'usage limit'),
            ({'type':'response.incomplete','response':{'incomplete_details':{'reason':'max_output_tokens'}}},'output limit'),
            ({'type':'error'},'without a specific error code')]:
            message = str(stream_failure(event))
            self.assertIn(expected,message)
            self.assertNotIn('private text',message)

    def test_Chromium(self):
        self.exercise(shutil.which('chromium') or shutil.which('google-chrome'))

    def test_Brave(self):
        self.exercise(shutil.which('brave-browser') or shutil.which('brave-browser-stable'))

    def recruiter_flow(self, page):
        # Run the actual HTTP handlers. Isolate all remote services.
        role=backend.RoleAnalysis(title='Project Manager',role_summary='PM',
            search_terms=['PM','IT','Banking'],related_keywords=[],criteria=[
                dict(id='a',requirement='Banking',importance='required',jd_evidence='Banking')])
        leads=[dict(name=name,url='https://www.linkedin.com/in/'+name+'/',
                    evidence='PM in Banking',role_evidence='PM') for name in ['River','Lake']]
        def analysis(candidate,*args,source_kind,retrieved=None):
            self.assertNotEqual(source_kind,'cached_search_summary')
            score=95
            return dict(source_kind=source_kind,score=score,coverage=80,analysis=dict(
                current=dict(title='PM',company='Bank',dates='Apr 2023 – Sep 2024'),
                previous=dict(title='Lead',company='Credit',dates='2021年1月〜2022年12月'),
                languages=[dict(language='Japanese',status='stated',proficiency='N2',quote='JLPT N2')],
                evidence=[],summary='Managed IT projects.'))
        with ExitStack() as stack:
            stack.enter_context(patch.object(backend.chatgpt_auth,'status',return_value={
                'connected':True,'accounts':[],'email':'test@example.invalid'}))
            stack.enter_context(patch.object(backend.chatgpt_auth,'models',return_value=[
                dict(id='fixture',name='fixture',reasoning_efforts=['low','medium','high','xhigh','max']),
                dict(id='fast',name='fast',reasoning_efforts=['none','low'])]))
            stack.enter_context(patch.object(backend,'analyze_role',return_value=role))
            stack.enter_context(patch.object(backend.embeddings,'model_id',return_value='test'))
            stack.enter_context(patch.object(backend.embeddings,'embed',side_effect=lambda client, texts:
                backend.embeddings.np.array([[1.,len(text)] for text in texts],dtype='<f4')))
            stack.enter_context(patch.object(backend.Provider,'discover',return_value=leads))
            calls=stack.enter_context(patch.object(backend,'analyze_candidate',side_effect=analysis))
            page.reload()
            page.locator('#goAdvanced').click()
            level=page.locator('#thinkingLevel')
            expect(level).to_be_enabled()
            jd_level=page.locator('#jdThinking')
            profile_level=page.locator('#profileThinking')
            expect(jd_level).to_have_value('xhigh')
            expect(profile_level).to_have_value('low')
            expect(level.locator('option')).to_have_text(['Model default','Low','Medium','High','Extra high','Max'])
            page.locator('#model').select_option('fast')
            expect(level.locator('option')).to_have_text(['Model default','Instant','Low'])
            expect(jd_level).to_have_value('')
            expect(profile_level).to_have_value('low')
            level.select_option('none')
            page.locator('#model').select_option('fixture')
            expect(level).to_have_value('')
            level.select_option('high')
            expect(jd_level).to_have_value('xhigh')
            expect(profile_level).to_have_value('low')
            page.locator('#returnRecruiter').click()
            page.locator('#goNew').click()
            page.locator('#jdDetails summary').click()
            page.locator('#jd').fill('Banking and project management')
            page.locator('#target').fill('2')
            page.locator('#savedTarget').fill('2')
            page.locator('#publicSavedTarget').fill('1')
            expect(page.locator('#model')).to_have_value('fixture')
            page.locator('#findCandidates').click()
            expect(page.locator('#collectProfiles')).to_contain_text('Collect 2 profiles')
            calls.assert_not_called()
            expect(page.locator('#progressLines')).not_to_contain_text('Initial reviews')
            page.locator('#changeView').click()
            expect(page.locator('.rankRow')).to_have_count(2)
            expect(page.locator('.rankRow').first).to_contain_text('Unscored')
            page.locator('.rankRow').first.click()
            expect(page.locator('#personInfo')).to_contain_text('PM in Banking')
            page.locator('#closePerson').click()
            page.locator('#changeView').click()
            page.locator('#showSearchInfo').click()
            expect(page.locator('#savedDescription')).to_have_text('Banking and project management')
            page.locator('#viewConfiguration').click()
            expect(page.locator('#configurationPane')).to_contain_text('High')
            expect(page.locator('#configurationPane')).to_contain_text('Extra high')
            expect(page.locator('#configurationPane')).to_contain_text('Low')
            expect(page.locator('#configurationPane dt').filter(has_text='Saved public profiles')).to_have_count(1)
            expect(page.locator('#configurationPane')).to_contain_text('Banking')
            expect(page.locator('#configurationPane')).not_to_contain_text('No query recorded')
            page.keyboard.press('Escape')
            self.snapshot={'text':'PM at Bank, JLPT N2','details':False}
            before=len(self.events)
            page.locator('#collectProfiles').click()
            self.assertEqual(len(self.events),before)
            page.evaluate("""() => {
                const timer=window.setTimeout;
                window.setTimeout=(fn,ms,...args)=>timer(fn,ms>=5000?1:ms,...args);
            }""")
            page.locator('#confirmCollect').click()
            expect(page.locator('#pendingCard')).to_be_visible()
            self.assertEqual(self.events[before:], [verb+' '+name for name in ['River','Lake']
                                                  for verb in ['open','text','close']])
            calls.assert_not_called()
            expect(page.locator('#pendingList input:checked')).to_have_count(3)
            expect(page.locator('#catalogueNote')).to_contain_text('1 saved matches pending')
            page.locator('#pendingList input[data-choose^="saved-"]').uncheck()
            page.locator('#pendingList input').first.uncheck()
            expect(page.locator('#runAnalysis')).to_be_disabled()
            page.locator('#allowAnalysis').check()
            expect(page.locator('#runAnalysis')).to_contain_text('Analyze 1 profile')
            calls.side_effect=backend.ModelError('secret trace fixture')
            page.locator('#runAnalysis').click()
            expect(page.locator('#deskMessage')).to_contain_text('Analysis paused')
            expect(page.locator('#deskMessage')).not_to_contain_text('secret trace')
            expect(page.locator('#pendingList input:checked')).to_have_count(1)
            calls.side_effect=analysis
            page.locator('#allowAnalysis').check()
            page.locator('#runAnalysis').click()
            expect(page.locator('.rankRow')).to_have_count(1)
            page.locator('.rankRow').first.click()
            expect(page.locator('#personInfo')).to_contain_text('JLPT N2')
            expect(page.locator('#personInfo')).to_contain_text('3 mo between')
            expect(page.locator('#personInfo')).to_contain_text('1 yr 6 mo')
            page.locator('#closePerson').click()
            page.reload()
            page.locator('.jobRow').first.click()
            expect(page.locator('#runAnalysis')).to_contain_text('Analyze 2 profiles')
            expect(page.locator('#allowAnalysis')).not_to_be_checked()
            self.assertEqual(calls.call_count,2)
            self.assertEqual(calls.call_args.args[3].reasoning_effort,'low')
            page.locator('#goAdvanced').click()
            expect(level).to_have_value('high')
            level.select_option('low')
            profile_level.select_option('medium')
            jd_level.select_option('')
            page.locator('#showAdvancedInfo').click()

            page.locator('#viewConfiguration').click()
            expect(page.locator('#configurationPane')).to_contain_text('High')
            expect(page.locator('#configurationPane')).to_contain_text('Extra high')
            expect(page.locator('#configurationPane')).to_contain_text('Low')
            expect(page.locator('#configurationPane dt').filter(has_text='Saved public profiles')).to_have_count(1)
            page.locator('#dismissInfo').click()
            page.locator('#returnRecruiter').click()
            page.locator('#allowAnalysis').check()
            page.locator('#runAnalysis').click()
            expect(page.locator('.rankRow')).to_have_count(3)
            self.assertEqual(calls.call_count,4)
            self.assertTrue(calls.call_args.kwargs.get('retrieved'))
            self.assertTrue(all(c.args[3].reasoning_effort=='low' for c in calls.call_args_list))

    def exercise(self, executable):
        if not executable:
            self.skipTest('Browser unavailable')
        self.candidate('teamOld',90,legacy=True)
        self.candidate('teamQueued',85,pending=True)
        self.candidate('teamUnlinked',80,url=False)
        other = self.candidate('other',100)
        self.candidate('teamB',65)
        self.candidate('teamA',75)
        self.candidate('teamNone',70)
        self.faults['teamNone'] = PdfUnavailable('no menu item')
        def serve(route):
            req = route.request
            parts = urlsplit(req.url)
            if parts.hostname != 'testserver':
                return route.abort()
            result = self.client.request(req.method,parts.path,content=req.post_data,
                                         headers={'content-type':'application/json'})
            route.fulfill(status=result.status_code,body=result.content,
                          content_type=result.headers.get('content-type','text/plain'))

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox'])
            page = browser.new_page(timezone_id='UTC')
            errors = []
            page.on('pageerror',lambda e: errors.append(str(e)))
            page.route('**/*',serve)
            page.goto('http://testserver/')
            page.locator('#goAdvanced').click()
            page.locator('#jobs').select_option(self.job)
            start = page.locator('#downloadOutstanding')
            status = page.locator('#outstandingStatus')
            expect(start).to_contain_text('(4)')
            page.locator('#filter').fill('team')
            expect(start).to_contain_text('(3)')
            # Record requested waits, without sleeping for each simulated profile.
            page.evaluate("""() => {
              window.waits=[]; const timer=window.setTimeout;
              window.setTimeout=(fn,ms,...args)=>{
                if(ms>=5000){ waits.push(ms); ms=window.hold?30000:1; }
                return timer(fn,ms,...args);
              };
              window.hold=true;
            }""")
            start.click()
            expect(status).to_contain_text('Saving PDF in')
            expect(start).to_be_disabled()
            page.locator('#stopOutstanding').click()
            expect(status).to_contain_text('Stopped')
            self.assertEqual(self.events,['open teamA','close teamA'])
            page.evaluate('window.hold=false;waits=[]')
            start.click()
            expect(status).to_contain_text('Finished · 2 saved · 1 outstanding')
            self.assertEqual(self.events[2:], [verb+' '+name for name in ['teamA','teamNone','teamB']
                                               for verb in ['open','save','close']])
            waits = page.evaluate('waits')
            self.assertEqual(len(waits),5)
            self.assertTrue(all(5000<=wait<=10000 for wait in waits))
            self.assertEqual(self.calls,[])
            expect(page.locator('.queueRow')).to_have_count(4)
            expect(page.locator('.queuePdfBadge')).to_have_count(3)
            self.faults['teamNone'] = RemoteBrowserError('Sign in required')
            page.locator('#filter').fill('')
            page.locator('#sort').select_option('name')
            page.locator('#filter').fill('team')
            start.click()
            expect(status).to_contain_text('Sign in required')
            self.assertFalse(self.sessions)
            self.assertEqual(self.events[-3:],['open teamNone','save teamNone','close teamNone'])
            # Reproduce five successes followed by one failure and eight still selected.
            for i in range(10):
                self.candidate('extra'+str(i),50,pending=True)
            page.locator('#refreshDownloads').click()
            expect(page.locator('.queueRow')).to_have_count(14)
            page.locator('#selectPending').click()
            page.locator('#downloadAuthorized').check()
            page.locator('#analyzeSelected').click()
            summary = page.locator('#downloadedStatus')
            expect(summary).to_contain_text('5 analyzed · 0 need identity review · 8 remaining',timeout=15000)
            expect(summary).to_contain_text('req_fixture')
            expect(summary).not_to_contain_text('private text')
            expect(page.locator('.downloadCheck:checked:not(#downloadAuthorized)')).to_have_count(8)
            failed = page.locator('.analysisTime').filter(has_text='Failed')
            expect(failed).to_contain_text('Started ')
            expect(failed).to_contain_text('JST · Finished ')
            expect(failed).not_to_contain_text('not recorded')
            page.locator('#analyzeSelected').click()
            expect(summary).to_contain_text('8 analyzed',timeout=15000)
            self.assertEqual(len(self.calls),14)
            self.assertEqual(len(set(self.calls)),13)
            self.assertEqual(self.calls[5],self.calls[6])
            page.reload()
            page.locator('#goAdvanced').click()
            page.locator('#jobs').select_option(self.job)
            expect(page.locator('.analysisTime')).to_have_count(15)
            expect(failed).to_have_count(1)
            # The real browser reads a network-isolated profile. Pass that snapshot
            # to the server stub since synchronous Playwright is thread-affine.
            profile = browser.new_page()
            url = 'https://www.linkedin.com/in/other/'
            markup = """<main>
              <h1>other</h1><nav>Ignore</nav><aside>Ignore</aside>
              <button aria-haspopup="menu" onclick="document.body.remove()">More</button>
              <section><h2>About</h2><p hidden id="full">Payments &amp; banking</p>
                <button onclick="document.getElementById('full').hidden=false;this.remove()">…more</button>
              </section>
              <section><h2>Experience</h2><span aria-hidden="true">Project Manager</span><span class="visually-hidden">Project Manager</span>
              <div><span>Example Bank</span><span>2021–2026</span></div>
              <p>Analyst, Previous Firm, 2016–2021</p></section>
              <div style="height:1600px"></div>
              <div id="lazy"></div><footer>Ignore</footer></main>
              <script>onscroll=()=>{if(scrollY>100) document.getElementById('lazy').innerHTML=
               '<p>Education</p><p>Example University</p><p>Languages</p><p>日本語 · English</p><p>Skills</p><p>SQL</p>'}</script>"""
            profile.route('**/*',lambda r:r.fulfill(content_type='text/html; charset=utf-8',body=markup))
            profile.goto(url)
            with self.assertRaises(IncompleteProfile):
                capture_profile_text(profile,url,'someone else')
            self.snapshot = capture_profile_text(profile,url,'other')
            self.assertEqual(self.snapshot['text'].splitlines(),[
                'Contact',url.removeprefix('https://').rstrip('/')+' (LinkedIn)',
                'Skills','SQL','Languages','日本語 · English','other','Summary','Payments & banking',
                'Experience','Project Manager','Example Bank 2021–2026',
                'Analyst, Previous Firm, 2016–2021','Education','Example University'])
            self.assertFalse(self.snapshot['details'])
            # A second layout scrolls an inner pane. Activity is initially
            # the last card. Each subsequent bottom visit loads another card.
            markup = """<div id="pane" style="height:240px;overflow-y:auto">
                <main><h1>other</h1><h2>About</h2><p>Analyst</p>
                <h2>Activity</h2><div style="height:500px">Post</div><a href="/activity/">Show all</a></main>
                </div>
                <script>
                const pane = document.getElementById('pane');
                const column = pane.querySelector('main');
                let visits = 0;
                pane.onscroll = () => {
                    if (pane.scrollTop + pane.clientHeight < pane.scrollHeight - 2) return;
                    visits++;
                    if (visits === 1) {
                        window.firstBottom = performance.now();
                        setTimeout(() => column.insertAdjacentHTML('beforeend',
                          '<section role="button"><h2>Experience</h2><p>Banking</p>' +
                          '<h2>Education</h2><p>Example College</p><a href="/details/education/">Show all 3 educations</a></section>'),
                          10500);
                    } else if (visits === 2) {
                        column.setAttribute('aria-busy','true');
                        setTimeout(() => {
                            column.insertAdjacentHTML('beforeend',
                              '<h2>Skills (25)</h2><p>Databases</p><h2>Languages</h2><p>English</p>');
                            column.removeAttribute('aria-busy');
                        }, 3400);
                    }
                };
                </script>"""
            profile.goto(url)
            delayed = capture_profile_text(profile, url, 'other')
            self.assertGreaterEqual(profile.evaluate('window.firstBottom'), 4950)
            self.assertGreaterEqual(profile.evaluate('visits'), 3)
            self.assertTrue(delayed['details'])
            self.assertEqual(delayed['totals'], {'Education': 3, 'Skills': 25})
            for pair in ('Experience\nBanking','Education\nExample College','Skills\nDatabases','Languages\nEnglish'):
                self.assertIn(pair, delayed['text'])
            self.assertNotIn('Show all', delayed['text'])
            # Some layouts render the member name after a hidden template,
            # or use an accessible heading in place of the traditional h1.
            for heading in ('<h2>other</h2>', '<div role="heading" aria-level="1">other</div>',
                            '<p data-view-name="profile-name">other</p>'):
                profile.set_content(f"""<main hidden><h1>stale</h1></main>
                    <div role="main"><h1 hidden>wrong name</h1>
                    <aside><h1>suggested member</h1></aside>
                    {heading}<h2>Experience</h2><p>Banking</p></div>""")
                result = capture_profile_text(profile, url, 'other')
                self.assertTrue(result['text'].endswith('other\nExperience\nBanking'))
                self.assertNotIn('suggested member', result['text'])
            profile.set_content('<main><h2>different person</h2><aside><h1>other</h1></aside></main>')
            with self.assertRaises(IncompleteProfile):
                capture_profile_text(profile, url, 'other')
            profile.set_content('<main><input name="session_password" type="password"></main>')
            with self.assertRaisesRegex(RemoteBrowserError, 'sign-in form'):
                capture_profile_text(profile, url, 'other')
            page.locator('#filter').fill('other')
            save = page.locator('#saveOutstandingHtml')
            expect(save).to_contain_text('(1)')
            page.evaluate("""() => {
                const timer=window.setTimeout;
                window.setTimeout=(fn,ms,...args)=>timer(fn,ms>=5000?1:ms,...args);
            }""")
            save.click()
            expect(status).to_contain_text('Finished · 1 saved · 0 outstanding')
            self.assertEqual(self.events[-3:],['open other','text other','close other'])
            self.assertEqual(len(self.calls),14)
            self.assertEqual(store.reviewed_page(self.job,other)['text'],self.snapshot['text'])
            expect(page.locator('.queueRow').filter(has_text='other.txt')).to_have_count(1)
            expect(save).to_be_disabled()
            self.recruiter_flow(page)
            self.assertEqual(errors,[])
            browser.close()
