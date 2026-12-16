'use strict';
// Recruiter mode uses the same saved searches and serial workers as Advanced settings.
(() => {
  const body = document.body;
  const filesOnly = body.hasAttribute('data-files-only');
  if (filesOnly) {
    $('collectionMethod').parentElement.hidden = true;
    $('jobRunState').textContent = 'No collection running.';
  }
  const active = () => body.dataset.view !== 'advanced';
  const work = () => body.dataset.view === 'work';
  const show = (id, value) => { $(id).hidden = !value; };
  const text = (id, value) => { $(id).textContent = value; };
  const count = (n, noun) => n+' '+noun+(n===1?'':'s');
  const join = values => values.filter(Boolean).join(' · ');
  const queue = window.profileQueue, collection = window.profileCollection;
  const excluded = new Set();
  let action = '', viewed = '', resultRows = [], person = 0;
  let ready = false, connected = false, lastView = 'home', failedCollection = false;
  let jobs = [];
  function tell(value='', error=false){
    text('deskMessage',value);
    show('deskMessage',value);
    $('deskMessage').classList.toggle('problem',error);
  }
  function notice(value,error){
    if(!active() || !error || ['collect','analyze'].includes(action))return;
    let hint = 'Something went wrong. Try again or check Advanced settings for details.';
    if(/sign.in|reconnect|account|model access|connected/i.test(value))hint='Check your ChatGPT sign-in and try again.';
    else if(/usage limit|rate limit/i.test(value))hint='ChatGPT reached its usage limit. Resume this search later.';
    else if(/document extraction|selectable text|file exceeds/i.test(value))hint='We couldn’t read this file. Try a document with selectable text or paste the description.';
    else if(action==='find')hint=current?'The search paused. Saved candidates are safe. Choose Resume search to continue.':'We couldn’t read the job requirements. Check the description and try again.';
    else if(action==='open')hint='We couldn’t load this search. Try opening it again.';
    tell(hint,true);
  }
  function change(view){
    body.dataset.view=view;
    const advanced = !active(), results=view==='results', isNew=view==='new';
    show('returnRecruiter',advanced);
    show('home',view==='home');
    show('backgroundJobs',view==='jobs');
    $('goJobs').setAttribute('aria-pressed',String(view==='jobs'));
    show('workflow',isNew || work() || results);
    show('newIntro',isNew);
    show('jobView',work() || results);
    show('workView',work());
    show('resultView',results);
    show('access',!connected && !advanced && (isNew || work()));
    $('goHome').setAttribute('aria-pressed',String(view==='home'));
    $('goNew').setAttribute('aria-pressed',String(isNew));
    $('goAdvanced').setAttribute('aria-pressed',String(advanced));
    [...$('steps').querySelectorAll('span')].forEach((step,index)=>{
      const selected = index===(isNew?0:results?2:1);
      if(selected)step.setAttribute('aria-current','step');
      else step.removeAttribute('aria-current');
    });
    if(!advanced)lastView=view;
    if(view==='home')$('allowAnalysis').checked=false;
    window.scrollTo(0,0);
    update();
  }
  function searches(list){
    jobs=list;
    $('savedSearches').innerHTML=jobs.map((job,i)=>{
      const complete=job.analyzed && job.analyzed===job.found;
      const date=new Date(job.created.replace(' ','T')+'Z').toLocaleDateString('en-GB',
        {day:'numeric',month:'short',year:'numeric',timeZone:'Asia/Tokyo'});
      const stage=job.provider!=='chatgpt'?'Advanced':complete?'Review':job.collected>job.analyzed?'Analyze':job.found?'Collect':'Resume';
      return '<button class="jobRow" data-index="'+i+'"><span><strong>'+esc(job.title)+'</strong>'+
        (job.search_description?'<small class="jobDescription">'+esc(job.search_description)+'</small>':'')+'<small>'+
        esc(join([job.city,date,job.provider==='demo'?'Demo':'']))+'</small></span>'+
        '<span class="jobNumbers"><b>'+job.found+' found · '+job.collected+' collected · '+job.analyzed+' analyzed</b>'+
        '<progress max="'+Math.max(1,job.found)+'" value="'+job.analyzed+'"></progress></span>'+
        '<span class="resume">'+stage+' →</span></button>';
    }).join('') || '<p>No searches yet. Create a search to get started.</p>';
    if(!ready){
      ready=true;
      if(body.dataset.view==='loading')change(jobs.length?'home':'new');
    }
  }
  function savedPending() {
    const taken=new Set(records.filter(r=>r.has_pdf || r.retrieval || queue.items().some(f=>f.candidate_id===r.id))
      .map(r=>r.candidate.profile_url?.toLowerCase()));
    return (current?.saved_matches||[]).filter(item=>!taken.has(item.url.toLowerCase())).map(item=>({
      ...item, filename:item.name, candidate_id:'saved-'+item.token, sourceType:item.source, source:'retrieval'
    }));
  }
  function summary(){
    const files=queue.items();
    const done=new Set(files.filter(f=>f.status==='analyzed').map(f=>f.candidate_id));
    const ranked=records.filter(r=>done.has(r.id) && (r.has_pdf || r.source_kind==='reviewed_page'))
      .sort((a,b)=>b.score-a.score);
    return {ranked,files,pending:[...files.filter(f=>f.status==='pending'),...savedPending()]};
  }
  function chooseView(){
    if(!current)return change('new');
    if(current.provider!=='chatgpt')return change('advanced');
    const {ranked}=summary();
    if(ranked.length && ranked.length===records.length && !savedPending().length)openResults();
    else change('work');
  }
  function prepare(){
    if(viewed===current.id)return;
    viewed=current.id;
    show('descriptionEditor',false);
    excluded.clear();
    $('allowAnalysis').checked=false;
    $('requirements').open=false;
    failedCollection=false;
    $('resultSource').value='all';
    $('resultScope').value='ranked';
    $('findPerson').value='';
  }
  function update(){
    if(!current || (!work() && body.dataset.view!=='results'))return;
    prepare();
    const {ranked,files,pending}=summary(), job=current;
    const total=records.length, target=job.source_stats?.limits.public??50;
    text('jobName',job.role.title);
    text('jobDescription',job.search_description || '');
    show('jobDescription',job.search_description);
    text('changeDescription',job.search_description?'Edit description':'Add description');
    text('jobMeta',join([job.settings.city,job.settings.country,job.settings.languages.join(' / ')]));
    $('criteriaList').innerHTML='<p>'+esc(job.role.role_summary)+'</p>'+job.role.criteria.map(c=>
      '<p><b>'+esc(c.importance)+'</b> · '+esc(c.requirement)+'</p>').join('')+
      (job.excluded_requirements?.length?'<p class="attention">Some requirements could not be verified and were excluded. Review them in Advanced settings.</p>':'');
    text('changeView',work()?'View candidates':'Back to progress');
    show('changeView',total>0);
    if(!work())return renderResults();
    const identified=job.source_stats?.public_count||0;
    const local=job.saved_first;
    show('catalogueNote',!!local || !!job.localIssue);
    if(local || job.localIssue)text('catalogueNote',job.localIssue ||
      local.total+' saved profiles searched · '+savedPending().length+' saved matches pending · '+
      local.missing+' connections need text · '+(job.repeatCount??job.public_repeats?.length??0)+' public repeats skipped');
    const remaining=(job.discovery||[]).some(x=>candidateLead(x) && !records.some(r=>r.candidate.profile_url===x.url));
    const searchMore=!job.approved || identified<target || remaining;
    $('progressLines').innerHTML=[
      ['New public profiles',identified,Math.max(target,identified)],
      ['Profiles collected',files.length,total],
      ['Detailed reviews',ranked.length,total]
    ].map(([label,n,max])=>'<div class="metric"><span>'+label+'</span><progress aria-label="'+label+'" max="'+
      Math.max(max,1)+'" value="'+n+'"></progress><b>'+n+(max?' / '+max:'')+'</b></div>').join('');
    show('resumeSearch',searchMore && !action);
    text('resumeSearch',total || identified?'Resume search':'Find candidates');
    $('resumeSearch').className=total && (collection.count() || pending.length)?'secondary':'';
    show('collectProfiles',!filesOnly && job.approved && collection.count()>0 && !action);
    text('collectProfiles','Collect '+count(collection.count(),'profile'));
    $('collectProfiles').className=pending.length?'secondary':'';
    show('reconnect',!filesOnly && failedCollection && !action);
    show('pendingCard',pending.length>0 && !action);
    const missing=records.filter(r=>!r.has_pdf && r.candidate.profile_url &&
      !window.downloadedPdfStatusForCandidate(r.id) && !r.retrieval);
    show('manualProfiles',filesOnly && job.approved && missing.length && !action);
    text('manualCount',count(missing.length,'profile')+' to save');
    if(filesOnly && !action){
      $('manualList').innerHTML=missing.map(r=>'<div><span><strong>'+esc(r.candidate.name)+
        '</strong><small>'+esc(r.headline)+'</small></span><button data-open="'+esc(r.id)+
        '" aria-label="Open profile for '+esc(r.candidate.name)+'">Open profile</button></div>').join('');
    }
    if(!action) {
      text('activity',savedPending().length?'Saved matches are ready. Collect any new profiles, then review your selection.':!total?'Find candidates to start the review.':ranked.length===total?'All profiles have been analyzed.':
        !pending.length && !collection.count()?'No more linked profiles are available. Check Advanced settings for import options.':
        pending.length?'Choose which profiles to analyze.':filesOnly?'Choose Open profile below to save a PDF.':'Collect profiles to check the full job requirements.');
      renderPending(pending);
    }
  }
  function sourceLink(id){
    const item=queue.items().find(f=>f.candidate_id===id);
    if(!item)return '';
    const page=item.source==='reviewed_page';
    return '<a download href="/api/jobs/'+encodeURIComponent(current.id)+(page?'/pages/':'/downloads/')+
      encodeURIComponent(id)+(page?'/text':'/pdf')+'">'+(page?'Profile text':'Original PDF')+' ↓</a>';
  }
  function selectCount(){
    const pending=summary().pending;
    const selected=pending.filter(f=>!excluded.has(f.candidate_id));
    text('selectToggle',selected.length===pending.length?'Clear selection':'Select all');
    text('runAnalysis','Analyze '+count(selected.length,'profile'));
    $('runAnalysis').disabled=busy || !selected.length || !$('allowAnalysis').checked ||
      selected.some(f=>queue.needsReview(f.candidate_id) && !queue.confirmed(f.candidate_id));
  }
  function renderPending(pending){
    text('pendingTitle',pending.length+' ready for analysis');
    text('pendingReviewMode',window.searchDetails.reviewMode(current));
    $('pendingList').innerHTML=pending.map(f=>{
      const id=esc(f.candidate_id), review=queue.needsReview(f.candidate_id);
      const saved=f.source==='retrieval';
      const details=saved?'<small>'+esc(join([f.direct && f.acquired==='public'?'Connection · Public source':f.sourceType==='connection'?'Connection':f.sourceType==='public'?'Saved public':'Saved profile',
        f.mentions.length?'Role wording in '+f.mentions.map(m=>m.section).join(', '):'No exact role wording found']))+'</small>':'';
      const last=f.analysis_attempts?.at(-1)?.outcome;
      return '<div class="pendingRow"><label><input type="checkbox" data-choose="'+id+'" '+
        (excluded.has(f.candidate_id)?'':'checked')+'>'+esc(f.name)+details+'</label>'+(saved?'<a target="_blank" rel="noopener noreferrer" href="'+esc(f.url)+'">Open profile ↗</a>':sourceLink(f.candidate_id))+
        (review?'<label class="attention"><input type="checkbox" data-match="'+id+'" '+(queue.confirmed(f.candidate_id)?'checked':'')+'>I checked the PDF and confirmed this person’s identity.</label>':
          last==='failed'?'<small class="attention">Last attempt failed. Select to retry.</small>':'')+'</div>';
    }).join('');
    selectCount();
  }
  function locked(value){
    for(const id of ['changeDescription','goNew','goHome','goAdvanced','returnRecruiter','newSaved','searchSaved','addConnections','enrichPdf','startNew','connectChat','findCandidates','resumeSearch','collectProfiles','reconnect','changeView','selectToggle','collectionMethod'])$(id).disabled=value;
    $('accountStrip').inert=value;
    $('savedSearches').inert=value;
    $('pendingCard').inert=value;
    $('welcome').inert=value;
    if(!value){
      action='';
      text('findCandidates','Find candidates →');
      show('pauseWork',false);
      update();
    }
  }
  function begin(kind){
    action=kind;
    tell();
    if(kind==='analyze' || kind==='collect' || kind==='find'){
      show('pauseWork',kind!=='find');
      $('pauseWork').disabled=false;
      text('pauseWork','Pause');
      update();
    }
  }
  function newSearch(){
    reset();tell();viewed='';
    $('jdDetails').open=false;
    text('docState','');
    $('target').value=50;
    $('savedTarget').value=50;
    $('publicSavedTarget').value=50;
    change('new');
  }
  $('changeDescription').onclick=()=>{
    $('editDescription').value=current.search_description || '';
    show('descriptionEditor',true);
    $('editDescription').focus();
  };
  $('cancelDescription').onclick=()=>show('descriptionEditor',false);
  $('descriptionEditor').onsubmit=e=>{
    e.preventDefault();
    if(!current || busy)return;
    run(async()=>{
      const result=await api('/api/jobs/'+current.id+'/description','POST',
        {search_description:$('editDescription').value.trim()});
      current.search_description=result.search_description;
      show('descriptionEditor',false);
      await listJobs();
      update();
    });
  };
  $('manualList').onclick=e=>{
    const id=e.target.closest('[data-open]')?.dataset.open;
    if(id && !busy)run(()=>window.openServerProfile(id));
  };
  $('goNew').onclick=$('startNew').onclick=newSearch;
  $('goHome').onclick=()=>run(async()=>{tell();await listJobs();change('home');});
  $('goJobs').onclick=()=>{tell();change('jobs');window.refreshCollection?.();};
  $('goAdvanced').onclick=()=>{tell();change('advanced');};
  $('returnRecruiter').onclick=()=>run(async()=>{
    tell();
    if(lastView==='home' || (current && current.provider!=='chatgpt')){
      await listJobs();change('home');
    }else if(current){
      $('filter').value='';$('sort').value='score';await refresh();chooseView();
    }else change('new');
  });
  $('connectChat').onclick=()=>$('login').click();
  $('savedSearches').onclick=event=>{
    const row=event.target.closest('[data-index]');
    if(!row)return;
    run(async()=>{
      begin('open');
      const job=jobs[Number(row.dataset.index)];
      $('filter').value='';$('sort').value='score';
      await loadJob(job.id);
      chooseView();
    });
  };
  function readSavedLimits(){
    if(!$('savedTarget').reportValidity() || !$('publicSavedTarget').reportValidity())return null;
    return {connections:Number($('savedTarget').value),public:Number($('publicSavedTarget').value)};
  }
  function find(fresh){
    if(fresh && !$('target').reportValidity())return;
    const limits=fresh?readSavedLimits():current?.saved_limits;
    if(fresh && !limits)return;
    if(fresh && !(limits.connections || limits.public || Number($('target').value)))
      return tell('Enter a count above zero for at least one source.',true);
    if(fresh && !$('jd').value.trim())return tell('Upload or paste a job description first.',true);
    if(!connected)return tell('Sign in to ChatGPT to find candidates.',true);
    const desired=fresh?$('target').value:null;
    const options=limits?{limits}:{limit:current?.saved_first?.limit??50};
    return run(async()=>{
      begin('find');
      if(fresh){
        text('findCandidates','Reading job requirements…');
        await create();
        change('work');
      }
      text('activity','Preparing the search…');
      if(!current.approved)await approve();
      if(desired!==null){
        $('publicLimit').value=desired;
        $('internalLimit').value=Math.max(Number($('internalLimit').value),limits.connections+limits.public);
        await saveLimits(limits);
      }
      stopBatch=false;
      $('discoverStop').disabled=false;
      show('pauseWork',true);
      text('activity','Searching saved profiles on this computer…');
      try{
        while(!stopBatch){
          const local=await api('/api/jobs/'+current.id+'/saved/search','POST',{...options,combined:true});
          if(local.complete){
            current.saved_matches=local.items;
            current.saved_first={...options,total:local.total,missing:local.missing};
            current.localIssue='';
            update();
            break;
          }
          text('activity',local.pending_pdfs?'Reading saved PDFs…':'Indexed '+local.indexed+' of '+local.total+' saved profiles…');
        }
      }catch(e){
        current.localIssue='Saved search incomplete. '+e.message;
        tell(current.localIssue,true);
        if(!Number($('publicLimit').value))return;
      }
      if(stopBatch)return tell('Search paused. Resume to continue.');
      if(!Number($('publicLimit').value))return;
      show('pauseWork',true);
      text('activity','Looking for candidates…');
      const result=await discoverCandidates();
      if(result.stopped)tell('Search paused. Your results are saved.');
      else if(result.emptyInitial || !records.length)tell('No additional public profiles found. Try a broader job title or check the search terms in Advanced settings.');
      else if(result.candidateCount<result.target)tell('No further matches found. You can review the available candidates or resume later.');
    });
  }
  function savedProfiles(fresh,connectionsOnly=false){
    const limits=connectionsOnly ? {connections:current?.saved_limits?.connections || 50,public:0}
      : fresh ? readSavedLimits() : current?.saved_limits;
    if(fresh && !limits)return;
    if(fresh && !(limits.connections || limits.public))return tell('Enter a saved profile count above zero.',true);
    if(fresh && !$('jd').value.trim())return tell('Upload or paste a job description first.',true);
    if(fresh && !connected)return tell('Sign in to ChatGPT to read the new job description.',true);
    return run(async()=>{
      begin('find');
      if(fresh){
        $('findCandidates').textContent='Reading job requirements…';
        await create();
        change('work');
      }
      if(!current.approved)await approve();
      if(fresh){
        $('publicLimit').value=0;
        $('internalLimit').value=Math.max(Number($('internalLimit').value),limits.connections+limits.public);
        await saveLimits(limits);
      }
      await window.localProfiles.open(openResults,limits);
    });
  }
  $('newSaved').onclick=()=>savedProfiles(true);
  $('addConnections').onclick=()=>savedProfiles(false,true);
  $('searchSaved').onclick=()=>savedProfiles(false);
  $('findCandidates').onclick=()=>find(true);
  $('resumeSearch').onclick=()=>find(false);
  $('pauseWork').onclick=()=>{
    if(action==='find')$('discoverStop').click();
    if(action==='collect')collection.pause();
    if(action==='analyze')queue.pause();
    $('pauseWork').disabled=true;
    text('pauseWork','Pausing…');
  };
  $('enrichPdf').onclick=()=>{
    change('advanced');
    $('recruiterPdf').scrollIntoView({block:'start'});
    $('candidatePdfs').focus({preventScroll:true});
  };
  $('collectProfiles').onclick=()=>{
    if (filesOnly)return;
    text('collectionExplanation','Save '+count(collection.count(),'profile')+
      ($('collectionMethod').value==='pdf'?' using LinkedIn’s PDF export.':' as profile text. Separate detail pages may contain more information.'));
    $('collectDialog').showModal();
  };
  $('cancelCollect').onclick=()=>$('collectDialog').close();
  $('confirmCollect').onclick=()=>{
    $('collectDialog').close();
    $('allowAnalysis').checked=false;
    begin('collect');
    text('activity','Opening the first profile…');
    if(!filesOnly)collection.start($('collectionMethod').value==='text');
  };
  $('reconnect').onclick=()=>{
    const row=records.find(r=>r.candidate.profile_url && !window.downloadedPdfStatusForCandidate(r.id));
    if(row){change('advanced');run(()=>window.openServerProfile(row.id));}
  };
  $('pendingList').onchange=({target})=>{
    const {choose,match}=target.dataset;
    if(choose)target.checked?excluded.delete(choose):excluded.add(choose);
    if(match)queue.confirm(match,target.checked);
    selectCount();
  };
  $('selectToggle').onclick=()=>{
    const pending=summary().pending;
    if(pending.every(f=>!excluded.has(f.candidate_id)))pending.forEach(f=>excluded.add(f.candidate_id));
    else excluded.clear();
    renderPending(pending);
  };
  $('allowAnalysis').onchange=selectCount;
  $('runAnalysis').onclick=()=>{
    const ids=summary().pending.map(f=>f.candidate_id).filter(id=>!excluded.has(id));
    if(!ids.length || !$('allowAnalysis').checked || busy)return;
    begin('analyze');
    text('activity','Starting analysis…');
    queue.start(ids,true);
  };

  function openResults(){
    $('resultSource').value='all';
    $('resultScope').value=summary().ranked.length?'ranked':'other';
    $('findPerson').value='';
    change('results');
  }
  $('changeView').onclick=()=>work()?openResults():change('work');
  const position=(p={})=>join([p.title,p.company]) || 'Role unconfirmed';
  const languageStatus=l=>l.status==='stated'?join(['Stated',l.proficiency]):l.status==='inferred'?'Text only':'Unconfirmed';
  const languageLabel=l=>l.language+' · '+languageStatus(l);
  function renderResults(){
    const {ranked}=summary();
    const all=new Set(ranked.map(r=>r.id));
    const other=records.filter(r=>!all.has(r.id));
    const final=$('resultScope').value==='ranked';
    const q=$('findPerson').value.trim().toLocaleLowerCase();
    const pool=final?ranked:other, source=$('resultSource'), selected=source.value || 'all';
    const noConnections=final && !pool.some(row=>row.direct_connection || row.candidate_pool==='connection');
    const counts={all:pool.length,connection:0,public:0,other:0};
    const matches=(row,key)=>key==='all'||(key==='connection' && row.direct_connection)||(row.candidate_pool||'other')===key;
    for(const key of ['connection','public','other'])counts[key]=pool.filter(row=>matches(row,key)).length;
    source.replaceChildren(...Object.entries({all:'All sources',connection:'Connections',public:'Public',other:'Other'})
      .filter(([key])=>key!=='other'||counts.other||selected==='other')
      .map(([key,label])=>new Option(label+' ('+counts[key]+')',key)));
    source.value=selected;
    const overlap=pool.some(row=>row.direct_connection && row.candidate_pool!=='connection');
    text('sourceHint',join([noConnections?'No connections scored for this JD yet. Choose Add connections to ranking to find and analyze saved matches.':'',overlap?'A connection can also appear under its original source. Each person has one rank.':'',
      final && (selected!=='all'||q)?'Ranks and downloads cover the full list.':'']));
    show('sourceHint',noConnections || overlap || (final && !!ranked.length && (selected!=='all'||!!q)));
    $('resultScope').options[0].text='Ranked profiles ('+ranked.length+')';
    $('resultScope').options[1].text='Awaiting review ('+other.length+')';
    text('resultTitle',final?'Ranked profiles':'Awaiting review');
    text('resultNote',final?ranked.length+' of '+records.length+' reviewed. Highest job evidence scores first. Language is shown separately.':
      'These profiles are waiting for a detailed review and are excluded from the report.');
    show('downloads',final && ranked.length);
    show('reportHint',final && ranked.length);
    const base='/api/jobs/'+encodeURIComponent(current.id)+'/report.';
    $('getExcel').href=base+'xlsx';
    $('getPackage').href=base+'zip';
    let rank=0;
    resultRows=pool.map((r,i,rows)=>{
      if(!i || r.score!==rows[i-1].score)rank=i+1;
      return {r,rank:final?'#'+rank:'—'};
    }).filter(({r})=>matches(r,selected) &&
      join([r.candidate.name,position(r.analysis?.current),position(r.analysis?.previous),r.headline]).toLocaleLowerCase().includes(q));
    $('rankings').innerHTML=resultRows.length?
      '<div class="rankHead"><span>Rank</span><span>Candidate</span><span>Source</span><span>Current role</span><span>Languages</span><span>JD match</span></div>'+
      resultRows.map(({r,rank},i)=>{
        const a=r.analysis, label=esc(r.source_label || 'Other');
        if(!a)return '<button class="rankRow" data-person="'+i+'"><span class="rankNo">—</span><span><strong>'+
          esc(r.candidate.name)+'</strong></span><span class="origin">'+label+'</span><span>'+esc(r.headline || 'Role unconfirmed')+
          '</span><span class="lang">Unconfirmed</span><span class="mark">Unscored</span></button>';
        return '<button class="rankRow" data-person="'+i+'"><span class="rankNo">'+rank+'</span><span><strong>'+
          esc(r.candidate.name)+'</strong><small>'+esc(a.location)+'</small></span><span class="origin">'+label+'</span><span>'+
          esc(position(a.current))+'</span><span class="lang">'+(a.languages.map(l=>'<span>'+esc(languageLabel(l))+'</span>').join('')||'Unconfirmed')+
          '</span><span class="mark">'+esc(r.score)+'<small> / 100</small></span></button>';
      }).join(''):'<p class="empty">No candidates in this view.</p>';
  }
  $('resultScope').onchange=renderResults;
  $('resultSource').onchange=renderResults;
  $('findPerson').oninput=renderResults;
  function detail(index){
    person=index;
    const {r,rank}=resultRows[index], a=r.analysis, dates=r.role_dates||{};
    text('personRank',a?rank+' · '+r.score+' / 100 job match':'Awaiting detailed review');
    const role=key=>{
      const p=a[key]||{};
      return '<p><b>'+esc(position(p))+'</b><br>'+esc(join([p.dates,dates[key]])||'Dates unconfirmed')+'</p>';
    };
    const evidence=a?current.role.criteria.map(c=>{
      const e=a.evidence.find(item=>item.criterion_id===c.id);
      const status={strong:'Supported',partial:'Partial',contradicted:'Conflicting',not_stated:'Unconfirmed'}[e?.status]||'Unconfirmed';
      return '<div class="proof"><small>'+esc(c.importance)+' · '+status+'</small><b>'+esc(c.requirement)+'</b><p>'+esc(e?.explanation)+'</p>'+
        (e?.quote?'<blockquote>'+esc(e.quote)+'</blockquote>':'')+'</div>';
    }).join(''):'';
    const url=r.candidate.profile_url||'';
    const linkedin=/^https:\/\/(?:[\w-]+\.)*linkedin\.com\/in\//i.test(url)?
      '<a href="'+esc(url)+'" target="_blank" rel="noopener noreferrer">LinkedIn profile ↗</a>':'';
    if(!a){
      $('personInfo').innerHTML='<h2 id="personName">'+esc(r.candidate.name)+'</h2><p>'+esc(r.headline)+'</p>'+
        '<div class="actions">'+sourceLink(r.id)+linkedin+'</div><h3>'+(r.source_kind==='connection_pdf'?'Connection PDF':'Cached public search evidence')+'</h3>'+
        '<p>'+esc(r.candidate.profile_text)+'</p><p>Only a detailed profile review produces a JD score.</p>';
    }else $('personInfo').innerHTML='<h2 id="personName">'+esc(r.candidate.name)+'</h2><p>'+esc(a.location)+'</p>'+
      '<div class="actions">'+sourceLink(r.id)+linkedin+'</div><p>'+esc(a.summary)+'</p>'+
      '<h3>Current role</h3>'+role('current')+'<h3>Previous role</h3>'+role('previous')+
      (dates.interval?'<p class="attention">'+esc(dates.interval)+'</p>':'')+
      '<h3>Language evidence</h3>'+a.languages.map(l=>'<p><b>'+esc(languageLabel(l))+'</b></p>'+
        (l.status!=='not_stated' && l.quote?'<blockquote>'+esc(l.quote)+'</blockquote>':'')).join('')+
      '<p class="fine">Text alone does not establish proficiency. Confirm speaking ability with the candidate.</p>'+
      '<h3>Job requirements</h3>'+evidence;
    $('prevPerson').disabled=!index;
    $('nextPerson').disabled=index===resultRows.length-1;
    if(!$('personDialog').open)$('personDialog').showModal();
    $('personDialog').scrollTop=0;
  }
  $('rankings').onclick=event=>{
    const row=event.target.closest('[data-person]');
    if(row)detail(Number(row.dataset.person));
  };
  $('closePerson').onclick=()=>$('personDialog').close();
  $('prevPerson').onclick=()=>detail(person-1);
  $('nextPerson').onclick=()=>detail(person+1);
  window.recruiter={
    searches,notice,locked,active,update,savedPending,
    reviewPdfs(jid, ids){
      return run(async()=>{
        begin('open');
        $('filter').value='';
        $('sort').value='score';
        await loadJob(jid);
        prepare();
        excluded.clear();
        for(const f of summary().pending)if(!ids.has(f.candidate_id))excluded.add(f.candidate_id);
        $('allowAnalysis').checked=false;
        change('work');
        $('pendingCard').scrollIntoView({block:'nearest'});
      });
    },
    account(value){
      connected=value;
      $('chatLabel').classList.toggle('signedIn',connected);
      text('chatIdentity',connected ? (config.auth.email || 'Connected') : 'Signed out');
      show('connectChat',!connected);
      show('access',!connected && (work() || body.dataset.view==='new'));
    },
    file(name){text('docState',name);if(active())tell();},
    progress(value){if(active())text('activity',value);},
    collected({saved,stopping,unavailable,details,failure}){
      if(!active())return;
      failedCollection=Boolean(failure);
      const parts=[(stopping || failure?'Paused. ':'')+count(saved,'profile')+' saved.'];
      if(failure)parts.push(filesOnly?failure:'Check LinkedIn sign-in or try again. Saved profiles are safe.');
      if(unavailable.length)parts.push(filesOnly?unavailable.length+' restricted or incomplete. Use Enrich with PDF to add evidence.':'Couldn’t collect '+unavailable.join(', ')+'.');
      if(details.length)parts.push('Separate detail pages were excluded for '+details.join(', ')+'.');
      tell(parts.join(' '),!!failure || !!unavailable.length);
    },
    analyzed({completed,skipped,halt,stop,indexNote}){
      if(!active())return;
      $('allowAnalysis').checked=false;
      $('downloadAuthorized').checked=false;
      if(halt)tell(/usage limit|rate limit/i.test(halt)?'ChatGPT reached its usage limit. Resume later.':
        'Analysis paused. Your profiles are saved. Check the pending list and retry.',true);
      else if(skipped)tell(count(skipped,'profile')+' need an identity check. Review the original file below.',true);
      else if(stop)tell('Analysis paused. Your completed reviews are saved.');
      else if(completed){openResults();tell(indexNote||'');}
    }
  };
})();
