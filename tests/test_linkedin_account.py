"""Local-only account controls. No real authentication or live web pages."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from recruiting import app as api, linkedin_account as account
from recruiting.remote_browser import RemoteBrowser, RemoteBrowserError


class AccountTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(TemporaryDirectory()))
        self.browser = RemoteBrowser(tmp)
        stack.callback(self.browser.worker.shutdown)
        stack.enter_context(patch.object(api,'REMOTE_BROWSER',self.browser))
        self.client = stack.enter_context(TestClient(api.app))

    def test_first_run_and_rejected_changes_never_start_browser(self):
        with patch.object(self.browser,'_start') as start:
            self.assertEqual(self.client.post('/api/linkedin/status').json(),{'state':'signed_out'})
            for body,code in [({'action':'switch'},400),({'action':'signin','url':'https://example.invalid'},422),
                              ({'action':'delete'},422)]:
                self.assertEqual(self.client.post('/api/linkedin/browser/open',json=body).status_code,code)
            self.assertEqual(self.client.post('/api/linkedin/logout',json={'confirmed':False}).status_code,422)
            self.assertEqual(self.client.post('/api/linkedin/logout',json={'confirmed':True},
                headers={'origin':'https://example.invalid'}).status_code,403)
            start.assert_not_called()

    def test_account_does_not_replace_a_candidate(self):
        self.browser._page=Mock()
        self.browser._page.is_closed.return_value=False
        self.browser._job='existing'
        for action in ('status','switch','signin','logout'):
            with self.assertRaises(RemoteBrowserError):
                self.browser.account(action)
        self.browser._page.close.assert_not_called()

    def test_login_is_fixed_and_viewer_session_is_scoped(self):
        context=self.browser._context=Mock()
        page=context.new_page.return_value
        page.url='https://www.linkedin.com/login?token=should-never-appear'
        page.is_closed.return_value=False
        result=self.client.post('/api/linkedin/browser/open',json={'action':'signin'}).json()
        page.goto.assert_called_once_with(account.LOGIN,wait_until='domcontentloaded',timeout=30000)
        self.assertEqual(set(result),{'candidate','session'})
        body={'session':result['session']}
        self.assertEqual(self.client.post('/api/connections/browser/close',json=body).status_code,409)
        self.assertEqual(self.client.post('/api/linkedin/browser/interact',json={**body,'action':'profile'}).status_code,400)
        self.client.post('/api/linkedin/browser/close',json=body).raise_for_status()
        self.assertEqual(self.client.post('/api/linkedin/browser/close',json=body).status_code,409)
        context.clear_cookies.assert_not_called()

    def test_challenge_offsite_and_offline(self):
        context=self.browser._context=Mock()
        page=context.new_page.return_value
        page.goto.return_value.status=200
        page.locator.return_value.first.is_visible.return_value=False
        for url,state in [('https://www.linkedin.com/login','signed_out'),
                          ('https://www.linkedin.com/checkpoint/challenge','verification'),
                          ('https://www.linkedin.com/in/a-candidate/','unknown'),
                          ('https://example.invalid/feed/','unknown')]:
            page.url=url
            self.assertEqual(self.browser.account('status'),{'state':state})
        self.assertEqual(page.close.call_count,4)
        page.goto.side_effect=RuntimeError('offline')
        self.assertEqual(self.browser.account('status'),{'state':'unknown'})
        self.assertEqual(self.browser.account('logout'),{'state':'signed_out','local_only':True})
        domains=context.clear_cookies.call_args.kwargs['domain']
        for host in ['.linkedin.com','www.linkedin.com','.www.linkedin.com','linkedin.com']:
            self.assertTrue(domains.fullmatch(host))
        for host in ['chatgpt.com','.google.com','fakelinkedin.com','linkedin.com.example.org']:
            self.assertFalse(domains.fullmatch(host))

    def test_name_lookup_failure_preserves_verified_session(self):
        page=Mock(url=account.FEED)
        page.evaluate.return_value={'state':'connected'}
        with patch.object(account,'monotonic',side_effect=[0,0,0.5,2]), \
             patch.object(account,'_open_me',side_effect=TimeoutError) as lookup:
            self.assertEqual(account._feed_status(page),{'state':'connected'})
            lookup.assert_called_once()

    def test_login_or_challenge_during_render_wins_over_old_name(self):
        for target,state in [('login','signed_out'),('checkpoint/challenge','verification')]:
            page=Mock(url=account.FEED)
            def redirect(*args):
                page.url=account.FEED.replace('feed/',target)
                return {'state':'connected','name':'Old member'}
            page.evaluate.side_effect=redirect
            self.assertEqual(account._feed_status(page),{'state':state})

    def test_feed_url_without_account_evidence_is_not_enough(self):
        page=Mock(url=account.FEED)
        page.evaluate.return_value={'state':'unknown'}
        with patch.object(account,'monotonic',side_effect=[0,7]):
            self.assertEqual(account._feed_status(page),{'state':'unknown'})
