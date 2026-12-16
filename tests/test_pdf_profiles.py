from recruiting.pdf_profiles import identity_key, profile_pdf_hints


def test_pdf_identity_hints():
    r = profile_pdf_hints('Jane_Doe (1).pdf', 'Contact\nwww.linkedin.com/in/fictional-jane/ (LinkedIn)\nExperience')
    assert r == {'name_hint': 'Jane Doe', 'profile_url': 'https://www.linkedin.com/in/fictional-jane/', 'multiple_urls': False}
    assert identity_key(' JANE_Doe ') == identity_key('Jane Doe')


def test_ambiguous_profile_links_not_assigned():
    r = profile_pdf_hints('Candidate.pdf', 'https://www.linkedin.com/in/first/\nhttps://jp.linkedin.com/in/second/')
    assert r['multiple_urls'] and not r['profile_url']


def test_duplicate_regional_urls_canonicalized():
    r = profile_pdf_hints('Candidate.pdf', 'https://www.linkedin.com/in/first/\nhttps://jp.linkedin.com/in/first/')
    assert not r['multiple_urls'] and r['profile_url'] == 'https://www.linkedin.com/in/first/'


def test_no_url_invented():
    r = profile_pdf_hints('Candidate.pdf', 'https://linkedin.com.example.test/in/fake/\nExperience: Project Manager')
    assert not r['profile_url'] and not r['multiple_urls']


def test_original_pdf_storage_and_job_scope(tmp_path, monkeypatch):
    from recruiting import store
    monkeypatch.setenv('RECRUITING_DB', str(tmp_path / 'pdf.sqlite3'))
    first = store.save_job({})
    second = store.save_job({})
    data = b'%PDF-1.4 fixture bytes'
    saved = store.save_candidate(first, 'example', {'candidate': {'name': 'Fictional Person'}}, pdf_bytes=data)
    cid = saved['id']
    assert store.candidates(first)[0]['has_pdf'] is True
    assert store.get_candidate_pdf(first, cid) == data
    assert store.get_candidate_pdf(second, cid) is None
    store.delete_candidate(first, cid)
    assert store.get_candidate_pdf(first, cid) is None


def test_automatic_identity_matching():
    from recruiting.pdf_profiles import pdf_identity
    known = [{'name':'Jane Doe','url':'https://www.linkedin.com/in/jane-doe/',
              'context':['Example Bank']}]
    match = pdf_identity('Profile.pdf','Contact\nhttps://jp.linkedin.com/in/jane-doe/?trk=example\nJane Doe\nProject Manager',known)
    assert match['status']=='matched' and match['name']=='Jane Doe'
    match = pdf_identity('Jane_Doe (2).pdf','Jane Doe\nProject Manager\nExample Bank',known)
    assert match['status']=='matched'
    assert pdf_identity('Jane_Doe.pdf','Jane Doe\nProject Manager',known)['status']=='review'
    other = [{'name':'Jane Doe','url':'https://www.linkedin.com/in/jane-doe-other/','context':['Other Bank']}]
    assert pdf_identity('Jane_Doe.pdf','Jane Doe\nExample Bank',known+other)['status']=='review'
    new = pdf_identity('Profile (1).pdf','Contact\nhttps://www.linkedin.com/in/robin-smith-123/\nRobin Smith\nFintech Manager',known)
    assert new['status']=='new' and new['name']=='Robin Smith'
    assert pdf_identity('Profile.pdf','Contact\nJane Doe\nExperience',known)['status']=='review'
    assert pdf_identity('Jane_Doe.pdf','Jane Doe\nhttps://www.linkedin.com/in/jane-doe-other/',known)['status']=='review'
    assert pdf_identity('Profile.pdf','https://www.linkedin.com/in/jane-doe/\nhttps://www.linkedin.com/in/other/',known)['status']=='review'


def test_embedded_pdf_identity_without_visible_url():
    from io import BytesIO
    from pypdf import PdfWriter
    from pypdf.annotations import Link
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject
    from recruiting.pdf_profiles import pdf_annotation_urls, pdf_identity
    writer = PdfWriter()
    writer.add_blank_page(width=612,height=792)
    link=Link(rect=(0,0,100,100),url='https://jp.linkedin.com/in/robin-smith/?trk=fixture')
    writer.add_annotation(0,link)
    stream=BytesIO()
    writer.write(stream)
    urls=pdf_annotation_urls(stream.getvalue())
    assert urls==['https://www.linkedin.com/in/robin-smith/']
    assert pdf_identity('Profile.pdf','Robin Smith\nProject Manager',[],urls)['status']=='new'


def test_pdf_filenames_and_content_digest(tmp_path, monkeypatch):
    from recruiting import store
    from recruiting.pdf_profiles import pdf_filename, profile_text_digest
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'names.sqlite3'))
    assert pdf_filename('Jane Doe')=='jane_doe.pdf'
    assert pdf_filename('JANE DOE',{'jane_doe.pdf','jane_doe-2.pdf'})=='jane_doe-3.pdf'
    assert pdf_filename('山田 太郎')=='山田_太郎.pdf'
    assert pdf_filename('../John Doe')=='john_doe.pdf'
    assert profile_text_digest('Jane Doe\n Experience')==profile_text_digest('Jane Doe  Experience')
    jid=store.save_job({})
    payload={'candidate':{'name':'Jane Doe'}}
    a=store.save_candidate(jid,'linkedin.com/in/jane-a',payload,pdf_bytes=b'one')
    b=store.save_candidate(jid,'linkedin.com/in/jane-b',payload,pdf_bytes=b'two')
    c=store.save_candidate(jid,'linkedin.com/in/jane-c',payload,pdf_bytes=b'three')
    assert [a['pdf_filename'],b['pdf_filename'],c['pdf_filename']]==['jane_doe.pdf','jane_doe-2.pdf','jane_doe-3.pdf']
    updated=store.save_candidate(jid,'linkedin.com/in/jane-a',payload,pdf_bytes=b'updated')
    assert updated['id']==a['id'] and updated['pdf_filename']=='jane_doe.pdf'
    assert len(store.candidates(jid))==3
    assert store.get_candidate_pdf(jid,a['id'])==b'updated'

def test_distinct_pdf_header_with_same_name():
    from recruiting.pdf_profiles import pdf_identity
    old=[{'name':'Jane Doe','url':'https://www.linkedin.com/in/jane-doe-a/','context':['Example Bank']}]
    result=pdf_identity('Profile (2).pdf','Jane Doe\nOther Bank\nhttps://www.linkedin.com/in/jane-doe-b/',old,header_name='Jane Doe')
    assert result['status']=='new' and result['name']=='Jane Doe'
    assert result['profile_url']=='https://www.linkedin.com/in/jane-doe-b/'


def test_wrapped_contact_link_and_real_conflicts():
    from recruiting.pdf_profiles import pdf_identity, profile_text_digest
    from recruiting.engine import candidate_source
    from recruiting.schemas import CandidateInput
    url = 'https://www.linkedin.com/in/jane-doe-123/'
    wrapped = 'Contact\nwww.linkedin.com/in/jane-\ndoe-123 (LinkedIn)\nJane Doe\nFinTech Manager'
    full = wrapped.replace('jane-\n', 'jane-')
    assert profile_pdf_hints('Profile (1).pdf', wrapped)['profile_url'] == url
    assert profile_text_digest(wrapped) == profile_text_digest(full)
    embedded = [url+'?trk=fixture', url]
    for text in (wrapped, wrapped.replace(' (LinkedIn)', ''), full):
        identity = pdf_identity('Profile (1).pdf', text, [], embedded, 'Jane Doe')
        assert identity['status'] == 'new'
        assert identity['profile_url'] == url
        assert identity['name'] == 'Jane Doe'
    for text in (wrapped, 'https://www.linkedin.com/in/jane-doe-123?trk=private\nFinTech Manager'):
        source = candidate_source(CandidateInput(name='Jane Doe',profile_text=text))
        assert 'FinTech Manager' in source
        assert all(s not in source for s in ('linkedin.com', 'doe-123', 'trk=private'))
    other = 'https://www.linkedin.com/in/jane-other/'
    assert pdf_identity('Profile.pdf', wrapped, [], [other], 'Jane Doe')['status']=='review'
    assert pdf_identity('Profile.pdf', wrapped+'\n'+other, [], embedded, 'Jane Doe')['status']=='review'
    assert profile_pdf_hints('Profile.pdf',url+'\nJapan')['profile_url']==url


def test_legacy_identical_pdfs_merged_only_within_job(tmp_path, monkeypatch):
    from recruiting import store
    monkeypatch.setenv('RECRUITING_DB',str(tmp_path/'copies.sqlite3'))
    job, other = store.save_job({}), store.save_job({})
    def save(jid,key,slug,blob,**fields):
        c = {'name':'Jane Doe','profile_url':'https://www.linkedin.com/in/'+slug+'/' if slug else '',
             'profile_text':'Jane Doe\nFinTech Manager\nExample Bank'}
        return store.save_candidate(jid,key,dict(candidate=c,**fields),pdf_bytes=blob)
    keep = save(job,'linkedin.com/in/jane-a','jane-a',b'one')
    dup = save(job,'legacy-a','jane-a',b're-export',initial_score=51)
    copy = save(job,'unlinked','',b'one')
    distinct = save(job,'linkedin.com/in/jane-b','jane-b',b'two')
    separate = save(other,'linkedin.com/in/jane-a','jane-a',b'one')
    rows = store.candidates(job, reconcile_pdfs=True)
    assert [r['id'] for r in rows] == [keep['id'],distinct['id']]
    assert rows[0]['initial_score']==51 and rows[0]['pdf_filename']=='jane_doe.pdf'
    assert store.get_candidate_pdf(job,keep['id']) == b'one'
    assert store.get_candidate_pdf(job,dup['id']) is None
    assert store.get_candidate_pdf(job,copy['id']) is None
    assert store.get_candidate_pdf(job,distinct['id']) == b'two'
    assert store.get_candidate_pdf(other,separate['id']) == b'one'
    assert store.candidates(job, reconcile_pdfs=True)==rows
