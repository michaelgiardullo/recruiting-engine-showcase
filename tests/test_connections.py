import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from recruiting.app import app
from recruiting import store

HEADER = 'First Name,Last Name,URL,Email Address,Company,Position,Connected On\n'
SHORT = 'First Name,Last Name,URL,Connected On\n'
LINK = 'https://www.linkedin.com/in/example/'
EXAMPLE = ('\ufeffNotes:\r\n"Some emails may be missing, even for connections."\r\n\r\n' + HEADER +
           'A,田中,https://jp.linkedin.com/in/EXAMPLE/ja?trk=abc,private@example.org,'
           '"Test, Inc.","Project\nManager",14 Mar 2024\n'
           'A,田中,https://www.linkedin.com/in/another,,Other,ＰＭ,02 Jan 2020\n')
REDUCED = SHORT + 'A,田中,' + LINK + ',1 Apr 2022\n'


class ConnectionTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'db.sqlite3'
        env = patch.dict(os.environ, RECRUITING_DB=str(self.path))
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def upload(self, content, owner='Sample Owner', filename='Connections.csv'):
        return self.client.post('/api/connections/import', data={'owner':owner},
                                files={'file':(filename, content, 'text/csv')})

    def search(self, **filters):
        return self.client.post('/api/connections/search', json=filters).json()

    def test_realistic_shape_no_email_no_job(self):
        self.assertEqual(2, self.upload(EXAMPLE).json()['added'])
        self.assertEqual(2, self.search(query='田中')['matched'])
        self.assertEqual(1, self.search(query='pm')['matched'])
        hit, = self.search(query='PROJECT manager Test')['people']
        self.assertEqual(LINK, hit['url'])
        self.assertEqual('Test, Inc.', hit['roles'][0]['company'])
        self.assertEqual([dict(owner='Sample Owner',date='14 Mar 2024')], hit['via'])
        self.assertNotIn(b'private@example.org', self.path.read_bytes())
        self.assertNotIn('private@example.org', str(self.search()))
        self.assertEqual([], store.jobs())

    def test_shared_links_refresh_and_removal(self):
        self.upload(EXAMPLE)
        self.assertEqual(1, self.upload(REDUCED, 'Pat').json()['matched'])
        self.assertEqual(0, self.upload(REDUCED, '  sample owner ').json()['added'])
        self.assertEqual(2, self.search()['total'])
        hit, = self.search(owner='Pat',query='manager')['people']
        self.assertEqual({'Sample Owner','Pat'}, {v['owner'] for v in hit['via']})
        self.assertEqual(2, self.client.post('/api/connections/remove', data={'owner':'Sample Owner'}).json()['removed'])
        result = self.search()
        self.assertEqual(['Pat'], result['owners'])
        self.assertEqual(1, result['total'])
        self.assertEqual([], result['people'][0]['roles'])

    def test_skip_invalid_links_and_report_duplicates(self):
        bad = ['', 'javascript:alert(1)', 'https://linkedin.com.evil.test/in/name/',
               LINK+'posts/', 'https://linkedin.com/in/%2e%2e/', 'https://linkedin.com/in/a%2fb']
        data = REDUCED + 'A,田中,http://linkedin.com/in/example?utm=x,\n' + 'missing,columns\n'
        data += ''.join('A,B,' + url + ',\n' for url in bad)
        result = self.upload(data).json()
        self.assertEqual((1, 1, len(bad)+1), (result['added'],result['duplicates'],result['skipped']))

    def test_invalid_file_leaves_existing_data_alone(self):
        self.upload(REDUCED)
        for content in (b'\xff', HEADER, 'Name,Company\nA,X', EXAMPLE + '"unclosed', 'Name,URL,URL,Connected On'):
            self.assertEqual(400, self.upload(content).status_code)
        self.assertEqual(400, self.upload(EXAMPLE, owner='  ').status_code)
        self.assertEqual(400, self.upload(EXAMPLE, filename='archive.zip').status_code)
        self.assertEqual(1, self.search()['total'])

    def test_reordered_columns_and_pagination(self):
        data = 'Connected On,URL,Name\n' + ''.join(
            f'2026-01-02,https://linkedin.com/in/test-{i},Example {i}\n' for i in range(51))
        self.assertEqual(51, self.upload(data).json()['added'])
        first, last = self.search(), self.search(page=2)
        self.assertEqual((2,50,1),(first['pages'],len(first['people']),len(last['people'])))
        self.assertEqual(51,len({p['url'] for p in first['people'] + last['people']}))

    def test_manual_browser_does_not_enable_background_collection(self):
        from recruiting import app as api
        self.assertIsNone(api.REMOTE_BROWSER)
        self.assertIn('data-files-only',self.client.get('/').text)
        with patch('recruiting.remote_browser.RemoteBrowser._start') as start:
            with patch.object(api.MANUAL_BROWSER,'account',return_value={'state':'signed_out'}) as account:
                self.assertEqual('signed_out',self.client.post('/api/linkedin/status').json()['state'])
                account.assert_called_once_with('status')
            for path in ('connections/browser/open','connections/collection/capture',
                         'connections/collection/start','connections/collection/control',
                         'jobs/demo/browser/page','jobs/demo/browser/save'):
                self.assertEqual(403,self.client.post('/api/'+path,json={}).status_code,path)
            start.assert_not_called()
        self.assertEqual('idle',api.collection_job.status()['state'])

    def test_pdf_checklist_and_explicit_incomplete_upgrade(self):
        self.upload(EXAMPLE)
        self.upload(REDUCED, 'Pat')
        self.assertEqual(2,self.search(needs_pdf=True)['matched'])
        attach = lambda text, upgrade=False: self.client.post('/api/connections/attach',
            json={'url':LINK,'text':text,'confirmed':True,'upgrade_incomplete':upgrade})
        partial='Headline: Analyst\nExperience\nEducation\nSchool'
        full='Headline: Analyst\n職歴\nBank A'
        attach(partial).raise_for_status()
        self.assertEqual(1,self.search(owner='Pat',needs_pdf=True)['matched'])
        export=self.client.post('/api/connections/needs-pdf.csv',json={'owner':'Pat'}).content.decode('utf-8-sig')
        self.assertEqual(1,export.count(LINK))
        self.assertIn('No readable Experience',export)
        self.assertNotIn('another',export)
        self.assertEqual(409,attach(full).status_code)
        self.assertEqual(409,attach('About: sales',True).status_code)
        attach(full,True).raise_for_status()
        self.assertEqual(409,attach('Experience: other',True).status_code)
        self.assertEqual(0,self.search(owner='Pat',needs_pdf=True)['matched'])
        self.assertEqual(1,self.search(needs_pdf=True)['matched'])
        self.assertEqual(2,self.search()['total'])
        self.assertEqual(full,self.client.post('/api/connections/text',data={'url':LINK}).json()['text'])

    def test_checklist_reuses_public_text_and_includes_every_page(self):
        contacts='Name,URL,Connected On\n'+''.join(
            f'Example {i},https://linkedin.com/in/test-{i},2026\n' for i in range(55))
        self.upload(contacts)
        jid=store.save_job(dict(provider='chatgpt'))
        cid=store.save_candidate(jid,'match',dict(candidate=dict(name='Example 1',
            profile_url='https://jp.linkedin.com/in/Test-1/?trk=link')))['id']
        store.queue_page(jid,cid,'Example 1\nExperience\nAnalyst')
        self.assertEqual(54,self.search(needs_pdf=True)['matched'])
        result=self.client.post('/api/connections/needs-pdf.csv',json={}).content.decode('utf-8-sig')
        self.assertEqual(55,len(result.splitlines()))
        self.assertNotIn('/in/test-1/',result)
