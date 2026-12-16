'use strict';
const $=id=>document.getElementById(id);
let jdUpload=null;
let current=null,records=[],busy=false,stopBatch=false,config={},mode="chatgpt";
const fields=['name','profile_url','location','email','current_title','current_company','previous_title','previous_company','profile_text'];
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const label=s=>String(s).replaceAll('_',' ');
function message(text,error=false){$('message').hidden=!text;$('message').textContent=text;$('message').className=error?'error':'';window.recruiter?.notice(text,error);}
async function api(path,method='GET',body){const options={method};if(body!==undefined){if(body instanceof FormData)options.body=body;else{options.headers={'Content-Type':'application/json'};options.body=JSON.stringify(body);}}const res=await fetch(path,options);const data=await res.json();if(!res.ok){const e=new Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail??data));e.status=res.status;throw e;}return data;}
function lock(value){busy=value;window.recruiter?.locked(value);window.searchDetails?.lock(value);window.updatePdfBatchControls?.();window.lockReview?.(value);document.body.classList.toggle('working',value);for(const id of ['demo','newJob','analyze','approve','deleteJob','add','batchRun','jdFile','login','switchAccount','logout','jobs','model','accounts','outputLanguage','discover','recoverPublic','publicQuery','previewPdfs','analyzePdfs','candidatePdfs','pdfAuthorized','publicLimit','internalLimit','saveSourceLimits','manualQuery','searchPageText','pageAuthorized','screenPage','clearPage'])$(id).disabled=value;document.querySelectorAll('.jobButton,.deleteCandidate,.serverProfile').forEach(b=>b.disabled=value);$('batchStop').disabled=!value;document.querySelectorAll('#pdfPreview input').forEach(b=>b.disabled=value);}
async function run(fn){if(busy)return;lock(true);try{await fn();}catch(e){message(e.message,true);}finally{lock(false);}}
function settings(){return {title:$('title').value.trim(),country:$('country').value.trim(),city:$('city').value.trim(),languages:$('languages').value.split(',').map(x=>x.trim()).filter(Boolean),output_language:$('outputLanguage').value};}
function terms(){return [0,1,2].map(i=>$('term'+i).value.trim());}
function modelNote(){$('modelNote').textContent=mode==='demo'?'Fictional demo only. No usage charged.':config.auth?.connected?'Using your ChatGPT plan. No API key.':'Continue with ChatGPT before analyzing.';}
async function listJobs(){const jobs=await api('/api/jobs');window.recruiter?.searches(jobs);$('jobs').replaceChildren(new Option('New search',''));for(const job of jobs)$('jobs').append(new Option([job.title,job.search_description].filter(Boolean).join(' — ')+(job.provider==='demo'?' (demo)':''),job.id));$('jobs').value=current?.id||'';}
async function account(){config=await api('/api/config');const a=config.auth;$('accountStatus').textContent=a.connected?'Using ChatGPT plan · '+a.email:'Not signed in';$('login').textContent=a.connected?'Reconnect ChatGPT':'Continue with ChatGPT';$('accounts').replaceChildren(new Option('Add account',''));for(const x of a.accounts)$('accounts').append(new Option(x.email+' · '+x.id.slice(0,5),x.id));$('accounts').value=a.accounts.find(x=>x.active)?.id||'';window.searchDetails.setModels([]);modelNote();window.recruiter?.account(a.connected);if(a.connected){const models=await api('/api/auth/models');window.searchDetails.setModels(models);if(!models.length)message('No models available for this ChatGPT plan.',true);}}
async function signIn(id){const result=await api('/api/auth/start','POST',{account_id:id});window.location.assign(result.url);}
function showJDWarning(job){
  const panel=$('jdWarning'), skipped=job.excluded_requirements||[];
  panel.replaceChildren();
  panel.hidden=!skipped.length;
  if(panel.hidden)return;
  const summary=document.createElement('strong'), list=document.createElement('ul');
  summary.textContent=job.settings.output_language==='Japanese'
    ?'求人票で確認できなかったため、以下の項目を採点から除外しました。'
    :'These requirements were excluded from scoring because the app could not verify them in the JD.';
  for(const item of skipped){
    const row=document.createElement('li');
    row.textContent=item;
    list.append(row);
  }
  panel.append(summary,list);
}
function showJob(j){
  window.resetReview?.(j.id);
  if (current?.id !== j.id) {
    $('filter').value=''; $('sort').value='score';
    $('publicLinks').open=false;
    records=[];
    $('cards').replaceChildren();
  }
  $('jumpResults').hidden=!j.approved;
  $('jumpUpload').textContent=j.provider==='chatgpt'?'Downloaded PDFs / batch analysis ↓':'Manual import ↓';
  $('importHeading').textContent=j.provider==='chatgpt'?'4. Saved profiles / batch analysis':'4. Import candidate evidence';
  current=j;showJDWarning(j);$('publicLimit').value=j.source_stats?.limits.public??50;$('internalLimit').value=j.source_stats?.limits.internal??50;renderSourceStats();window.resetPdfPreview?.(j.id);window.resetDownloadedPdfs?.(j.id);window.setupSearchPreview?.(j);$('recruiterPdf').hidden=j.provider!=='chatgpt';$('publicQuery').value=j.public_query||j.role.title+' '+j.settings.city;$('discovery').hidden=!j.approved||j.provider!=='chatgpt';renderDiscovery(j.discovery||[]);$('welcome').hidden=true;$('role').hidden=false;$('import').hidden=!j.approved;$('results').hidden=!j.approved;$('roleTitle').textContent=j.role.title;$('roleSummary').textContent=j.role.role_summary;[0,1,2].forEach(i=>$('term'+i).value=j.role.search_terms[i]);$('keywords').textContent='Related keywords: '+j.role.related_keywords.join(', ');$('criteria').innerHTML=j.role.criteria.map(c=>`<div class="criteriaRow"><span class="tag">${esc(c.importance)}</span> ${esc(c.requirement)}<small>JD evidence: ${esc(c.jd_evidence)}</small></div>`).join('');$('searchLink').hidden=!j.approved;$('locationNote').textContent=`Apply LinkedIn location filters manually: ${j.settings.city}, ${j.settings.country}. Required language flags: ${j.settings.languages.join(', ')||'none'}.`;window.updateManualSearchLink?.();}
async function loadJob(id){const job=await api('/api/jobs/'+id);jdUpload=null;mode=job.provider;$('title').value=job.settings.title;$('country').value=job.settings.country;$('city').value=job.settings.city;$('languages').value=job.settings.languages.join(', ');$('outputLanguage').value=job.settings.output_language||'English';$('jd').value=job.jd;modelNote();showJob(job);await refresh();await listJobs();}
function reset(){$('searchDescription').value='';jdUpload=null;window.resetReview?.('');window.resetPdfPreview?.(null);window.resetDownloadedPdfs?.(null);window.setupSearchPreview?.(null);current=null;records=[];mode='chatgpt';modelNote();$('welcome').hidden=false;['role','import','results','jumpResults'].forEach(id=>$(id).hidden=true);$('jd').value='';$('title').value='';$('jdFile').value='';fields.forEach(id=>$(id).value='');$('jobs').value='';message('Ready for a new search.');}
async function create(){
  if(mode==='chatgpt'&&!config.auth?.connected)throw Error('Continue with ChatGPT first.');
  if(!['demo','chatgpt'].includes(mode))throw Error('Start a new ChatGPT search.');
  const body={jd:$('jd').value.trim(),search_description:$('searchDescription').value.trim(),settings:settings(),provider:mode,model:mode==='demo'?'':$('model').value};
  if(mode==='chatgpt'){
    body.efforts=window.searchDetails.efforts();
    if(jdUpload){
      body.jd_filename=jdUpload.name;
      if(jdUpload.text!==body.jd)body.uploaded_jd=jdUpload.text;
    }
  }
  const job=await api('/api/jobs','POST',body);
  records=[];
  showJob(job);
  render();
  await listJobs();
  return job;
}
async function approve(){if(!current)return;const job=await api(`/api/jobs/${current.id}/approve`,'POST',{terms:{terms:terms()}});showJob(job);await refresh();return job;}
async function addCandidate(c){return api(`/api/jobs/${current.id}/candidates`,'POST',c);}
async function refresh(){records=current?await api(`/api/jobs/${current.id}/candidates`):[];render();if(current)renderDiscovery(current.discovery||[]);await window.refreshDownloadedPdfs?.();}
window.refreshCandidateBadges=()=>render();
function profileTools(url, name, recordId=null) {
  const who = esc(name);
  return `<div class="profileTools">
    ${url ? `<a class="primary openProfile" href="${esc(url)}" target="_blank" rel="noopener noreferrer"
      aria-label="Copy filename and open profile for ${who} in a new tab">Copy &amp; open ↗</a>` : ''}
    <button class="secondary copyFilename" aria-label="Copy filename for ${who}">Copy filename</button>
    ${url && recordId && !window.downloadedPdfStatusForCandidate?.(recordId) ? `<button class="secondary serverProfile" type="button" data-cid="${esc(recordId)}">Server browser</button>` : ""}
  </div>`;
}

function initialScore(r) {
  return r.initial_score ?? r.public_score ??
    (['cached_search_summary','internal_search'].includes(r.source_kind) ? r.score : null);
}

function resultRow(r, criteria, sort, expanded) {
  const c = r.candidate;
  if (!r.analysis) {
    const pending = window.downloadedPdfStatusForCandidate?.(r.id)==='pending';
    const state = pending ? 'Awaiting analysis' : 'Awaiting collection';
    return `<article class="candidate compactCandidate" data-record="${esc(r.id)}">
      ${profileTools(c.profile_url, c.name, r.id)}
      <details class="candidateDetails" ${expanded ? 'open' : ''}>
        <summary><span class="rowScore">—<small>Unscored</small></span>
          <span class="rowPerson"><span class="nameLine"><strong>${esc(c.name)}</strong>
          <span class="pdfBadge">${state}</span></span>
          <span class="rowSubtitle">${esc(r.headline || (r.source_kind==='connection_pdf'?'Connection':'Public search result'))}</span></span>
          <span class="expandIcon" aria-hidden="true">›</span></summary>
        <div class="candidateBody">
          <strong>${r.source_kind==='connection_pdf'?'Connection PDF':'Cached public search evidence'}</strong><p class="profileText">${esc(c.profile_text)}</p>
          <p class="muted">A detailed review requires a saved profile or PDF.</p>
          <button class="danger deleteCandidate" data-id="${esc(r.id)}" ${busy ? 'disabled' : ''}>Delete</button>
        </div>
      </details><div class="copyFeedback" role="status"></div>
    </article>`;
  }
  const a = r.analysis;
  const position = p => [p.title, p.company, p.dates].filter(Boolean).join(' · ') || 'Not established';
  const currentRole = [a.current.title, a.current.company].filter(Boolean).join(' · ');
  const subline = [currentRole || r.headline, a.location].filter(Boolean).join(' · ') || 'Role and location unconfirmed';
  const cached = r.source_kind === 'cached_search_summary';
  const initial = initialScore(r);
  const score = sort === 'initial' ? initial : r.score;
  const page = window.savedPageFor?.(r.id);
  const scoreLabel = sort === 'initial' || cached ? 'Initial' : r.has_pdf ? 'PDF' : page?.status==='analyzed' ? 'HTML' : 'Evidence';
  const lang = a.languages.map(l =>
    `<span class="tag ${l.status === 'stated' ? '' : 'flag'}" title="${esc(l.quote)}">${esc(l.language)} · ${esc(label(l.status))}${l.proficiency ? ' · '+esc(l.proficiency) : ''}</span>`).join('');
  const required = a.evidence.filter(e => criteria[e.criterion_id]?.importance === 'required');
  const proven = required.filter(e => e.status === 'strong').map(e => criteria[e.criterion_id].requirement);
  const verify = required.filter(e => e.status !== 'strong').map(e =>
    criteria[e.criterion_id].requirement+' ('+label(e.status)+')');
  const source = r.source_memberships?.map(s => s === 'public' ? 'Public search' : 'LinkedIn internal').join(' + ');
  const kw = r.keyword_indicator;
  const sourceText = cached ? 'Cited cached search summary' :
    r.source_kind === 'recruiter_pdf' ? 'Extracted Recruiter PDF text' : 'Original imported profile';
  return `<article class="candidate compactCandidate" data-record="${esc(r.id)}">
    ${profileTools(c.profile_url, c.name, r.id)}
    <details class="candidateDetails" ${expanded ? 'open' : ''}>
      <summary>
        <span class="rowScore">${esc(score)}<small>${scoreLabel} / 100</small></span>
        <span class="rowPerson">
          <span class="nameLine"><strong title="${esc(c.name)}">${esc(c.name)}</strong>
            ${r.has_pdf ? '<span class="pdfBadge">PDF analyzed</span>' : ''}
            ${page ? '<span class="pdfBadge">Page '+(page.status==='analyzed'?'analyzed':'saved')+'</span>' : ''}
            ${!page && window.downloadedPdfStatusForCandidate?.(r.id)==='pending' ?
              '<span class="pdfBadge queuePdfBadge">PDF downloaded</span>' : ''}</span>
          <span class="rowSubtitle" title="${esc(subline)}">${esc(subline)}</span>
        </span>
        <span class="expandIcon" aria-hidden="true">›</span>
      </summary>
      <div class="candidateBody">
        <h3>${esc(c.name)}</h3>
        ${source ? `<p class="muted">${esc(source)}</p>` : ''}
        ${r.headline ? `<p>${esc(r.headline)}</p>` : ''}
        ${cached ? '<p class="muted">Cached public search evidence · incomplete / unverified</p>' : ''}
        <p><strong>Current</strong> · ${esc(position(a.current))}<br>
          <strong>Previous</strong> · ${esc(position(a.previous))}<br>
          <strong>Location</strong> · ${esc(a.location || 'Not stated')}
          <span class="tag ${a.location_status === 'match' ? '' : 'flag'}">${esc(label(a.location_status))}</span>
        </p>
        <p><strong>${r.has_pdf ? 'Detailed PDF evidence' : cached ? 'Initial public evidence' : 'JD evidence'} ${esc(r.score)}/100</strong>
          ${r.has_pdf || page?.status==='analyzed' ? (initial != null ? ' · Initial evidence '+esc(initial)+'/100' : '') : ' · PDF not yet analyzed'}
          <br>${esc(r.coverage)}% evidence coverage
          ${kw?.score != null ? ` · ${esc(kw.score)}% keyword coverage (${esc(kw.matched_count)}/${esc(kw.total_count)})` : ''}
        </p>
        <div>${lang}</div><p>${esc(a.summary)}</p>
        <div class="evidence">
          <strong>Documented required qualifications</strong><p>${esc(proven.join(' · ') || 'Not established')}</p>
          <strong>Required qualifications to verify</strong><p>${esc(verify.join(' · ') || 'None flagged')}</p>
        </div>
        <details><summary>Inspect matching evidence · ${esc(r.model)}</summary>
          ${kw ? `<div class="evidence"><strong>Python keyword evidence</strong><p>${esc(kw.groups.filter(g=>g.matched.length).map(g=>g.matched.join(' / ')).join(', ') || 'No literal matches. Semantic evidence still considered.')}</p></div>` : ''}
          ${a.evidence.map(e => `<div class="evidence">
            <strong>${esc(criteria[e.criterion_id]?.requirement || e.criterion_id)}</strong>
            <span class="tag ${['not_stated','contradicted'].includes(e.status) ? 'flag' : ''}">${esc(label(e.status))}</span>
            <p>${esc(e.explanation)}</p>${e.quote ? `<blockquote>${esc(e.quote)}</blockquote>` : ''}
          </div>`).join('')}
          <div class="evidence"><strong>Language evidence</strong>
            ${a.languages.map(l=>`<p>${esc(l.language)} · ${esc(label(l.status))}${l.quote ? ' — '+esc(l.quote) : ''}</p>`).join('')}
          </div>
        </details>
        <details><summary>${sourceText}</summary><p class="profileText">${esc(c.profile_text)}</p></details>
        <div class="actions">
          ${r.has_pdf ? `<a href="/api/jobs/${encodeURIComponent(current.id)}/candidates/${encodeURIComponent(r.id)}/pdf">Download ${esc(r.pdf_filename || 'original PDF')} ↓</a>` : ''}
          ${c.profile_url ? `<a href="${esc(c.profile_url)}" target="_blank" rel="noopener noreferrer">Open without copying ↗</a>` : ''}
          ${c.email ? `<a href="mailto:${esc(c.email)}">Email known contact ↗</a>` : ''}
          <button class="danger deleteCandidate" data-id="${esc(r.id)}" ${busy ? 'disabled' : ''}>Delete</button>
        </div>
      </div>
    </details>
    <div class="copyFeedback" role="status"></div>
  </article>`;
}

function render() {
  const cards = $('cards');
  if (!current) {cards.replaceChildren(); return;}
  const q = $('filter').value.toLowerCase();
  const legacySort = $('sort').querySelector('option[value="initial"]');
  legacySort.hidden = !records.some(r=>initialScore(r)!=null);
  if(legacySort.hidden && $('sort').value==='initial')$('sort').value='score';
  const sort = $('sort').value;
  let view = records.filter(r => [r.candidate.name, r.analysis?.current?.title, r.analysis?.current?.company,
    r.analysis?.previous?.title, r.analysis?.previous?.company, r.headline, r.analysis?.location].join(' ').toLowerCase().includes(q));
  if (sort === 'score') view.sort((a,b)=>(b.score??-1)-(a.score??-1));
  if (sort === 'pdf') view = view.filter(r=>r.has_pdf).sort((a,b)=>b.score-a.score);
  if (sort === 'initial') view = view.filter(r=>initialScore(r)!=null).sort((a,b)=>initialScore(b)-initialScore(a));
  if (sort === 'name') view.sort((a,b)=>a.candidate.name.localeCompare(b.candidate.name));
  window.updateOutstandingPdfs?.(view);
  window.renderReview?.();
  window.recruiter?.update();
  $('count').textContent = `${view.length} of ${records.length} profiles`;
  $('copyHint').hidden = !view.length;
  const criteria = Object.fromEntries(current.role.criteria.map(c=>[c.id,c]));
  const names = pdfNames.forJob(records, current.discovery || []);
  const expanded = new Set([...cards.querySelectorAll('.candidateDetails[open]')].map(d=>d.parentElement.dataset.record));
  cards.innerHTML = view.map(r=>resultRow(r, criteria, sort, expanded.has(r.id))).join('') ||
    '<p class="muted">No matching records to display.</p>';
  cards.querySelectorAll('.compactCandidate').forEach((row, i) => {
    const r = view[i];
    pdfNames.bind(row, names.get(r.candidate.profile_url || r.id));
  });
  if (busy) cards.querySelectorAll('.serverProfile').forEach(b=>b.disabled=true);
  cards.querySelectorAll('.serverProfile').forEach(b=>b.onclick=()=>run(async()=>{
    await window.openServerProfile(b.dataset.cid);
  }));
  cards.querySelectorAll('.deleteCandidate').forEach(b=>b.onclick=()=>run(async()=>{
    if (!confirm('Delete this imported profile?')) return;
    const d = await api(`/api/jobs/${current.id}/candidates/${b.dataset.id}`, 'DELETE');
    current.source_stats=d.source_stats;current.sourcing=d.sourcing;current.discovery=d.links;
    await refresh();
  }));
}
async function batch(items){if(!Array.isArray(items)||!items.length)throw Error('Provide a nonempty JSON array');stopBatch=false;let ok=0,errors=[];for(let i=0;i<items.length&&!stopBatch;i++){message(`Analyzing profile ${i+1} of ${items.length}…`);try{await addCandidate(items[i]);ok++;}catch(e){errors.push(`Row ${i+1}: ${e.message}`);stopBatch=true;}await refresh();}message(`${ok} analyzed, ${errors.length} failed${stopBatch?' (stopped)':''}.`+(errors.length?'\n'+errors.join('\n'):''),errors.length>0);}
$('login').onclick=()=>run(()=>signIn(config.auth?.accounts.find(x=>x.active)?.id||''));
$('switchAccount').onclick=()=>run(()=>signIn($('accounts').value));
$('logout').onclick=()=>run(async()=>{const result=await api('/api/auth/logout','POST');await account();message(result.revoked?'Signed out.':'Signed out locally. Remote revocation not confirmed; disconnect in ChatGPT settings.');});
$('jobs').onchange=()=>run(async()=>{if($('jobs').value)await loadJob($('jobs').value);else reset();});
$('newJob').onclick=()=>run(async()=>{reset();await listJobs();});
$('jdFile').onchange=()=>run(async()=>{const f=$('jdFile').files[0];if(!f)return;jdUpload=null;$('jd').value='';window.recruiter?.file('Reading your document…');
const data=new FormData();data.append('file',f);
let result;
try{result=await api('/api/extract','POST',data);}
catch(error){window.recruiter?.file('');$('jdFile').value='';throw error;}
jdUpload={name:f.name,text:result.text.trim()};$('jd').value=result.text;window.recruiter?.file(f.name);message('Loaded '+f.name+'. Ready to analyze.');});
$('analyze').onclick=()=>run(async()=>{message('Extracting job criteria…');await create();message('Review the criteria and edit the three search terms before approving.');});
$('approve').onclick=()=>run(async()=>{await approve();message('Search approved. Find public LinkedIn profiles.');});
function renderSourceStats(){const s=current?.source_stats;if(!s){$('sourceStats').textContent='';return;}$('sourceStats').textContent='Public: '+s.public_count+' / '+s.limits.public+' unique matches · Internal '+s.internal_count+' / '+s.limits.internal+'';}
async function saveLimits(saved){
  const internal=Number($('internalLimit').value);
  if(!$('internalLimit').value.trim()||!Number.isSafeInteger(internal)||internal<0)throw Error('Enter a non-negative whole number for the internal limit.');
  const publicLimit=Number($('publicLimit').value);if(!$('publicLimit').value.trim()||!Number.isSafeInteger(publicLimit)||publicLimit<0)throw Error('Enter a non-negative whole number for the public limit.');const r=await api('/api/jobs/'+current.id+'/source-limits','POST',{public:publicLimit,internal,saved});if(saved)current.saved_limits=saved;current.source_stats=r.source_stats;current.sourcing=r.sourcing;renderSourceStats();return r.source_stats;}
$('saveSourceLimits').onclick=()=>run(async()=>{await saveLimits();renderDiscovery(current.discovery||[]);message('Search limits saved.');});
function candidateLead(item){return !!(item.name&&item.evidence&&item.role_evidence);}
function renderPublicTrace(trace){
  const panel=$('publicTracePanel');
  panel.hidden=!trace;
  $('publicTrace').textContent=trace?JSON.stringify(trace,null,2):'';
}
function renderDiscovery(links){
  $('discoveryResults').replaceChildren();
  const byURL=new Map(records.map(r=>[r.candidate.profile_url,r]));
  const matches=links.filter(candidateLead);
  renderPublicTrace(current.last_public_search_trace);
  const unresolved=links.filter(x=>!candidateLead(x));
  renderSourceStats();$('discoveryCount').textContent=matches.length+' role-matched leads · '+unresolved.length+' unassessed citations · '+links.length+' distinct public links retained';
  $('publicLinks').hidden=!links.length;
  $('publicLinksSummary').textContent='Review public links ('+links.length+')';
  const names=pdfNames.forJob(records,links);
  for(const item of matches){
    const p=document.createElement('div');
    p.className='publicLead';
    p.innerHTML=profileTools(item.url,item.name)+'<strong>'+esc(item.name)+'</strong>';
    const feedback=document.createElement('div');
    feedback.className='copyFeedback';feedback.setAttribute('role','status');
    p.append(feedback);
    pdfNames.bind(p,names.get(item.url));
    const r=byURL.get(item.url);
    const note=document.createElement('div');
    note.className='muted';
    note.textContent=r?.score!=null ? (r.source_kind==='cached_search_summary'?'Previous initial score ':'JD match ')+r.score+'/100'
      : window.downloadedPdfStatusForCandidate?.(r?.id)==='pending'?'Awaiting analysis':'Awaiting collection';
    p.append(note);
    if(item.headline||item.evidence_from_citation_title){const headline=document.createElement('div');headline.className='rowSubtitle';headline.textContent=item.headline||item.title;headline.title=headline.textContent;p.append(headline);}
    if(item.evidence_from_citation_title){const hint=document.createElement('small');hint.textContent='Indexed title evidence included; full profile not verified.';p.append(hint);}
    $('discoveryResults').append(p);
  }
  if(unresolved.length){
    const details=document.createElement('details');details.open=!matches.length;
    const summary=document.createElement('summary');summary.textContent=unresolved.length+' cited profiles with insufficient evidence (unassessed)';details.append(summary);
    for(const item of unresolved){const p=document.createElement('p');const link=document.createElement('a');link.href=item.url;link.target='_blank';link.rel='noopener noreferrer';link.textContent=item.title||item.url;p.append(link);if(item.evidence){const e=document.createElement('div');e.textContent=item.evidence;p.append(e);}details.append(p);}
    $('discoveryResults').append(details);
  }
}
async function recoverSavedPublic(){
  const result=await api('/api/jobs/'+current.id+'/discover/recover','POST');
  current.discovery=result.links;current.source_stats=result.source_stats;current.sourcing=result.sourcing;await refresh();
  return result;
}
$('recoverPublic').onclick=()=>run(async()=>{const r=await recoverSavedPublic();message(r.new_candidates+' role-matched leads recovered locally; '+r.links.length+' distinct public citations retained. 0 model calls. Collect profiles for detailed review.');});
$('discoverStop').onclick=()=>{stopBatch=true;$('discoverStop').disabled=true;message('Stopping after the current request. Saved results are retained.');};
$('discover').onclick=()=>run(discoverCandidates);
async function discoverCandidates(){
  const stats=await saveLimits();
  const target=stats.limits.public, batchSize=20, maxNoProgress=3;
  const query=$('publicQuery').value.trim();
  if(!query)throw Error('Enter a public-profile search query.');
  stopBatch=false;$('discoverStop').disabled=false;
  let links=current.discovery||[];
  let candidateCount=current.source_stats.public_count;
  let noProgress=0, attempts=0, lastBatch='', emptyInitial=false;
  renderDiscovery(links);
  try{
    const recovered=await recoverSavedPublic();
    links=recovered.links;candidateCount=recovered.candidate_count;
    while(!stopBatch&&candidateCount<target&&noProgress<maxNoProgress){
      attempts++;
      window.recruiter?.progress('Looking for candidates…');
      message('Searching public profiles · batch '+attempts+' · '+candidateCount+' / '+target+' role-matched leads…');
      const result=await api('/api/jobs/'+current.id+'/discover','POST',{query,batch_size:batchSize});
      links=result.links;current.discovery=links;current.discovery_query=query;current.source_stats=result.source_stats;current.sourcing=result.sourcing;current.last_public_search_trace=result.search_trace;
      const next=result.candidate_count;
      current.repeatCount=result.repeat_count;
      noProgress=next>candidateCount?0:noProgress+1;
      candidateCount=next;await refresh();
      const d=result.batch_diagnostics;
      lastBatch=d?'Last batch: '+d.cited_profiles+' cited profiles, '+d.with_summary+' usable summaries, '+d.role_matched+' role matches. ':'';
      $('discoveryCount').textContent+=' · '+lastBatch;
      if(candidateCount===0 && !result.saved_overlaps){emptyInitial=true;$('publicTracePanel').open=true;break;}
    }
    const reason=stopBatch?'Stopped by user.':candidateCount>=target?'Candidate target reached.':emptyInitial?'Stopped after one batch with no assessable role matches. Any cited profiles are retained below; inspect the public search trace.':'No new role-matched leads after three consecutive batches. Cached search may lack coverage or usable role evidence; try another broad query.';
    message(reason+' '+candidateCount+' / '+target+' candidates found. '+lastBatch+'Collect profiles for detailed review.');
  }catch(e){if(window.recruiter?.active())throw e;message('Stopped: '+e.message+' · '+candidateCount+' candidates found. Run again to resume.',true);}
  finally{$('discoverStop').disabled=true;}
  return {stopped:stopBatch, emptyInitial, candidateCount, target, noProgress};
}
$('deleteJob').onclick=()=>run(async()=>{if(current&&confirm('Delete this search and all its candidate records?')){await api('/api/jobs/'+current.id,'DELETE');reset();await listJobs();}});
$('add').onclick=()=>run(async()=>{message('Analyzing candidate…');await addCandidate(Object.fromEntries(fields.map(id=>[id,$(id).value.trim()])));fields.forEach(id=>$(id).value='');await refresh();message('Candidate analysis saved.');});
$('batchRun').onclick=()=>run(async()=>{
  const file=$('batch').files[0];
  if(!file?.name.toLowerCase().endsWith('.json'))throw Error('Choose a JSON file.');
  await batch(JSON.parse(await file.text()));
});
$('batchStop').onclick=()=>{stopBatch=true;message('Stopping after the current profile.');};
$('filter').oninput=render;$('sort').onchange=render;
$('demo').onclick=()=>run(async()=>{const data=await api('/api/demo');mode='demo';modelNote();$('title').value='Fintech Project Manager';$('country').value='Japan';$('city').value='Tokyo';$('languages').value='English, Japanese';$('jd').value=data.jd;await create();await approve();await batch(data.candidates);});
async function initialize(){try{await listJobs();const auth=new URLSearchParams(location.search).get('auth');if(auth){history.replaceState({},'',location.pathname);message(auth==='success'?'ChatGPT connected.':'Sign-in did not complete. Try again.',auth!=='success');}await account();}catch(e){message(e.message,true);}}
document.addEventListener('DOMContentLoaded',initialize,{once:true});
