'use strict';
// One user-selected profile at a time. The chosen search owns each PDF.
(() => {
  const dialog=$('pdfInbox'), job=$('inboxJob'), list=$('inboxList'), note=$('inboxNote');
  const files=$('inboxFiles'), watch=$('inboxWatch'), review=$('inboxReview');
  let scope, people, rows, watching, timer, working=false, changed=false, generation=0;
  const pending=()=>[...people.values()].filter(p=>p.status==='pending');
  function lockInbox(value) {
    working=value;
    for(const el of [watch,review,$('inboxChoose'),$('inboxClose')])el.disabled=value;
    job.disabled=value;
    review.disabled=value || !pending().length;
  }
  function request(file) {
    const data=new FormData();
    for(const [key,value] of Object.entries(scope))data.set(key,value);
    if(file)data.set('file',file);
    return api('/api/jobs/'+encodeURIComponent(job.value)+'/connection-pdfs','POST',data);
  }
  function counts(){
    const n=pending().length, left=[...people.values()].filter(p=>p.status==='missing').length;
    $('inboxCount').textContent=people.size+' profiles · '+left+' need a PDF · '+n+' ready · '+
      (people.size-left-n)+' previously collected';
    review.textContent='Review batch ('+n+')';
    review.disabled=working || !n;
  }
  function renderRow(person){
    const row=rows.get(person.url);
    const name=document.createElement('strong');
    name.textContent=person.name;
    row.replaceChildren(name);
    if(person.status==='missing'){
      const open=document.createElement('button');
      open.textContent='Open profile';
      open.setAttribute('aria-label','Open profile for '+person.name);
      open.onclick=async()=>{
        if(working || busy)return;
        const activeJob=job.value, token=generation;
        lockInbox(true);
        try{
          await window.openConnectionPdf(activeJob,person.url,result=>{
            if(token!==generation || activeJob!==job.value)return;
            changed=true;
            const item=result.items.find(i=>i.candidate_id===result.candidate_id);
            person.candidate_id=result.candidate_id;
            person.status=item?.status || 'pending';
            renderRow(person);
            counts();
            $('inboxProgress').textContent=person.name+' · Saved in this search’s database.';
          });
        }catch(e){note.textContent=e.message;}
        finally{lockInbox(false);}
      };
      row.append(open);
    }else{
      const label=document.createElement('small');
      label.className='saved';
      label.textContent={pending:'Ready for analysis',analyzed:'Analyzed',page:'Saved page'}[person.status];
      row.append(label);
    }
  }
  function stopWatching(){
    clearTimeout(timer);
    watching=null;
    watch.textContent='Watch PDF folder';
    $('inboxWatchState').textContent='';
  }
  async function load(){
    const token=++generation;
    stopWatching();
    people=new Map();
    rows=new Map();
    list.replaceChildren();
    $('inboxBody').hidden=true;
    $('inboxErrors').replaceChildren();
    $('inboxProgress').textContent='';
    if(!job.value){note.textContent='Select an approved search to store your PDFs.';return;}
    note.textContent='Checking saved PDFs…';
    $('inboxWatchState').textContent='';
    try{
      const data=await request();
      if(token!==generation)return;
      for(const p of data.people){
        people.set(p.url,p);
        const row=document.createElement('div');
        rows.set(p.url,row);
        renderRow(p);
        list.append(row);
      }
      list.scrollTop=0;
      note.textContent=people.size?'':'No profiles match this list.';
      $('inboxBody').hidden=!people.size;
      counts();
    }catch(e){if(token===generation)note.textContent=e.message;}
  }
  window.openConnectionPdfs=async filters=>{
    if(dialog.open)return;
    if(busy){$('connectionNote').textContent='Wait for the current action to finish before saving PDFs.';return;}
    scope=filters;
    changed=false;
    people=new Map();
    const token=++generation;
    $('inboxSource').textContent=
      ['Connections',filters.owner || 'Everyone',filters.query,filters.needs_pdf?'Needs PDF':''].filter(Boolean).join(' · ');
    note.textContent='Loading saved searches…';
    job.replaceChildren();
    $('inboxBody').hidden=true;
    watch.hidden=typeof window.showDirectoryPicker!=='function';
    dialog.showModal();
    try{
      const jobs=(await api('/api/jobs')).filter(j=>j.approved && j.provider==='chatgpt');
      if(token!==generation)return;
      if(!jobs.length){note.textContent='Create and approve a search first so the files have a job description.';return;}
      job.replaceChildren(new Option('Choose a search',''),...jobs.map(j=>
        new Option([j.search_description,j.title,j.city,j.created+' UTC'].filter(Boolean).join(' · '),j.id)));
      job.value=jobs.find(j=>j.id===current?.id)?.id || (jobs.length===1?jobs[0].id:'');
      lockInbox(false);
      await load();
    }catch(e){if(token===generation)note.textContent=e.message;}
  };
  job.onchange=load;
  async function save(batch){
    if(!batch.length || working)return;
    lockInbox(true);
    const progress=$('inboxProgress');
    let saved=0,duplicates=0,failed=0;
    try{
      for(const [i,file] of batch.entries()){
        progress.textContent='Checking PDF '+(i+1)+' of '+batch.length+'…';
        try{
          if(file.size>20000000)throw Error('File exceeds 20 MB.');
          const result=await request(file);
          if(!people.has(result.url))throw Error('List changed. Reopen to see the latest status.');
          people.set(result.url,result);
          renderRow(result);
          changed=true;
          if(result.duplicate)duplicates++;else saved++;
          counts();
        }catch(e){
          failed++;
          const line=document.createElement('div');
          line.textContent=file.name+' — '+e.message;
          $('inboxErrors').append(line);
        }
      }
      progress.textContent=saved+' saved · '+duplicates+' already collected · '+failed+' need attention';
    }finally{lockInbox(false);}
  }
  $('inboxChoose').onclick=()=>files.click();
  files.onchange=()=>{
    const batch=Array.from(files.files);
    files.value='';
    void save(batch);
  };
  // Read-only access to an explicitly chosen folder. Ignore existing files and subdirectories.
  async function scan(session,baseline=false){
    if(session!==watching)return;
    try{
      if((!working && !$('remoteDialog').open) || baseline){
        const batch=[], seen=new Map();
        for await(const handle of session.directory.values()){
          if(session!==watching)return;
          if(handle.kind!=='file'||!handle.name.toLowerCase().endsWith('.pdf'))continue;
          const file=await handle.getFile();
          const key=file.size+'-'+file.lastModified;
          if(!baseline && session.seen.get(file.name)!==key)batch.push(file);
          seen.set(file.name,key);
        }
        if(session!==watching)return;
        if(baseline || !working){
          session.seen=seen;
          await save(batch);
        }
      }
      if(session===watching)timer=setTimeout(()=>scan(session),2500);
    }catch(e){
      if(session===watching){stopWatching();note.textContent='Folder monitoring stopped. Choose saved PDFs to add any missing files.';}
    }
  }
  watch.onclick=async ()=>{
    if(watching){stopWatching();return;}
    lockInbox(true);
    try{
      const directory=await window.showDirectoryPicker({mode:'read'});
      const session=watching={directory,seen:new Map()};
      await scan(session,true);
      if(session!==watching)return;
      note.textContent='';
      watch.textContent='Stop watching';
      $('inboxWatchState').textContent='Watching '+directory.name+' for new PDFs while this window is open. Choose existing files separately.';
    }catch(e){
      if(e.name!=='AbortError')note.textContent='Choose a dedicated subfolder or select PDFs directly.';
    }finally{lockInbox(false);}
  };
  dialog.oncancel=e=>{if(working)e.preventDefault();};
  dialog.onclose=()=>{
    ++generation;
    stopWatching();
    people.clear();
    rows?.clear();
    list.replaceChildren();
    if(changed){
      window.refreshConnections?.();
      if(!busy)run(async()=>{await listJobs();if(current)await refresh();});
    }
  };
  $('inboxClose').onclick=()=>dialog.close();
  review.onclick=()=>{
    const ids=new Set(pending().map(p=>p.candidate_id));
    if(working || busy || !ids.size)return;
    changed=false;
    dialog.close();
    $('connections').close();
    window.recruiter.reviewPdfs(job.value,ids);
  };
})();
