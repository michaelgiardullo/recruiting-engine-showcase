from recruiting.search_preview import parse_page, preview_page, short_searches

ROLE={'title':'Fintech Project Manager','search_terms':['fintech OR banking','project manager OR PMO','payments'],
      'related_keywords':['delivery','stakeholder management','project governance']}

def test_short_queries_are_broad_and_editable():
    options=short_searches(ROLE,'Tokyo')
    assert options[0]=='Fintech Project Manager Tokyo'
    assert 'fintech project manager' in options
    assert all(' AND ' not in s and '"' not in s for s in options)

def test_preview_inline_and_split_degrees_and_ads():
    page="""People
Jane Example · 2nd
PMO Manager | Fintech and Banking
Tokyo, Japan
Past: Project Manager at Example Bank
Connect
Easily find people who are actively hiring
Reactivate Premium
Robin Example
• 2nd
Recruiter | Fintech project manager positions
Tokyo
Summary: Recruiting for payments
Follow
Casey Example · 3rd+
Software Delivery Manager
Current: Delivery at Example Co
Message
"""
    rows=preview_page(page,ROLE,[{'name':'Jane Example','url':'https://jp.linkedin.com/in/jane-example/?trk=fixture'}])
    assert [r['name'] for r in rows]==['Jane Example','Casey Example','Robin Example']
    assert rows[0]['url']=='https://www.linkedin.com/in/jane-example/'
    assert rows[0]['search_matches']==['fintech','project manager']
    assert rows[2]['recruiter_title']
    assert 'Premium' not in rows[0]['evidence']
    assert not rows[1]['url']

def test_first_card_separate_degree_and_view_marker():
    rows=parse_page("Jordan Example\n2nd degree connection\nProject Manager\nConnect\nView Lee Example’s profile\nLee Example\n · 3rd+\nDelivery Lead")
    assert [r['name'] for r in rows]==['Jordan Example','Lee Example']
    assert rows[0]['headline']=='Project Manager'

def test_uncertain_links_and_unknown_format():
    links=[{'name':'Jane Example','url':'https://www.linkedin.com/in/jane-a/'},
           {'name':'Jane Example','url':'https://www.linkedin.com/in/jane-b/'}]
    rows=parse_page('Jane Example · 2nd\nPMO Lead',links)
    assert rows[0]['url']==''
    assert parse_page('Unstructured content with no markers')==[]
    assert parse_page('Jane Example · 2nd\nPMO Lead',[{'name':'Jane Example','url':'https://example.com/in/jane'}])[0]['url']==''

def test_no_model_call_for_page_preview(tmp_path,monkeypatch):
    import importlib
    from fastapi.testclient import TestClient
    from recruiting import store
    app=importlib.import_module('recruiting.app')
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'preview.sqlite3'))
    def fail(*args,**kwargs):
        raise AssertionError('No model call allowed')
    monkeypatch.setattr(app,'Provider',fail)
    jid=store.save_job({'approved':True,'role':ROLE})
    with TestClient(app.app) as client:
        endpoint='/api/jobs/'+jid+'/search-page/preview'
        body={'text':'Jane Example · 2nd\nFintech PMO','authorized':True}
        response=client.post(endpoint,json=body)
        assert response.status_code==200,response.text
        assert response.json()['model_calls']==0
        assert response.json()['profiles'][0]['name']=='Jane Example'
        assert client.post(endpoint,json={**body,'authorized':False}).status_code==422
        assert store.candidates(jid)==[]
