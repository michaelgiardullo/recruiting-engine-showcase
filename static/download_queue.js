'use strict';
/* Server-downloaded PDFs are saved without AI. Human selects a later analysis batch. */
(() => {
  const list=document.getElementById('downloadedItems');
  const status=document.getElementById('downloadedStatus');
  const checkAuth=document.getElementById('downloadAuthorized');
  const analyze=document.getElementById('analyzeSelected');
  const stopButton=document.getElementById('stopDownloaded');
  let jobId='', items=[], chosen=new Set(), needsReview=new Set(), confirmed=new Set();
  let notices=new Map(), running=false, stop=false;
  const element=(tag, cls='', value='')=>{
    const node=document.createElement(tag);
    if(cls)node.className=cls;
    if(value)node.textContent=value;
    return node;
  };
  function reset(job){
    if(jobId===job)return;
    jobId=job||''; items=[]; chosen.clear(); confirmed.clear(); needsReview.clear();
    notices.clear();checkAuth.checked=false;stop=false;running=false;
    list.replaceChildren();status.textContent='';stopButton.disabled=true;
  }
  window.resetDownloadedPdfs=reset;

  const japanTime = new Intl.DateTimeFormat('sv-SE',{
    timeZone:'Asia/Tokyo',year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'
  });
  function timestamp(value){
    if(!value)return 'not recorded';
    // SQLite CURRENT_TIMESTAMP is UTC without an offset.
    const date=new Date(value.includes('T')?value:value.replace(' ','T')+'Z');
    return Number.isNaN(date.valueOf())?'not recorded':japanTime.format(date)+' JST';
  }
  function renderTimes(content,item){
    const attempts=item.analysis_attempts||[];
    if(!attempts.length && item.status==='analyzed'){
      content.append(element('small','analysisTime',
        'Started '+timestamp(item.analysis_started_at)+' · Finished '+timestamp(item.analyzed_at)));
    }
    for(const attempt of attempts){
      const label={failed:'Failed',duplicate:'Existing analysis retained',
        analyzed:'Analyzed',started:'No completion recorded'}[attempt.outcome];
      content.append(element('small','analysisTime',label+' · Started '+timestamp(attempt.started_at)+
        ' · Finished '+timestamp(attempt.finished_at)));
    }
  }

  function render(){
    const available=items.filter(x=>x.status==='pending');
    chosen=new Set([...chosen].filter(id=>available.some(x=>x.candidate_id===id)));
    list.replaceChildren();
    if(!items.length){
      list.append(element('p','muted','No saved files yet. Import a page or save a PDF.'));
    }
    for(const item of items){
      const row=element('div','queueRow');
      row.dataset.candidateId=item.candidate_id;
      const label=element('label','queueSelect');
      const checkbox=document.createElement('input');
      checkbox.type='checkbox';checkbox.className='downloadCheck';
      checkbox.disabled=running||item.status==='analyzed';
      checkbox.checked=chosen.has(item.candidate_id);
      checkbox.onchange=()=>{
        if(checkbox.checked)chosen.add(item.candidate_id);
        else chosen.delete(item.candidate_id);
        renderButtons();
      };
      label.append(checkbox);
      const content=element('span');
      content.append(element('strong','',item.name+' — '+item.filename));
      const page = item.source==='reviewed_page';
      const description = page ? (item.status==='analyzed'?'Profile text · Analyzed':'Profile text · Waiting for analysis') : item.status==='analyzed' ?
        (item.source==='previous_analysis' ?
          'Already analyzed · saved before the new download queue' : 'Analyzed') :
        (item.has_analysis_pdf ? 'New PDF downloaded · previous analysis retained' :
          'Downloaded · waiting for analysis');
      content.append(element('small','',description));
      renderTimes(content,item);
      label.append(content);row.append(label);
      const link=element('a','queueDownload',page?'Download text':'Download PDF');
      link.href='/api/jobs/'+encodeURIComponent(jobId)+(page?'/pages/':'/downloads/')+
        encodeURIComponent(item.candidate_id)+(page?'/text':'/pdf');
      link.setAttribute('download',item.filename);
      row.append(link);
      if(needsReview.has(item.candidate_id)&&item.status==='pending'){
        const warn=element('label','queueConfirm');
        const confirmation=document.createElement('input');
        confirmation.type='checkbox';confirmation.className='downloadCheck';
        confirmation.checked=confirmed.has(item.candidate_id);
        confirmation.onchange=()=>{
          if(confirmation.checked)confirmed.add(item.candidate_id);
          else confirmed.delete(item.candidate_id);
        };
        warn.append(confirmation,document.createTextNode(
          ' I reviewed the downloaded PDF and confirm it belongs to this candidate.'));
        row.append(warn);
      }
      const message=notices.get(item.candidate_id);
      if(message)row.append(element('small','queueNotice',message));
      list.append(row);
    }
    const pending=available.length,analyzed=items.filter(x=>x.status==='analyzed').length;
    status.textContent=pending+' awaiting analysis · '+analyzed+
      ' already analyzed (including older PDFs) · '+chosen.size+' selected'+
      (running?' · Batch running':'');
    renderButtons();
  }
  function renderButtons(){
    analyze.disabled=running||!chosen.size||!jobId;
    stopButton.disabled=!running;
    document.getElementById('selectPending').disabled=running;
    document.getElementById('clearDownloadSelection').disabled=running;
    document.getElementById('refreshDownloads').disabled=running;
  }
  window.highlightDownloadedCandidate=cid=>{
    const row=[...list.querySelectorAll('.queueRow')]
      .find(node=>node.dataset.candidateId===cid);
    if(row)row.classList.add('justSaved');
  };
  window.savedPageFor=cid=>items.find(item=>item.candidate_id===cid && item.source==='reviewed_page');
  window.downloadedPdfStatusForCandidate=cid=>
    items.find(item=>item.candidate_id===cid)?.status || '';
  window.applyDownloadedSnapshot=(jid, snapshot)=>{
    if(!current||current.id!==jid||!current.approved)return [];
    reset(jid);
    items=Array.isArray(snapshot)?snapshot:[];
    document.getElementById('downloadQueue').hidden=false;
    render();
    // Stage 3 distinguishes queued PDFs from previously analyzed originals.
    window.refreshCandidateBadges?.();
    return items;
  };
  window.refreshDownloadedPdfs=async()=>{
    if(!current?.approved||current.provider!=='chatgpt'){
      reset('');
      document.getElementById('downloadQueue').hidden=true;
      return [];
    }
    const jid=current.id;
    reset(jid);
    const response=await api('/api/jobs/'+encodeURIComponent(jid)+'/downloads');
    if(!current||current.id!==jid)return [];
    return window.applyDownloadedSnapshot(jid,response.items||[]);
  };
  document.getElementById('refreshDownloads').onclick=()=>run(async()=>{
    await window.refreshDownloadedPdfs();
  });
  document.getElementById('selectPending').onclick=()=>{
    if(running)return;
    chosen=new Set(items.filter(x=>x.status==='pending').map(x=>x.candidate_id));
    render();
  };
  document.getElementById('clearDownloadSelection').onclick=()=>{
    if(running)return;
    chosen.clear();render();
  };
  checkAuth.onchange=renderButtons;
  stopButton.onclick=()=>{
    stop=true;stopButton.disabled=true;
    status.textContent='Stopping after the current analysis. Completed results are retained.';
  };
  // Both screens use the same queue, authorization checks, and retry behavior.
  window.profileQueue = {
    items: () => items,
    needsReview: id => needsReview.has(id),
    confirm: (id, yes) => yes ? confirmed.add(id) : confirmed.delete(id),
    confirmed: id => confirmed.has(id),
    start(ids, authorized){
      if(busy || running || !authorized)return;
      chosen=new Set(ids);
      checkAuth.checked=authorized;
      return analyze.onclick();
    },
    pause: () => stopButton.click()
  };
  analyze.onclick=()=>run(async()=>{
    if(running)return;
    if(!current?.approved||current.id!==jobId)throw Error('Select an approved job first.');
    if(!checkAuth.checked)throw Error('Confirm you are authorized to analyze the selected files.');
    const selectedSaved=window.recruiter?.active?.() ? window.recruiter.savedPending() : [];
    const selection=[...items.filter(x=>x.status==='pending'),...selectedSaved].filter(x=>chosen.has(x.candidate_id));
    if(!selection.length)throw Error('Choose at least one saved file.');
    running=true;stop=false;render();
    let completed=0,skipped=0,halt='',indexNote='',newReviews=false;
    try{
      for(const item of selection){
        if(stop)break;
        const id=item.candidate_id;
        status.textContent='Analyzing '+(completed+skipped+1)+' / '+selection.length+
          ': '+item.name+'… · ChatGPT · '+(current.model || 'model unavailable');
        window.recruiter?.progress('Analyzing '+(completed+skipped+1)+' of '+selection.length+' · '+item.name+'…');
        notices.set(id,'Analysis requested '+timestamp(new Date().toISOString())+' · In progress…');
        const row=[...list.querySelectorAll('.queueRow')].find(node=>node.dataset.candidateId===id);
        if(row){
          row.querySelector('.queueNotice')?.remove();
          row.append(element('small','queueNotice',notices.get(id)));
        }
        try{
          const page=item.source==='reviewed_page';
          const result=item.source==='retrieval'?
            await api('/api/jobs/'+encodeURIComponent(jobId)+'/saved/analyze','POST',{key:item.key,token:item.token,authorized:true}):
            await api('/api/jobs/'+encodeURIComponent(jobId)+
            (page?'/pages/':'/downloads/')+encodeURIComponent(id)+'/analyze','POST',
            page?{authorized:true,sha256:item.sha256}:{authorized:true,confirmed:confirmed.has(id)});
          if(result.status==='review'){
            needsReview.add(id);
            notices.set(id,result.reason||'Confirm the PDF identity before proceeding.');
            skipped++;
          }else if(['analyzed','duplicate','already_analyzed','already_saved'].includes(result.status)){
            notices.set(id,result.status==='duplicate'?'Existing PDF analysis retained.':
              'Analyzed successfully'+(typeof result.score==='number'?
                ' · '+result.score+'/100':'')+'.');
            chosen.delete(id);needsReview.delete(id);confirmed.delete(id);
            if(item.source!=='retrieval' && result.status==='analyzed')newReviews=true;
            completed++;
          }else throw Error('Unexpected PDF analysis result.');
        }catch(error){
          notices.set(id,'Analysis failed: '+error.message+' · Source file remains saved.');
          halt=item.filename+' · '+error.message;
          try{await window.refreshDownloadedPdfs();}
          catch{halt+=' · Refresh downloads to check the latest status.';}
          break;  // Keep the failed and untouched selections for a manual retry.
        }
        try{await refresh();}
        catch(error){
          halt='Could not refresh the saved results. '+error.message;
          break;
        }
      }
      // Review results are already committed. Local indexing can be retried separately.
      if(newReviews && !stop && !halt){
        try{
          while(!stop){
            window.recruiter?.progress('Indexing reviewed public profiles locally…');
            const batch=await api('/api/jobs/'+encodeURIComponent(jobId)+'/saved/index','POST');
            if(batch.complete){await refresh();break;}
          }
        }catch{
          indexNote='Reviews saved. Local indexing will retry on your next saved search. Check that Ollama is running.';
        }
      }
    }finally{
      running=false;render();
    }
    const summary=completed+' analyzed · '+skipped+' need identity review · '+
      (selection.length-completed-skipped)+(stop?' remaining after Stop':' remaining');
    status.textContent=summary+(halt?' · Stopped: '+halt:'')+(indexNote?' · '+indexNote:'');
    window.recruiter?.analyzed({completed,skipped,halt,stop,indexNote});
    message(summary+(halt?' · '+halt:''),Boolean(halt));
  });
})();
