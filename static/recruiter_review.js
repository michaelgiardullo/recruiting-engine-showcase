'use strict';
(() => {
  let job = '', identity = '';
  function clearPage(){
    identity = '';
    $('pageCheck').hidden = true;
    $('pageCandidate').replaceChildren();
    $('pageText').value = '';
    $('pageConfirm').checked = false;
    $('pageNote').textContent = '';
    $('pageMatch').textContent = '';
  }
  window.resetReview = jid => {
    if(job === jid)return;
    job = jid;
    clearPage();
    $('pageImport').open = false;
    $('pageFile').value = '';
    $('review').hidden = $('jumpReport').hidden = true;
    $('reviewZip').removeAttribute('href');
    $('reviewList').replaceChildren();
  };
  window.lockReview = locked => {
    $('pageImport').inert = locked;
    $('reviewZip').inert = locked;
  };
  function feedback(text, error=false){
    $('pageNote').textContent = text;
    $('pageNote').className = error?'pageError':'muted';
  }
  function match(){
    $('pageConfirm').checked = false;
    const selected = records.find(r=>r.id===$('pageCandidate').value);
    $('pageMatch').textContent = selected?.candidate.profile_url || 'Verify the candidate before saving.';
    $('pageSave').disabled = !selected;
  }
  $('pageCandidate').onchange = match;
  $('pageText').oninput = ()=>{$('pageConfirm').checked=false;};
  $('pageFile').onchange = ()=>run(async()=>{
    clearPage();
    const file = $('pageFile').files[0];
    if(!file)return;
    const data = new FormData();
    data.append('file',file);
    feedback('Reading the saved page locally…');
    try{
      const preview = await api('/api/jobs/'+encodeURIComponent(job)+'/pages/preview','POST',data);
      identity = preview.profile_url;
      const select = $('pageCandidate');
      select.add(new Option('Choose the matching candidate',''));
      for(const r of records){
        if(r.has_pdf || window.downloadedPdfStatusForCandidate(r.id))continue;
        if(identity && r.candidate.profile_url?.replace(/\/$/,'')!==identity.replace(/\/$/,''))continue;
        select.add(new Option([r.candidate.name,r.analysis?.current?.company,r.candidate.profile_url]
          .filter(Boolean).join(' · '),r.id));
      }
      if(select.length===1)throw Error('No eligible matching candidate. Check the saved search and existing files.');
      if(identity && select.length===2)select.selectedIndex=1;
      match();
      $('pageText').value = preview.text;
      $('pageCheck').hidden = false;
      feedback(identity?'Check the matching profile and its text.':'No profile URL found. Verify the candidate manually.');
    }catch(error){feedback(error.message,true);}
  });

  $('pageSave').onclick = ()=>run(async()=>{
    const cid = $('pageCandidate').value;
    const text = $('pageText').value.trim();
    if(!cid || !text || !$('pageConfirm').checked)return feedback('Check the candidate, text and confirmation first.',true);
    try{
      const saved = await api('/api/jobs/'+encodeURIComponent(job)+'/pages/'+encodeURIComponent(cid),
        'POST',{text,profile_url:identity,confirmed:true});
      window.applyDownloadedSnapshot(job,saved.items);
      window.highlightDownloadedCandidate(cid);
      clearPage();
      $('pageFile').value = '';
      feedback('Reviewed text saved. Select it below when ready to analyze.');
    }catch(error){feedback(error.message,true);}
  });

  window.renderReview = ()=>{
    const show = current?.approved && current.provider==='chatgpt';
    $('review').hidden = $('jumpReport').hidden = !show;
    if(!show)return;
    const scored = records.filter(r=>window.downloadedPdfStatusForCandidate?.(r.id)==='analyzed'
      && (r.has_pdf || r.source_kind==='reviewed_page')).sort((a,b)=>b.score-a.score);
    $('reviewCount').textContent = scored.length+' of '+records.length+' profiles reviewed · '+
      (records.length-scored.length)+' excluded';
    $('reviewZip').hidden = !scored.length;
    $('reviewZip').href = '/api/jobs/'+encodeURIComponent(current.id)+'/report.zip';
    const list = $('reviewList');
    list.replaceChildren();
    let rank = 0;
    scored.forEach((r,i)=>{
      if(!i || r.score!==scored[i-1].score)rank=i+1;
      const row=document.createElement('div');
      const name=document.createElement('strong'), score=document.createElement('b');
      const initial=initialScore(r);
      name.textContent='#'+rank+'  '+r.candidate.name;
      score.textContent=(initial==null?'':initial+' → ')+r.score+' / 100';
      row.append(name,score);
      list.append(row);
    });
  };
})();
