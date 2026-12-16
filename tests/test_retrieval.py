"""Fictional profile retrieval. No live account or remote requests."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from recruiting import app as api, embeddings, retrieval, store
from recruiting.schemas import ProfileAnalysis

URL = 'https://www.linkedin.com/in/fictitious-one/'
OTHER = URL.replace('one','two')
JP = '銀行の決済基盤を刷新し、移行計画の策定と複数チームの進捗管理を担当しました。'
EN = 'Designed seasonal floral arrangements for weddings and garden parties.'
HEADER = 'First Name,Last Name,URL,Connected On\n'
ROLE = dict(title='Project Manager',role_summary='Payments', related_keywords=['payments'],
            search_terms=['project manager','bank','payments'],
            criteria=[dict(id='r1',requirement='Managed payment system modernization at a bank',
                           importance='required',jd_evidence='Managed payment system modernization at a bank')])


class RetrievalTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, RECRUITING_DB=str(Path(tmp)/'saved.db')))
        self.client = stack.enter_context(TestClient(api.app))
        self.job = self.create()
        self.path = '/api/jobs/'+self.job+'/saved/'
        self.requests = []
        self.version = 'version1'
        self.generate = stack.enter_context(patch.object(api.Provider, 'generate'))
        self.local = stack.enter_context(patch.object(embeddings,'local_client',side_effect=lambda:
            httpx.Client(base_url='http://127.0.0.1:11434',transport=httpx.MockTransport(self.handle))))
        data = HEADER + f'Example,One,{URL},1 Mar 2024\nExample,Two,{OTHER},2 Mar 2024\n'
        self.client.post('/api/connections/import',data={'owner':'Test'},files={'file':('Connections.csv',data)})

    def create(self, title='Project Manager'):
        return store.save_job(dict(provider='chatgpt',model='test',approved=True,jd=title,
                                   settings={'languages':[]},role={**ROLE,'title':title}))

    def handle(self, request):
        self.assertEqual('127.0.0.1',request.url.host)
        if request.url.path=='/api/tags':
            return httpx.Response(200,json={'models':[{'name':embeddings.MODEL,'digest':self.version}]})
        self.assertEqual('/api/embed', request.url.path)
        data = json.loads(request.content)
        self.assertFalse(data['truncate'])
        self.requests.extend(data['input'])
        return httpx.Response(200,json={'embeddings':[
            [3,0] if '決済' in x or x.startswith('Instruct:') else
            [int(x[-1]),4] if x.startswith('Distinct role ') else [0,4] for x in data['input']]})

    def attach(self, url, text, **kwargs):
        return self.client.post('/api/connections/attach',json=dict(url=url,text=text,confirmed=True,**kwargs))

    def search(self, **kwargs):
        r = self.client.post(self.path+'search',json=kwargs)
        self.assertEqual(r.status_code,200,r.text[:200])
        return r.json()

    def select(self, hit, consent=True):
        return self.client.post(self.path+'analyze', json=dict(key=hit['key'],token=hit['token'],authorized=consent))

    def test_equal_ordered_embeddings_share_storage_and_keep_distinct_source_links(self):
        alias = URL.rstrip('/')+'-123/'
        data = HEADER+f'Example,Alias,{alias},1 Mar 2024\n'
        self.client.post('/api/connections/import',data={'owner':'Second'},files={'file':('Connections.csv',data)})
        for link,name in [(URL,'Example One'),(alias,'Example Alias')]:
            self.attach(link, 'Contact\n'+link+' (LinkedIn)\n'+name+'\nAnalyst\nAbout\n'+JP+'\nExperience\nDistinct role 1')
        endpoint = '/api/connections/index'
        result = self.client.post(endpoint).json()
        self.assertEqual((result['indexed'], result['duplicates']), (1,1))
        self.assertGreater(len(self.requests),2)
        half = len(self.requests)//2
        self.assertEqual(self.requests[:half],self.requests[half:])
        for key in ('linkedin.com','fictitious-one','Example One','Example Alias'):
            self.assertNotIn(key,' '.join(self.requests))
        with store.connect() as db:
            self.assertEqual(1,db.execute('SELECT count(*) FROM profile_vectors').fetchone()[0])
            self.assertEqual(2,db.execute('SELECT count(*) FROM profile_vector_sources').fetchone()[0])
        self.assertEqual(1,len(self.search()['items']))
        self.client.post('/api/connections/remove',data={'owner':'Second'}).raise_for_status()
        self.requests.clear()
        self.assertEqual(URL,self.search()['items'][0]['url'])
        self.assertFalse(self.requests)
        self.client.post('/api/connections/remove',data={'owner':'Test'}).raise_for_status()
        with store.connect() as db:
            self.assertEqual(0,db.execute('SELECT count(*) FROM profile_vectors').fetchone()[0])

    def test_different_experience_vector_or_order_keeps_both_profiles(self):
        self.attach(URL, 'About\n'+JP+'\nDistinct role 1\nExperience\n'+EN)
        self.attach(OTHER, 'About\n'+JP+'\nExperience\n'+JP)
        self.assertEqual(2,len(self.search()['items']))
        self.attach(OTHER, 'About\n'+EN+'\nExperience\n'+JP,replace=True)
        self.assertEqual(2,len(self.search()['items']))

    def test_exact_public_and_connection_vectors_remain_searchable_by_either_source(self):
        self.attach(URL,JP)
        outside = URL.rstrip('/')+'-123/'
        old = self.create()
        cid = store.save_candidate(old,'outside',dict(source_kind='cached_search_summary',
            candidate=dict(name='Example',profile_url=outside)))['id']
        store.queue_page(old,cid,JP)
        both, = self.search(limits=dict(connections=2,public=2))['items']
        self.assertEqual((URL,'connection'), (both['url'],both['source']))
        public, = self.search(limits=dict(connections=0,public=2))['items']
        self.assertEqual((outside,'public'), (public['url'],public['source']))
        self.attach(URL,EN,replace=True)
        self.assertEqual(2,len(self.search()['items']))
        with store.connect() as db:
            self.assertEqual(2,db.execute('SELECT count(*) FROM profile_vectors').fetchone()[0])

    def test_legacy_vectors_migrate_without_embedding_again(self):
        self.attach(URL, JP)
        self.search()
        with store.connect() as db:
            blob = db.execute('SELECT vectors FROM profile_vectors').fetchone()[0]
            db.execute('DELETE FROM profile_vector_sources')
            db.execute('UPDATE retrieval_vectors SET vectors=? WHERE job_id IS NULL', (blob,))
        self.requests.clear()
        self.assertEqual(URL,self.search()['items'][0]['url'])
        self.assertFalse(self.requests)

    def test_index_all_connections_before_job_search_and_resume(self):
        endpoint = '/api/connections/index'
        self.assertEqual(self.client.post(endpoint).json(), dict(complete=True, indexed=0, total=0, missing=2))
        self.local.assert_not_called()
        self.attach(URL, JP)
        self.attach(OTHER, EN)
        self.local.assert_not_called()
        with patch.object(retrieval, 'GROUP', 1):
            self.assertEqual(self.client.post(endpoint).json(), dict(complete=False, indexed=1, total=2, missing=0))
            self.assertEqual(self.client.post(endpoint).json(), dict(complete=True, indexed=2, total=2, missing=0))
        self.assertCountEqual(self.requests, [JP, EN])
        self.requests.clear()
        self.assertEqual(self.client.post(endpoint).json()['indexed'], 2)
        self.assertFalse(self.requests)
        self.assertEqual(len(self.search(limit=1)['items']), 1)
        self.assertEqual(self.requests, retrieval.queries(ROLE))
        self.version = 'changed'
        self.requests.clear()
        self.assertEqual(self.client.post(endpoint).json()['indexed'], 2)
        self.assertCountEqual(self.requests, [JP, EN])
        self.generate.assert_not_called()

    def test_team_index_only_reads_pdfs_matched_by_url(self):
        for i, url in enumerate([URL, URL.replace('one', 'third')]):
            cid = store.save_candidate(self.job,str(i),dict(source_kind='cached_search_summary',
                candidate=dict(name='Example',profile_url=url)))['id']
            store.queue_downloaded_pdf(self.job, cid, '2026-10-01-test.pdf', b'%PDF-' + bytes([i]))
        with patch.object(api,'browser_pdf_evidence',return_value=(JP,True)) as verify:
            self.assertEqual(self.client.post('/api/connections/index').json(),
                             dict(complete=True, indexed=1, total=1, missing=1))
            verify.assert_called_once()
        self.assertEqual(self.requests, [JP])
        self.generate.assert_not_called()

    def test_cross_language_no_keywords_cache_and_changed_source(self):
        self.assertEqual(2,self.search()['missing'])
        self.local.assert_not_called()
        self.attach(OTHER,EN)
        self.attach(URL,'Example One\nprivate@example.org\n'+'Work history. '*100 + JP)
        result = self.search(limit=1)
        self.assertEqual(2,result['total'])
        first, = result['items']
        self.assertEqual(URL,first['url'])
        self.assertIn(JP, first['evidence'][0]['passage'])
        self.assertNotIn('Example One',' '.join(self.requests))
        self.assertNotIn('private@example.org',' '.join(self.requests))
        self.requests.clear()
        self.assertEqual(2,len(self.search()['items']))
        self.assertEqual([], self.requests)
        new = self.create('Programme Lead')
        self.client.post('/api/jobs/'+new+'/saved/search',json={}).raise_for_status()
        self.assertEqual(1,len(self.requests))
        self.assertTrue(self.requests[0].startswith('Instruct:'))
        self.assertEqual(409,self.attach(URL, JP).status_code)
        self.attach(URL,JP, replace=True)
        self.assertEqual(409,self.select(first).status_code)
        self.requests.clear()
        self.search()
        self.assertEqual([JP],self.requests)
        self.version='version2'
        self.requests.clear()
        self.search()
        self.assertEqual(3,len(self.requests))
        self.generate.assert_not_called()

    def test_selection_is_grounded_and_reported_once(self):
        self.attach(URL, JP)
        self.attach(OTHER, EN)
        first = self.search()['items'][0]
        self.assertEqual(400,self.select(first,False).status_code)
        self.generate.assert_not_called()
        pos = dict(title='',company='',dates='',quote='')
        self.generate.return_value = ProfileAnalysis(
            current=pos,previous=pos,location='',location_status='unconfirmed',location_quote='',
            languages=[],summary='Delivery',evidence=[dict(criterion_id='r1',status='strong',quote=JP,explanation='Evidence')])
        job = store.get_job(self.job)
        job['efforts'] = {'jd':'high','search':'medium','profile':'low'}
        store.update_job(self.job,job)
        with patch.object(api,'search_provider', wraps=api.search_provider) as provider:
            result = self.select(first)
            provider.assert_called_once_with('chatgpt','test','low')
        self.assertEqual(200,result.status_code,result.text)
        self.assertEqual(100,result.json()['score'])
        req = self.generate.call_args.args[1]
        self.assertEqual(JP,req['profile_evidence'])
        self.assertEqual([{'criteria':['r1'],'section':'Profile','passage':JP}],req['retrieved_passages'])
        self.assertNotIn(EN,str(req))
        self.assertEqual('already_saved', self.select(first).json()['status'])
        self.generate.assert_called_once()
        self.assertEqual(1,self.search()['total'])
        self.assertEqual('analyzed',store.downloaded_pdfs(self.job)[0]['status'])
        self.assertEqual(200,self.client.get('/api/jobs/'+self.job+'/report.zip').status_code)
        self.client.post('/api/connections/remove',data={'owner':'Test'})
        self.assertEqual(0,self.search()['total'])
        with store.connect() as db:
            self.assertEqual(0,db.execute('SELECT count(*) FROM retrieval_vectors WHERE profile_url IS NOT NULL').fetchone()[0])
        self.assertEqual(1,len(store.candidates(self.job)))

    def test_repeated_pending_pdf_urls_checked_once_before_processing(self):
        for i, link in enumerate([URL, URL.upper().replace('/IN/','/in/').replace('WWW.', 'JP.')+'?trk=abc']):
            old = self.create()
            cid = store.save_candidate(old, str(i), dict(candidate=dict(name='Example',profile_url=link),
                source_kind='cached_search_summary'))['id']
            store.queue_downloaded_pdf(old,cid,'2026-10-01-test.pdf', b'%PDF-'+bytes([i]))
        with patch.object(api,'browser_pdf_evidence',return_value=(JP,True)) as verify:
            self.assertEqual(self.search()['total'],1)
            self.assertEqual(self.search()['total'],1)
            verify.assert_called_once()
            self.assertEqual(verify.call_args.args[0], b'%PDF-\x01')

    def test_previous_pages_pdfs_and_identity_review(self):
        old = self.create()
        def add(url,pdf=None):
            return store.save_candidate(old,url,dict(candidate=dict(name='Test Person',profile_url=url,profile_text=EN),
                source_kind='recruiter_pdf' if pdf else 'cached_search_summary'),pdf_bytes=pdf)['id']
        cid = add(URL)
        store.queue_page(old,cid,JP)
        other = add(OTHER,b'%PDF-previous')
        add(OTHER+'xx')
        self.assertEqual(2,self.search()['total'])
        store.queue_downloaded_pdf(old, other, '2026-10-01-test.pdf',b'%PDF-pending')
        with patch.object(api,'browser_pdf_evidence',return_value=(EN,False)) as verify:
            result = self.search()
            self.assertEqual(1,result['total'])
            self.assertEqual(1,result['unverified'])
            self.search()
            verify.assert_called_once()
        store.queue_downloaded_pdf(old,other,'2026-10-01-test.pdf',b'%PDF-replacement')
        with patch.object(api,'browser_pdf_evidence',return_value=(EN,True)):
            self.assertEqual(2,self.search()['total'])
        self.assertEqual('pending', store.get_downloaded_pdf(old,other)['status'])
        self.attach(URL,JP)
        self.assertEqual(2,self.search()['total'])
        store.delete_job(old)
        self.assertEqual(1,self.search()['total'])
        self.generate.assert_not_called()

    def test_no_external_fallback_or_stale_results(self):
        self.attach(URL,JP)
        with patch.object(embeddings,'model_id',side_effect=embeddings.EmbeddingError('Offline')):
            self.assertEqual(503,self.client.post(self.path+'search',json={}).status_code)
        with patch.object(embeddings,'embed',side_effect=embeddings.EmbeddingError('Stopped')):
            self.assertEqual(503,self.client.post(self.path+'search',json={}).status_code)
        first = self.search()['items'][0]
        self.generate.side_effect = api.ModelError('Failure')
        self.assertEqual(502,self.select(first).status_code)
        self.assertEqual([],store.candidates(self.job))
        self.assertEqual(1,self.search()['total'])

    def test_batch_progress_and_teams(self):
        self.attach(URL,JP)
        old = self.create()
        cid = store.save_candidate(old,'key',dict(candidate=dict(name='Fictional',profile_url=OTHER.replace('two','outside'))))['id']
        store.queue_page(old,cid,EN)
        with patch.object(retrieval,'GROUP',1):
            self.assertFalse(self.search()['complete'])
            self.assertTrue(self.search()['complete'])
        self.assertEqual(1,self.search(connections_only=True)['total'])
        self.assertEqual(2,self.search()['total'])
        self.generate.assert_not_called()


    def test_stage_saved_then_dedup_public_and_reuse_next_job(self):
        self.attach(URL,'Headline: Project Manager\nAbout\n'+JP+'\nExperience\nDelivery')
        self.attach(OTHER,EN)
        hit,=self.search(limit=1,combined=True)['items']
        self.assertEqual('connection',hit['source'])
        restored=self.client.get('/api/jobs/'+self.job).json()
        self.assertEqual(hit['token'],restored['saved_matches'][0]['token'])
        self.generate.assert_not_called()
        def lead(name,url):
            return dict(name=name,url=url,evidence='Project Manager',role_evidence='Project Manager')
        new='https://www.linkedin.com/in/new-example/'
        found=[lead('Overlap',URL.replace('www','jp').upper().replace('/IN/', '/in/')+'?trk=example'),
               lead('More',OTHER),lead('New',new),lead('Same',new+'ja/')]
        with patch.object(api.Provider,'discover',return_value=found) as public:
            response=self.client.post('/api/jobs/'+self.job+'/discover',json={}).json()
            self.assertEqual([],public.call_args.kwargs['exclude_urls'])
        self.assertEqual(1,response['candidate_count'])
        self.assertEqual(3,response['saved_overlaps'])
        self.assertEqual([new],[r['url'] for r in response['links']])
        first, = store.candidates(self.job)
        self.assertEqual(new, first['candidate']['profile_url'])
        self.assertNotIn('score', first)
        store.queue_page(self.job,first['id'],'Headline: Banking lead\nAbout\n'+JP)
        second=self.create('Delivery Manager')
        self.path='/api/jobs/'+second+'/saved/'
        matches=self.search()['items']
        self.assertEqual(3,len(matches))
        self.assertEqual('public',next(r for r in matches if r['url']==new)['source'])
        self.assertEqual(2,self.search(connections_only=True)['total'])
        self.generate.assert_not_called()
        self.client.post('/api/connections/remove',data={'owner':'Test'})
        self.assertEqual([],self.client.get('/api/jobs/'+self.job).json()['saved_matches'])

    def test_processed_public_page_indexes_after_review_and_reuses_vectors(self):
        old = self.create()
        endpoint = '/api/jobs/'+old+'/saved/index'
        outside = URL.replace('one','outside')
        cid = store.save_candidate(old,'outside',dict(source_kind='cached_search_summary',
            candidate=dict(name='Public Example',profile_url=outside)))['id']
        store.queue_page(old,cid,JP)
        self.assertEqual(self.client.post(endpoint).json()['indexed'], 0)
        self.local.assert_not_called()
        p = store.reviewed_page(old,cid)
        payload = json.loads(p['payload'])
        payload.update(initial_source='cached_search_summary', source_kind='reviewed_page')
        store.save_page_result(old,cid,p['sha256'],payload)
        with patch.object(embeddings,'model_id',side_effect=embeddings.EmbeddingError('Offline')):
            self.assertEqual(self.client.post(endpoint).status_code,503)
        self.assertTrue(store.reviewed_page(old,cid)['analyzed_at'])
        self.assertEqual(self.client.post(endpoint).json()['indexed'], 1)
        self.assertEqual(self.requests,[JP])
        self.requests.clear()
        hit, = self.search(limits=dict(connections=0,public=1))['items']
        self.assertEqual((hit['url'],hit['source'],hit['direct']),(outside,'public',False))
        self.assertEqual(self.requests,retrieval.queries(ROLE))
        self.generate.assert_not_called()

    def test_saved_legacy_source_is_available_only_in_combined_search(self):
        old = self.create()
        outside = URL.replace('one','outside')
        cid = store.save_candidate(old,'outside',dict(candidate=dict(name='Example', profile_url=outside)))['id']
        store.queue_page(old,cid,JP)
        for a,b in ((0,1),(1,0)):
            self.assertFalse(self.search(limits=dict(connections=a,public=b))['items'])
        item, = self.search(limits=dict(connections=1,public=1),combined=True)['items']
        self.assertEqual(item['source'], 'saved')

    def test_empty_headings_do_not_break_other_profiles(self):
        self.attach(URL,'Example One\nAbout\nExperience')
        self.attach(OTHER,JP)
        self.assertEqual([OTHER],[h['url'] for h in self.search()['items']])
        self.assertEqual(1,self.search()['total'])

    def test_independent_counts_and_connection_precedence(self):
        self.attach(URL,JP)
        old = self.create()
        for i,url in enumerate([URL, OTHER, 'https://www.linkedin.com/in/third/',
                                'https://www.linkedin.com/in/fourth/']):
            cid = store.save_candidate(old,str(i),dict(source_kind='cached_search_summary',
                candidate=dict(name='Test',profile_url=url)))['id']
            store.queue_page(old,cid,EN if i == 1 else 'Distinct role '+str(i+1))
        pools = {r['candidate']['profile_url']: (r['candidate_pool'], r['direct_connection']) for r in
                 self.client.get('/api/jobs/'+old+'/candidates').json()}
        self.assertEqual([pools[URL], pools[OTHER], pools['https://www.linkedin.com/in/third/']],
                         [('public', True), ('public', True), ('public', False)])
        self.assertEqual(self.client.post('/api/connections/index').json()['indexed'], 2)
        self.assertCountEqual(self.requests, [JP, EN])
        limits = dict(connections=1,public=2)
        result = self.search(limits=limits,combined=True)
        self.assertEqual(result['total'],4)
        self.assertEqual([x['source'] for x in result['items']],['connection','public','public'])
        self.assertEqual(self.client.get('/api/jobs/'+self.job).json()['saved_limits'],limits)
        hits = self.search(limits=dict(connections=3,public=0))['items']
        self.assertEqual({x['url'] for x in hits},{URL,OTHER})
        self.assertTrue(all(x['source']=='connection' for x in hits))
        self.assertEqual('public', next(h['acquired'] for h in hits if h['url']==OTHER))
        public = self.search(limits=dict(connections=0,public=10))['items']
        self.assertEqual(4,len(public))
        self.assertTrue(all(h['source']=='public' and h['key'].startswith('candidate:') for h in public))
        self.assertEqual({URL, OTHER}, {h['url'] for h in public if h['direct']})
        both = self.search(limits=dict(connections=10,public=10))['items']
        self.assertEqual(4,len({h['url'] for h in both}))
        self.assertEqual(4,len(both))
        self.local.reset_mock()
        self.assertFalse(self.search(limits=dict(connections=0,public=0),combined=True)['items'])
        self.local.assert_not_called()
        self.generate.assert_not_called()

    def test_saved_result_preserves_headline_summary_and_latest_role(self):
        text = ("Skills\nDatabases\nAccess\nFollowing\nCompanies\nExample Games\n"
                "Example One\nHe/Him\nScience Specialist\nOntario\nSummary\nGIS and policy\n"
                "Experience\nProgram Coordinator\nExample Agency\nAug 2022 - Dec 2024\n"
                "Specialist\nExample Office\nMay 2017 - Aug 2022\nEducation\nExample University")
        self.attach(URL, text)
        with store.connect() as db:
            doc, = retrieval.sources(db, '')
        self.assertEqual(doc.text, text)
        parts = {p.section:p.text for p in doc.passages()}
        self.assertEqual(parts['Skills'], 'Skills\nDatabases\nAccess')
        self.assertEqual(parts['Headline'], 'Science Specialist')
        self.assertEqual(parts['About'], 'Summary\nGIS and policy')
        self.assertIn('Program Coordinator\nExample Agency\nAug 2022 - Dec 2024', parts['Experience'])

    def test_multiple_sections_are_separate_model_inputs(self):
        self.attach(URL,'Example One\nProject Manager\nAbout\n'+JP+'\nExperience\n'+EN)
        hit,=self.search()['items']
        self.assertEqual(['Project Manager','About\n'+JP,'Experience\n'+EN],self.requests[1:])
        self.assertEqual('About',hit['evidence'][0]['section'])
        self.assertEqual(['Headline'],[x['section'] for x in hit['mentions']])
        self.requests.clear()
        self.search()
        self.assertEqual([],self.requests)


class ProfileSectionTests(TestCase):
    def test_japanese_and_wrapped_sections(self):
        from recruiting.profile_sections import sections, profile_passages, role_mentions
        raw = 'テスト 太郎\nプロジェクトマネージャー\n東京都\n自己紹介\n' + JP*70 + '\n職歴\nTitle: Project Manager\n学歴\nUniversity'
        self.assertEqual(raw,'\n'.join(x.text for x in sections(raw,'テスト 太郎')))
        parts=list(profile_passages(raw,'テスト 太郎'))
        self.assertEqual(['プロジェクトマネージャー'],[p.text for p in parts if p.section=='Headline'])
        self.assertGreater(len([p for p in parts if p.section=='About']),1)
        self.assertTrue(all(len(p.text)<=950 for p in parts))
        self.assertFalse(any('職歴' in p.text or '東京都' in p.text for p in parts if p.section=='About'))
        self.assertEqual(['Experience'],[x['section'] for x in role_mentions(parts, ROLE)])
        self.assertEqual(['Headline','Experience'],[x['section'] for x in role_mentions(parts,
            {**ROLE,'search_terms':['Project Manager OR プロジェクトマネージャー']})])

    def test_english_sections_missing_title_and_alias_boundaries(self):
        from recruiting.profile_sections import profile_passages, role_mentions
        parts=list(profile_passages('Headline: PMO lead\nSummary: Delivery\nExperience\nPM at Example\nSkills\nSQL','Test'))
        self.assertEqual(['Headline','About','Experience','Skills'],[p.section for p in parts])
        self.assertEqual(['Experience'],[x['section'] for x in role_mentions(parts,{**ROLE,'search_terms':['PM']})])
        self.assertEqual(['About','Experience'],[p.section for p in profile_passages('About\nDelivery\nExperience\nPM','Test')])


@skipUnless(os.environ.get('RECRUITING_TEST_OLLAMA')=='1', 'Opt-in local Qwen check')
class RealEmbeddingTests(TestCase):
    def test_english_to_japanese(self):
        with embeddings.local_client() as client:
            self.assertIn(embeddings.MODEL,embeddings.model_id(client))
            matrix = embeddings.embed(client, retrieval.queries(ROLE)+[JP,EN,'毎朝、パンとケーキを焼いています。'])
        sims = matrix[1:] @ matrix[0]
        print('English JD vs Japanese banking, English florist, Japanese bakery', sims)
        self.assertEqual(0,int(sims.argmax()))
