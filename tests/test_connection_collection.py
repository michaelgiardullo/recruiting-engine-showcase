"""Collection tests use an isolated catalogue and never access LinkedIn."""
from contextlib import ExitStack
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import csv
import io
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from recruiting import app as api, retrieval, store
from recruiting.profile_layout import pdf_order
from recruiting.remote_browser import RemoteBrowser, RemoteBrowserError, IncompleteProfile

URL = 'https://www.linkedin.com/in/fixture-1/'
NAME = 'Person 1'
ROOT = '/api/connections/'
TARGET = dict(owner='A', url=URL, name=NAME)
PROFILE = dict(text=NAME+'\nProject Manager\nSummary\nBanking', details=True)


class ConnectionCollectionTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, RECRUITING_DB=str(Path(tmp)/'db')))
        stack.enter_context(patch.object(api, 'collection_job', api.CollectionJob()))
        self.client = stack.enter_context(TestClient(api.app))
        self.viewer = stack.enter_context(patch.object(api, 'REMOTE_BROWSER'))
        self.viewer.collect_connection.return_value = PROFILE
        self.upload('A', [1, 2])
        self.upload('B', [1, 3])

    def upload(self, owner, ids):
        csv = 'Name,URL,Connected On\n' + ''.join(
            f'Person {i},https://jp.linkedin.com/in/fixture-{i}?trk=xyz,2021\n' for i in ids)
        self.client.post(ROOT+'import', data={'owner':owner}, files={'file':('Connections.csv',csv)}).raise_for_status()

    def plan(self, owner='A'):
        return self.client.post(ROOT+'collection/plan', json={'owner':owner}).json()

    def capture(self, **changes):
        return self.client.post(ROOT+'collection/capture',json={**TARGET,'confirmed':True,**changes})

    def wait_for_job(self, status):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            state = self.client.get(ROOT+'collection/status?details=true').json()
            if state['state'] == status:
                return state
            sleep(0.01)
        self.fail(str(state))

    @patch('recruiting.collection_job.uniform', return_value=0)
    @patch.object(api, 'PublicReader')
    def test_public_collection_keeps_restricted_and_moves_on(self, factory, delay):
        read = factory.return_value.__enter__.return_value.read
        read.side_effect = [dict(status='restricted',reason='Sign-in page'),
                            dict(status='complete',text='Person 2\nTitle\nExperience\nAnalyst', details=False)]
        base = '/api/public/connections/'
        self.client.post(base+'start', json=dict(owner='A',confirmed=True,expected=2)).raise_for_status()
        result = self.wait_for_job('finished')
        self.assertEqual((1,1,0), (result['saved'],result['skipped'],result['removed']))
        plan = self.client.post(base+'plan', json=dict(owner='A')).json()
        self.assertEqual([], plan['items'])
        self.assertEqual(URL, plan['restricted'][0]['url'])
        self.assertEqual('Person 2', plan['retests'][0]['name'])
        with store.connect() as db:
            self.assertIn('Sign-in page',api.connections.pdf_checklist(db)[URL])
        read.side_effect = None
        read.return_value = dict(status='complete',text='Person 1\nExperience\nEngineer',
                                 details=False,first_view='preview')
        sample = self.client.post(base+'capture',json=dict(**TARGET,confirmed=True)).json()
        self.assertEqual('preview',sample['first_view'])
        self.assertEqual('already_saved',self.client.post(base+'capture',json=dict(**TARGET,confirmed=True)).json()['status'])
        self.assertEqual(3,read.call_count)
        with store.connect() as db:
            self.assertNotIn(URL, api.connections.pdf_checklist(db))
        self.assertFalse(self.viewer.mock_calls)

    def test_public_reader_distinguishes_site_and_transport_failures(self):
        from recruiting.public_reader import AccessStop, PublicReader
        with PublicReader() as reader:
            reader.context = Mock()
            page = reader.context.new_page.return_value
            page.url = URL
            page.screenshot.return_value = b'view'
            for status in (403,429,999):
                page.goto.return_value = Mock(status=status)
                with self.assertRaisesRegex(AccessStop, f'HTTP {status}') as stopped:
                    reader.read(NAME, URL)
                self.assertEqual(stopped.exception.view, 'dmlldw==')
            page.screenshot.side_effect = RuntimeError('unavailable')
            with self.assertRaisesRegex(AccessStop, 'HTTP 999'):
                reader.read(NAME, URL)
            page.goto.return_value = None
            with self.assertRaisesRegex(RemoteBrowserError, 'no response') as failure:
                reader.read(NAME, URL)
            self.assertNotIsInstance(failure.exception, AccessStop)
            self.assertEqual(5, page.close.call_count)

    @patch.object(api, 'PublicReader')
    def test_public_warning_stops_job(self, factory):
        from recruiting.public_reader import AccessStop
        read = factory.return_value.__enter__.return_value.read
        read.side_effect = AccessStop('Site warning')
        read.side_effect.view = 'dmlldw=='
        base = '/api/public/connections/'
        self.client.post(base+'start',json=dict(owner='A',confirmed=True,expected=2)).raise_for_status()
        state = self.wait_for_job('blocked')
        self.assertTrue(state['halted'])
        self.assertTrue(state['has_view'])
        self.assertNotIn('dmlldw==', str(state))
        path = base+'stopped-view?run_id='
        self.assertEqual(404, self.client.get(path+'wrong').status_code)
        self.assertEqual('dmlldw==', self.client.get(path+state['id']).json()['view'])
        for action in ('skip','resume'):
            self.assertEqual(409,self.client.post(base+'control',json=dict(action=action,id=state['id'])).status_code)
        read.assert_called_once()
        self.assertEqual(2, len(self.plan()['items']))
        self.client.post(base+'control',json=dict(action='stop',id=state['id'])).raise_for_status()
        self.assertEqual(404, self.client.get(path+state['id']).status_code)
        result = self.client.post(base+'capture',json=dict(**TARGET,confirmed=True)).json()
        self.assertEqual(dict(status='blocked',reason='Site warning',first_view='dmlldw=='),result)
        self.assertEqual(2, len(self.plan()['items']))

    def test_background_start_pause_resume_and_unchanged_storage(self):
        entered, release = Event(), Event()
        def delayed(name,url):
            entered.set()
            release.wait(3)
            return dict(text=name+'\nHeadline\nAnalyst',details=False)
        self.viewer.collect_connection.side_effect = delayed
        body = dict(owner='A',confirmed=True,expected=2)
        start = ROOT+'collection/start'
        self.assertEqual(self.client.post(start,json={**body,'confirmed':False}).status_code,422)
        self.assertEqual(self.client.post(start,json={**body,'expected':1}).status_code,409)
        run = self.client.post(start,json=body).json()
        def control(action):
            return self.client.post(ROOT+'collection/control',json=dict(id=run['id'],action=action))
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.client.post(start,json=body).status_code,409)
            self.assertEqual(self.client.post(ROOT+'search',json={}).json()['total'],3)
            self.assertEqual(self.client.get('/api/jobs').json(),[])
            self.assertEqual(self.capture().status_code,409)
            self.assertEqual(control('pause').json()['state'],'pausing')
        finally:
            release.set()
        state = self.wait_for_job('paused')
        self.assertEqual((1,1,NAME),(state['saved'],state['remaining'],state['latest']['name']))
        control('resume').raise_for_status()
        self.assertEqual('Person 2',self.wait_for_job('finished')['latest']['name'])
        self.assertEqual(2,self.viewer.collect_connection.call_count)
        self.assertEqual(control('dismiss').json()['state'],'idle')
        self.assertEqual(control('resume').status_code,409)

    def test_removed_csv_owner_isolation_and_transient_errors(self):
        self.upload('A',[1,2,3,4])
        self.viewer.collect_connection.side_effect = [
            api.InsufficientProfile('No title, About or Experience found.'),
            IncompleteProfile('Wrong name'), api.RemoteBrowserError('Check sign-in'), PROFILE, PROFILE]
        with patch('recruiting.collection_job.uniform',return_value=0):
            run = self.client.post(ROOT+'collection/start',json=dict(owner='A',confirmed=True,expected=4)).json()
            blocked = self.wait_for_job('blocked')
            self.assertEqual((1,1,2),(blocked['removed'],blocked['skipped'],blocked['remaining']))
            self.assertIn('sign-in',blocked['message'])
            self.assertEqual('Person 2',blocked['last_issue']['name'])
            self.client.post(ROOT+'collection/control',json=dict(id=run['id'],action='resume')).raise_for_status()
            self.assertEqual(2,self.wait_for_job('finished')['saved'])
        export = self.client.get(ROOT+'removed.csv')
        rows = list(csv.reader(io.StringIO(export.content.decode('utf-8-sig'))))
        self.assertEqual(2,len(rows))
        self.assertEqual([NAME,URL,'A'],rows[1][:3])
        self.assertEqual(['Person 2'],[r['name'] for r in self.plan()['items']])
        self.assertIn(NAME,[r['name'] for r in self.plan('B')['items']])
        self.upload('A',[1,2,3,4])
        self.assertNotIn(NAME,[r['name'] for r in self.plan()['items']])
        with store.connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM connection_text WHERE profile_url=?',(URL,)).fetchone())

    def test_only_verified_missing_all_three_can_be_removed(self):
        from recruiting.remote_browser import capture_profile_text, InsufficientProfile
        page = Mock(url=URL)
        header = page.wait_for_function.return_value
        def read(body, **status):
            header.evaluate.side_effect=[NAME, dict(url=URL,name=NAME,text=NAME+'\n'+body,details=False,**status)]
            return capture_profile_text(page,URL,NAME,connection=True)
        for body in ['Analyst\nActivity\nPost', 'About\nBanking\nActivity\nPost', 'Experience\nAnalyst',
                     '自己紹介\n管理', '職歴\n営業']:
            self.assertIn(NAME,read(body,settled=True)['text'])
        with self.assertRaises(InsufficientProfile):
            read('He/Him\nOntario, Canada\n162 connections\nActivity\nComment',settled=True,locationText='Ontario, Canada')
        for options in [dict(settled=False),dict(failed=True,settled=True),dict(settled=True,totals={'Experience':2})]:
            with self.assertRaises(RemoteBrowserError) as failure:
                read('Activity\nPost',**options)
            self.assertNotIsInstance(failure.exception,InsufficientProfile)

    def test_thousand_resume_shared_owners_and_retrieval(self):
        self.upload('A', range(1,1001))
        self.assertEqual(len(self.plan()['items']), 1000)
        self.viewer.collect_connection.assert_not_called()
        self.assertEqual(self.capture().json(), {'status':'saved','details':True})
        self.assertEqual(len(self.plan()['items']), 999)
        self.assertEqual(self.plan()['retests'], [dict(name=NAME, url=URL)])
        self.assertEqual([x['name'] for x in self.plan('B')['items']], ['Person 3'])
        self.assertEqual(self.capture(owner='B').json()['status'], 'already_saved')
        self.viewer.collect_connection.assert_called_once_with(NAME, URL)
        with store.connect() as db:
            doc, = retrieval.sources(db, '')
            self.assertEqual(doc.text, PROFILE['text'])
            self.assertEqual('connection', doc.source)
            self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0], 0)

    def test_denied_changed_and_untrusted_targets(self):
        self.assertEqual(422, self.capture(confirmed=False).status_code)
        for changes in [dict(owner='C'),dict(name='Fake'),dict(url='https://example.invalid/')]:
            self.assertEqual(409,self.capture(**changes).status_code)
        self.viewer.collect_connection.assert_not_called()
        self.viewer.collect_connection.side_effect = IncompleteProfile('mismatch')
        self.assertEqual(409,self.capture().status_code)
        self.assertEqual(len(self.plan()['items']),2)
        def remove(*args):
            self.client.post(ROOT+'remove',data={'owner':'A'}).raise_for_status()
            return PROFILE
        self.viewer.collect_connection.side_effect = remove
        self.assertEqual(409,self.capture().status_code)
        self.assertEqual(len(self.plan('B')['items']),2)

    def test_files_added_during_collection_are_quiet(self):
        jid = store.save_job(dict(provider='chatgpt'))
        def candidate(i):
            link = f'https://jp.linkedin.com/in/Fixture-{i}/?trk=test'
            return store.save_candidate(jid,str(i),dict(candidate=dict(
                name=f'Person {i}',profile_url=link)))['id']
        first, second = candidate(1), candidate(2)
        def save_during_visit(name, url):
            store.queue_page(jid,first,PROFILE['text'])
            store.queue_downloaded_pdf(jid,second,'2026-12-14-person_2.pdf',b'%PDF-test')
            raise IncompleteProfile('The profile heading does not match the selected name.')
        self.viewer.collect_connection.side_effect = save_during_visit
        with patch('recruiting.collection_job.uniform',return_value=0):
            self.client.post(ROOT+'collection/start',json=dict(owner='A',confirmed=True,expected=2)).raise_for_status()
            state = self.wait_for_job('finished')
        self.viewer.collect_connection.assert_called_once_with(NAME, URL)
        self.assertEqual((2,0,0,0),(state['existing'],state['skipped'],state['saved'],state['removed']))
        self.assertEqual([],state['issues'])
        self.assertIsNone(state['last_issue'])
        self.assertEqual([],self.plan()['items'])
        with store.connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM connection_text').fetchone())

    def test_existing_pages_and_concurrent_edits(self):
        jid = store.save_job(dict(provider='chatgpt'))
        cid = store.save_candidate(jid,'a',dict(candidate=dict(name=NAME,profile_url=URL)))['id']
        store.queue_page(jid,cid,PROFILE['text'])
        self.assertEqual([x['name'] for x in self.plan()['items']], ['Person 2'])
        store.delete_job(jid)
        def save(*args):
            self.client.post(ROOT+'attach',json=dict(url=URL,text='Manual',confirmed=True)).raise_for_status()
            return PROFILE
        self.viewer.collect_connection.side_effect = save
        self.assertEqual(self.capture().json()['status'], 'already_saved')
        self.assertEqual('Manual',self.client.post(ROOT+'text',data={'url':URL}).json()['text'])

    def test_viewer_is_separate_from_job(self):
        self.viewer.open.return_value = {'session':'a'*32}
        self.client.post(ROOT+'browser/open',json=TARGET).raise_for_status()
        self.viewer.open.assert_called_once_with(api.CONNECTION_VIEWER, URL, NAME, URL)
        self.viewer.close.return_value = {'closed':True}
        self.client.post(ROOT+'browser/close',json={'session':'a'*32}).raise_for_status()
        self.viewer.close.assert_called_once_with(api.CONNECTION_VIEWER,'a'*32)
        self.viewer.collect_connection.assert_not_called()

    def test_browser_closes_on_rate_limit_redirect_and_mismatch(self):
        browser = RemoteBrowser('.')
        self.addCleanup(browser.worker.shutdown)
        browser._context = Mock()
        page = browser._context.new_page.return_value
        page.is_closed.return_value = False
        for ok, dest in [(False, URL), (True,'https://www.linkedin.com/login'), (True,URL)]:
            page.url = dest
            page.goto.return_value.ok = ok
            with patch('recruiting.remote_browser.capture_profile_text',
                       side_effect=IncompleteProfile('wrong person')) as read:
                with self.assertRaises(RemoteBrowserError):
                    browser.collect_connection(NAME,URL)
                self.assertEqual(read.call_count, int(ok and dest == URL))
            self.assertIsNone(browser._page)
        self.assertEqual(page.close.call_count,3)
        self.assertEqual(page.goto.call_count,3)

    def test_capture_diagnostics_and_retry_keep_the_same_target(self):
        browser = RemoteBrowser('.')
        self.addCleanup(browser.worker.shutdown)
        browser._context = Mock()
        page = browser._context.new_page.return_value
        page.goto.return_value.ok = True
        page.is_closed.return_value = False
        page.wait_for_function.side_effect = TimeoutError('sensitive page contents')
        with patch.object(api, 'REMOTE_BROWSER', browser):
            for path, reason in [('/checkpoint/challenge', 'verification'),
                                 ('/login', 'sign-in'), ('/in/fixture-1/', 'find the profile name')]:
                page.url = 'https://www.linkedin.com' + path
                response = self.capture()
                self.assertEqual(response.status_code, 409)
                self.assertIn(reason, response.json()['detail'])
                self.assertNotIn('sensitive', response.text)
                self.assertEqual(len(self.plan()['items']), 2)
                self.assertIsNone(browser._page)
            page.wait_for_function.side_effect = None
            header = page.wait_for_function.return_value
            header.evaluate.side_effect = [NAME, RuntimeError('sensitive page contents')]
            response = self.capture()
            self.assertIn('read the profile sections', response.json()['detail'])
            self.assertNotIn('sensitive', response.text)
            header.dispose.assert_called_once()
            self.assertEqual(len(self.plan()['items']), 2)

    def test_pdf_text_order_and_preservation(self):
        lines = [NAME,'Program Lead','Tokyo','自己紹介','Payments','Experience','PM',
                 'Bank · Full-time','2020 – 2024','Built product','Education','School',
                 'Top Skills','SQL','Languages','Japanese','Projects','Project detail']
        self.assertEqual(pdf_order(lines,URL,NAME).splitlines(),[
            'Contact','www.linkedin.com/in/fixture-1 (LinkedIn)','Top Skills','SQL','Languages','Japanese',
            NAME,'Program Lead','Tokyo','Summary','Payments','Experience','Bank · Full-time','PM',
            '2020 – 2024','Built product','Education','School','Projects','Project detail'])

    def test_retest_preview_never_moves_the_queue_or_replaces_concurrent_edits(self):
        self.assertEqual(self.capture(preview_only=True).status_code, 409)
        self.viewer.collect_connection.assert_not_called()
        self.capture().raise_for_status()
        def read():
            return self.client.post(ROOT+'text', data={'url':URL}).json()

        stored = read()
        fresh = NAME + '\nExperience\nNew role\nEducation\nExample College'
        self.viewer.collect_connection.return_value = dict(text=fresh, details=True)
        preview = self.capture(preview_only=True).json()
        self.assertEqual(preview, dict(status='preview', text=fresh, details=True))
        self.assertEqual(read(), stored)
        self.assertEqual([p['name'] for p in self.plan()['items']], ['Person 2'])
        save = dict(url=URL, text=fresh, confirmed=True, replace=True, previous_digest=stored['digest'])
        self.client.post(ROOT+'attach', json=save).raise_for_status()
        self.assertEqual(read()['text'], fresh)
        stale = self.client.post(ROOT+'attach', json={**save, 'text':'Old copy'})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(read()['text'], fresh)

    def test_activity_cutoff_rejected_without_saving(self):
        browser = RemoteBrowser('.')
        self.addCleanup(browser.worker.shutdown)
        browser._context = Mock()
        page = browser._context.new_page.return_value
        page.is_closed.return_value = False
        page.url = URL
        snapshot = dict(url=URL, name=NAME, text=NAME+'\nAbout\nGIS\nActivity\nComment\nShow all', details=True)
        page.wait_for_function.return_value.evaluate.side_effect = [NAME, snapshot]
        with patch.object(api, 'REMOTE_BROWSER', browser):
            response = self.capture()
        self.assertEqual(response.status_code, 409)
        self.assertIn('Activity', response.json()['detail'])
        self.assertEqual(len(self.plan()['items']), 2)
