"""End-to-end source quota and PDF upgrade regression tests (fictional data only)."""
import importlib
from io import BytesIO

from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from recruiting import store
from recruiting.engine import analyze_role, demo_profile
from recruiting.provider import Provider
from recruiting.sample import DEMO_JD, DEMO_CANDIDATES
from recruiting.schemas import CandidateInput, RoleSettings
from recruiting.sourcing import source_state, counts, add_source


def profile_url(slug):
    return f'https://www.linkedin.com/in/{slug}/'


def make_pdf(lines):
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({
        NameObject('/Type'): NameObject('/Font'),
        NameObject('/Subtype'): NameObject('/Type1'),
        NameObject('/BaseFont'): NameObject('/Helvetica'),
    })
    page[NameObject('/Resources')] = DictionaryObject({
        NameObject('/Font'): DictionaryObject({NameObject('/F1'): writer._add_object(font)})
    })
    escaped = [line.replace('\\','\\\\').replace('(','\\(').replace(')','\\)') for line in lines]
    commands = 'BT /F1 11 Tf 14 TL 40 740 Td ' + ' T* '.join(f'({line}) Tj' for line in escaped) + ' ET'
    stream = DecodedStreamObject()
    stream.set_data(commands.encode('ascii'))
    page[NameObject('/Contents')] = writer._add_object(stream)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_source_registry_counts_unique_urls_and_restores_legacy():
    state = source_state({})
    assert counts(state) == {'limits': {'public':50,'internal':50},
                             'public_count':0,'internal_count':0,'unique_count':0,'both_count':0}
    state['limits'] = {'public':1,'internal':1}
    assert add_source(state, profile_url('one'), 'public') == 'new'
    assert add_source(state, 'https://jp.linkedin.com/in/one?trk=fixture', 'internal') == 'duplicate'
    assert add_source(state, profile_url('two'), 'internal') == 'new'
    assert add_source(state, profile_url('three'), 'internal') == 'limit'
    assert add_source(state, profile_url('two'), 'public') == 'duplicate'
    assert counts(state) == {'limits':{'public':1,'internal':1},
                             'public_count':1,'internal_count':1,'unique_count':2,'both_count':2}
    restored = source_state({'sourcing':state})
    assert restored == state
    legacy = [{'url':profile_url(str(i)),'name':'Fixture','evidence':'FinTech Project Manager',
               'role_evidence':'Project Manager','domain_evidence':'FinTech'} for i in range(60)]
    old = source_state({'discovery':legacy})
    assert counts(old)['public_count'] == 60 and old['limits']['public'] == 60


def test_combined_sources_and_pdf_upgrade(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path/'source.sqlite3'))
    settings = RoleSettings()
    role = analyze_role(DEMO_JD, settings, Provider('demo'))
    jid = store.save_job({'jd':DEMO_JD,'settings':settings.model_dump(),'role':role.model_dump(),
                         'provider':'chatgpt','model':'fixture','approved':True})
    calls = []
    a, b, c, d = (profile_url(x) for x in ('fixture-a','fixture-b','fixture-c','fixture-d'))

    def lead(url):
        return {'url':url,'name':'Fixture '+url.split('/')[-2],
                'headline':'FinTech Project Manager','evidence':'FinTech Project Manager',
                'role_evidence':'Project Manager','domain_evidence':'FinTech'}

    class FakeProvider:
        mode = 'chatgpt'
        model = 'fixture'

        def discover(self, query, country, city, language, exclude_urls=None, batch_size=20):
            calls.append(('discover',batch_size))
            assert country == 'Japan' and city == 'Tokyo'
            return [lead(a),lead('https://jp.linkedin.com/in/fixture-a?trk=example'),lead(b),lead(c)]

        def generate(self, system, payload, schema):
            kind = payload['source_kind']
            calls.append(('generate',kind))
            source = payload['profile_evidence']
            fixture = CandidateInput(name='Fictional',profile_text=source)
            data = demo_profile(fixture,role,settings,source).model_dump()
            if kind == 'internal_search':
                data['role_evidence'] = 'Project Manager' if 'Project Manager' in source else ''
                data['domain_evidence'] = 'FinTech' if 'FinTech' in source else ''
            return schema.model_validate(data)

    monkeypatch.setattr(app_module,'Provider',lambda mode,model=None:FakeProvider())
    path = f'/api/jobs/{jid}'
    def internal(client,url,text='FinTech Project Manager\nManaged project schedules and dependencies.'):
        return client.post(path+'/internal/analyze',json={
            'candidate':{'name':'Fixture candidate','profile_url':url,'profile_text':text},
            'authorized':True,
        })

    with TestClient(app_module.app) as client:
        assert client.post(path+'/source-limits',json={'public':-1,'internal':1}).status_code==422
        limits = client.post(path+'/source-limits',json={'public':2,'internal':1})
        assert limits.status_code==200,limits.text
        res = client.post(path+'/discover',json={'query':'fintech PM','batch_size':20})
        assert res.status_code==200,res.text
        assert res.json()['candidate_count']==2
        assert calls==[('discover',2)]
        assert {x['url'] for x in res.json()['links']} == {a,b}
        first, second = client.get(path+'/candidates').json()
        cid = first['id']
        assert first['candidate']['profile_url']==a and second['candidate']['profile_url']==b
        assert 'score' not in first and 'score' not in second
        assert first['source_memberships']==['public']
        duplicate = internal(client,'https://jp.linkedin.com/in/fixture-a?trk=example')
        assert duplicate.status_code==200,duplicate.text
        result = duplicate.json()
        assert result['status']=='duplicate'
        assert result['record']['id']==cid
        assert result['record']['source_memberships']==['public','internal']
        assert result['record']['initial_score']==result['record']['score']
        assert result['source_stats']['internal_count']==0
        assert result['source_stats']['both_count']==1

        missing = internal(client,c,'Graphic designer')
        assert missing.status_code==200,missing.text
        assert missing.json()['status']=='unconfirmed'
        added = internal(client,c)
        assert added.status_code==200,added.text
        assert added.json()['status']=='new'
        assert added.json()['source_stats']['unique_count']==3
        assert added.json()['source_stats']['internal_count']==1
        before = list(calls)
        capped = internal(client,d)
        assert capped.status_code==200 and capped.json()['status']=='limit'
        assert calls == before
        assert client.post(path+'/source-limits',json={'public':1,'internal':1}).status_code==409
        # Search refinement must not reset the quotas.
        again = client.post(path+'/discover',json={'query':'banking PM','batch_size':20})
        assert again.json()['candidate_count']==2 and calls==before

        pdf = make_pdf(['Fixture candidate',a,'FinTech Project Manager',
                        *DEMO_CANDIDATES[0]['profile_text'].splitlines()])
        bad = client.post(path+'/pdf/analyze-file',data={'name':'Fixture candidate','profile_url':b},
                          files={'file':('profile.pdf',pdf,'application/pdf')})
        assert bad.status_code==400,bad.text
        preview = client.post(path+'/pdf/preview',files={'file':('profile.pdf',pdf,'application/pdf')})
        assert preview.status_code==200,preview.text
        assert preview.json()['profile_url']==a
        detailed = client.post(path+'/pdf/analyze-file',data={'name':'Fixture candidate','profile_url':a},
                               files={'file':('profile.pdf',pdf,'application/pdf')})
        assert detailed.status_code==200,detailed.text
        reviewed = detailed.json()
        assert reviewed['id']==cid and reviewed['score']==100
        assert reviewed['initial_score']==result['record']['score']
        assert 'public_score' not in reviewed
        assert reviewed['source_memberships']==['public','internal']
        assert reviewed['source_kind']=='recruiter_pdf'
        assert client.get(path+'/candidates/'+cid+'/pdf').content==pdf
        rows = client.get(path+'/candidates').json()
        assert len(rows)==3 and next(x for x in rows if x['id']==cid)['has_pdf']
        before = list(calls)
        assert internal(client,a,'FinTech Project Manager').json()['record']['score']==100
        assert calls==before
        # Removing a candidate frees exactly one source slot and deletes the PDF.
        removed = client.delete(path+'/candidates/'+cid)
        assert removed.status_code==200,removed.text
        assert removed.json()['source_stats']['public_count']==1
        assert removed.json()['source_stats']['internal_count']==1
        assert removed.json()['source_stats']['both_count']==0
        assert client.get(path+'/candidates/'+cid+'/pdf').status_code==404
        saved = client.get(path).json()
        assert saved['source_stats']['unique_count']==2
        assert all(x['url']!=a for x in saved['discovery'])


def test_automatic_pdf_batch_workflow(tmp_path, monkeypatch):
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path/'auto.sqlite3'))
    settings = RoleSettings()
    role = analyze_role(DEMO_JD,settings,Provider('demo'))
    a = profile_url('jane-doe')
    b = profile_url('robin-smith')
    lead = {'url':a,'name':'Jane Doe','headline':'FinTech Project Manager',
            'evidence':'FinTech Project Manager','role_evidence':'Project Manager','domain_evidence':'FinTech'}
    jid = store.save_job({'jd':DEMO_JD,'settings':settings.model_dump(),'role':role.model_dump(),
                         'provider':'chatgpt','model':'fixture','approved':True,'discovery':[lead]})
    calls=[]
    class FakeProvider:
        mode='chatgpt'
        model='fixture'
        def generate(self, system, payload, schema):
            calls.append(payload['source_kind'])
            source=payload['profile_evidence']
            data=demo_profile(CandidateInput(name='Fictional',profile_text=source),role,settings,source).model_dump()
            return schema.model_validate(data)
    monkeypatch.setattr(app_module,'Provider',lambda mode,model=None:FakeProvider())
    path=f'/api/jobs/{jid}'
    def upload(client,pdf,name='Profile.pdf',authorized='true'):
        return client.post(path+'/pdf/auto',data={'authorized':authorized},files={'file':(name,pdf,'application/pdf')})
    pdf=make_pdf(['Jane Doe',a,*DEMO_CANDIDATES[0]['profile_text'].splitlines()])
    new=make_pdf(['Robin Smith',b,*DEMO_CANDIDATES[0]['profile_text'].splitlines()])
    ambiguous=make_pdf(['Jane Doe','Project Manager'])
    with TestClient(app_module.app) as client:
        client.post(path+'/discover/recover').raise_for_status()
        initial, = client.get(path+'/candidates').json()
        assert 'score' not in initial and not calls
        assert upload(client,pdf,authorized='false').status_code==400
        assert upload(client,b'bad pdf').status_code==400
        before=list(calls)
        uncertain=upload(client,ambiguous)
        assert uncertain.status_code==200,uncertain.text
        assert uncertain.json()['status']=='review' and calls==before
        reviewed=upload(client,pdf)
        assert reviewed.status_code==200,reviewed.text
        data=reviewed.json()
        assert data['status']=='saved' and data['match_kind']=='matched'
        assert data['record']['id']==initial['id']
        assert 'initial_score' not in data['record'] and data['record']['score']==100
        assert data['record']['initial_source']=='cached_search_summary'
        assert calls==['recruiter_pdf']
        client.post(path+'/discover/recover').raise_for_status()
        retained, = client.get(path+'/candidates').json()
        assert retained['id']==initial['id'] and retained['score']==100
        assert data['record']['pdf_filename']=='jane_doe.pdf'
        assert 'jane_doe.pdf' in client.get(path+'/candidates/'+initial['id']+'/pdf').headers['content-disposition']
        before=list(calls)
        duplicate=upload(client,pdf,'Profile (1).pdf')
        assert duplicate.json()['status']=='duplicate' and calls==before
        # A different PDF byte stream with the same text is still a duplicate.
        from pypdf import PdfReader
        writer=PdfWriter()
        writer.append(PdfReader(BytesIO(pdf)))
        writer.add_metadata({'/Title':'Re-exported profile'})
        stream=BytesIO();writer.write(stream)
        reexport=stream.getvalue()
        assert reexport!=pdf
        same=upload(client,reexport,'Profile (2).pdf')
        assert same.json()['status']=='duplicate' and calls==before
        other=upload(client,new)
        assert other.status_code==200,other.text
        assert other.json()['match_kind']=='new'
        assert other.json()['record']['candidate']['name']=='Robin Smith'
        assert other.json()['record'].get('initial_score') is None
        records=client.get(path+'/candidates').json()
        assert len(records)==2 and all(r['has_pdf'] for r in records)
        assert client.get(path+'/candidates/'+initial['id']+'/pdf').content==pdf
        assert client.get(path).json()['source_stats']['public_count']==1


def test_linkedin_export_batch_same_name_and_repeats(tmp_path, monkeypatch):
    from pypdf import PdfReader
    from pypdf.annotations import Link
    app_module = importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path/'linkedin.sqlite3'))
    settings = RoleSettings()
    role = analyze_role(DEMO_JD, settings, Provider('demo'))
    jid = store.save_job(dict(jd=DEMO_JD, settings=settings.model_dump(), role=role.model_dump(),
                              provider='chatgpt', model='fixture', approved=True))
    base = f'/api/jobs/{jid}'
    calls = []

    def analyze(candidate, *args, **kwargs):
        calls.append(candidate.profile_url)
        return dict(score=77, coverage=80, source_kind='recruiter_pdf', analysis={})
    monkeypatch.setattr(app_module,'Provider',lambda *a,**kw: None)
    monkeypatch.setattr(app_module,'analyze_candidate',analyze)

    def export(slug, company='Example Bank', edition='one'):
        # Generic filename, two contact lines with one embedded target, then a
        # larger name after sidebar text, as in a two-column LinkedIn export.
        pdf = make_pdf(['Contact','www.linkedin.com/in/jane-',slug+' (LinkedIn)',
                        'Top Skills','Delivery','Jane Doe','FinTech Manager',company])
        writer = PdfWriter(clone_from=PdfReader(BytesIO(pdf)))
        page = writer.pages[0]
        content = page.get_contents().get_data().replace(
            b'(Jane Doe) Tj', b'/F1 26 Tf (Jane Doe) Tj /F1 11 Tf')
        stream = DecodedStreamObject()
        stream.set_data(content)
        page[NameObject('/Contents')] = writer._add_object(stream)
        for y in (710,696):
            writer.add_annotation(0,Link(rect=(40,y,240,y+12),
                                        url=profile_url('jane-'+slug)+'?trk='+edition))
        page[NameObject('/Annots')] = writer._add_object(page['/Annots'])
        writer.add_metadata({'/Title':edition})
        buf = BytesIO()
        writer.write(buf)
        return buf.getvalue()

    with TestClient(app_module.app) as client:
        def send(pdf, endpoint='auto', **attrs):
            res = client.post(base+'/pdf/'+endpoint, data={'authorized':'true',**attrs},
                              files={'file':('Profile (1).pdf',pdf,'application/pdf')})
            assert res.status_code == 200, res.text
            return res.json()
        for i in range(1,5):
            blob = export('doe-'+str(i))
            hints = send(blob,'preview')
            assert hints['name_hint']=='Jane Doe' and hints['profile_url']==profile_url('jane-doe-'+str(i))
            result = send(blob)
            assert result['status']=='saved' and result['match_kind']=='new'
            record = result['record']
            filename = 'jane_doe' + (f'-{i}' if i>1 else '') + '.pdf'
            assert record['pdf_filename']==filename
            download = client.get(base+'/candidates/'+record['id']+'/pdf')
            assert download.content==blob and filename in download.headers['content-disposition']
            assert send(blob)['status']=='duplicate'
            newer = export('doe-'+str(i),edition='two')
            assert newer!=blob and send(newer)['status']=='duplicate'
        assert len(calls)==4
        changed = send(export('doe-4',company='Other Bank'))['record']
        assert changed['id']==record['id'] and changed['pdf_filename']=='jane_doe-4.pdf'
        assert len(calls)==5 and len(store.candidates(jid))==4
        # A manually confirmed file with no link should also cost one analysis.
        uncertain = make_pdf(['Jordan Example','FinTech Manager','Different Co'])
        assert send(uncertain)['status']=='review'
        first = send(uncertain,'analyze-file',name='Jordan Example')
        again = send(uncertain,'analyze-file',name='Jordan Example')
        assert first['id']==again['id'] and again['duplicate']
        assert len(calls)==6 and len(store.candidates(jid))==5
