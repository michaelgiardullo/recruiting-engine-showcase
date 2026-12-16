"""Exercise the real request encoders without sign-in or inference."""
import json
import os
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx
from pydantic import BaseModel
from recruiting import app, chatgpt_auth
from recruiting.provider import Provider
from recruiting.thinking import supported_efforts


class Output(BaseModel):
    value: int


class ThinkingTests(TestCase):
    def test_model_catalog(self):
        catalog = {'models':[
            {'slug':'gpt-6.2-sol','visibility':'list'},
            {'slug':'other','visibility':'list','supported_reasoning_levels':[
                {'effort':'medium'}, {'effort':'none'}, {'effort':'unknown'},'low']},
            {'slug':'plain','visibility':'list'},
            {'slug':'hidden','visibility':'hide'}]}
        with patch.object(chatgpt_auth,'access_token',return_value='test'), \
             patch.object(chatgpt_auth.httpx,'get',return_value=httpx.Response(200,json=catalog)):
            models=chatgpt_auth.models()
        self.assertEqual(len(models),3)
        self.assertEqual(models[0]['reasoning_efforts'],['low','medium','high','xhigh','max'])
        self.assertEqual(models[1]['reasoning_efforts'],['none','low','medium'])
        self.assertNotIn('reasoning_efforts',models[2])
        self.assertEqual(supported_efforts({'slug':'gpt-6.3-astra','supported_reasoning_levels':['low','high']}),['low','high'])
        self.assertNotIn('minimal',supported_efforts({'slug':'gpt-5'}))
        self.assertIn('none',supported_efforts({'slug':'gpt-6-luna'}))

    def test_explicit_and_legacy_requests(self):
        sent=[]
        def reply(request):
            sent.append(json.loads(request.content))
            delta={'type':'response.output_text.delta','delta':'{"value":1}'}
            done={'type':'response.completed','response':{'output':[]}}
            return httpx.Response(200,text=''.join('data: '+json.dumps(event)+'\n\n' for event in [delta,done]))
        with patch.object(chatgpt_auth,'access_token',return_value='test'), \
             httpx.Client(transport=httpx.MockTransport(reply)) as client:
            for effort in [None,'none','minimal','low','medium','high','xhigh','max']:
                provider=Provider('chatgpt',client=client,model='test',reasoning_effort=effort)
                self.assertEqual(provider.generate('instructions',{},Output).value,1)
                provider.discover('PM','Japan','Tokyo','English')
                for body in sent[-2:]:
                    if effort:
                        self.assertEqual(body['reasoning'],{'effort':effort})
                    else:
                        self.assertNotIn('reasoning',body)
        self.assertEqual(len(sent),16)

    def test_old_provider_contract(self):
        with patch.object(app,'Provider') as provider:
            app.job_provider({'provider':'chatgpt','model':'legacy'})
            provider.assert_called_once_with('chatgpt',model='legacy')

    def test_saved_configuration(self):
        job={'provider':'chatgpt','model':'fixture','settings':{},'jd':'Edited Banking JD',
             'jd_filename':'job.txt','uploaded_jd':'Original Banking JD','reasoning_effort':'low'}
        role=app.RoleAnalysis(title='Project Manager',role_summary='PM',search_terms=['PM','IT','Banking'],
            related_keywords=[],criteria=[dict(id='a',requirement='Banking',importance='required',jd_evidence='Banking')])
        with TemporaryDirectory() as tmp, patch.dict(os.environ,RECRUITING_DB=tmp+'/jobs.db'), \
             patch.object(chatgpt_auth,'models',return_value=[{'id':'fixture','reasoning_efforts':['low']}]), \
             patch.object(app,'analyze_role',return_value=role) as analyze, TestClient(app.app) as client:
            for value,status in [('none',400),('high',400),('instant',422)]:
                self.assertEqual(client.post('/api/jobs',json=dict(job,reasoning_effort=value)).status_code,status)
            analyze.assert_not_called()
            response=client.post('/api/jobs',json=job)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(analyze.call_args.args[2].reasoning_effort,'low')
            saved=client.get('/api/jobs/'+response.json()['id']).json()
            for field in ('jd','uploaded_jd','jd_filename','reasoning_effort','model'):
                self.assertEqual(saved[field],job[field])
            self.assertEqual(app.job_provider(saved).reasoning_effort,'low')
            saved.pop('reasoning_effort')
            self.assertIsNone(app.job_provider(saved).reasoning_effort)

    def test_separate_efforts_and_jd_source_verification(self):
        from recruiting.schemas import RoleDraft
        efforts = dict(jd='xhigh',search='medium',profile='low')
        job = dict(jd='Project Manager\nManage payments.',provider='chatgpt',model='fixture',
                   efforts=efforts,settings={})
        catalog = [dict(id='fixture', reasoning_efforts=['low','medium','xhigh'])]
        draft = RoleDraft(title='Project Manager',role_summary='PM',search_terms=['PM','IT','Banking'],
            related_keywords=['payments'], criteria=[
                dict(id='a',requirement='Manage payments',importance='required',jd_evidence='L2'),
                dict(id='b',requirement='Unsupported',importance='preferred',jd_evidence='L999')])
        with TemporaryDirectory() as tmp, patch.dict(os.environ, RECRUITING_DB=tmp+'/effort.db'), \
             patch.object(chatgpt_auth,'models',return_value=catalog), \
             patch.object(Provider,'generate',autospec=True,return_value=draft) as generate, \
             patch.object(Provider,'discover',autospec=True,return_value=[]) as discover, \
             TestClient(app.app) as client:
            for stage in efforts:
                bad = dict(job, efforts={**efforts, stage:'max'})
                self.assertEqual(client.post('/api/jobs',json=bad).status_code,400)
            generate.assert_not_called()
            response = client.post('/api/jobs',json=job)
            self.assertEqual(response.status_code,200,response.text)
            generate.assert_called_once()
            self.assertEqual(generate.call_args.args[0].reasoning_effort,'xhigh')
            saved = response.json()
            self.assertEqual(saved['excluded_requirements'],['Unsupported'])
            self.assertEqual(saved['role']['criteria'][0]['jd_evidence'],'Manage payments.')
            path = '/api/jobs/'+saved['id']
            client.post(path+'/approve',json={'terms':{'terms':draft.search_terms}}).raise_for_status()
            client.post(path+'/discover').raise_for_status()
            self.assertEqual(discover.call_args.args[0].reasoning_effort,'medium')
            restored = client.get(path).json()
            self.assertEqual(restored['efforts'],efforts)
            self.assertEqual(app.job_provider(restored).reasoning_effort,'low')
            restored['efforts']['profile']=None
            self.assertIsNone(app.job_provider(restored).reasoning_effort)
            self.assertEqual(generate.call_count,1)
