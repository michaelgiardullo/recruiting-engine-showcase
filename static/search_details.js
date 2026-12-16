'use strict';
// Defaults for future jobs are independent of the open job's saved configuration.
window.searchDetails = (() => {
  const model=$('model'), dialog=$('searchInfo');
  const stages=[
    {id:'jd',label:'JD extraction',input:$('jdThinking'),key:'.jd.',prefer:['xhigh','high']},
    {id:'search',label:'Public search',input:$('thinkingLevel'),key:'.effort.',prefer:[]},
    {id:'profile',label:'Profile analysis',input:$('profileThinking'),key:'.profile.',prefer:['low']}
  ];
  function efforts(){
    return Object.fromEntries(stages.map(({id,input})=>[id,input.value || null]));
  }
  const names={none:'Instant',minimal:'Minimal',low:'Low',medium:'Medium',high:'High',xhigh:'Extra high',max:'Max'};
  const key='recruiting.newSearch';
  let models=[];
  function readDefault(suffix){
    try{return localStorage.getItem(key+suffix);}catch{return null;}
  }
  function remember(suffix,value){
    try{localStorage.setItem(key+suffix,value);}catch{/* Private browsing may disable storage. */}
  }
  function lock(locked){
    for(const {input} of stages)input.disabled=locked || input.options.length<2;
  }
  function displayLevels(){
    const chosen=models.find(m=>m.id===model.value);
    const supported=chosen?.reasoning_efforts||[];
    for(const {input,key,prefer} of stages){
      input.replaceChildren(new Option('Model default',''));
      for(const level of supported){
        if(Object.hasOwn(names,level))input.add(new Option(names[level],level));
      }
      const saved=readDefault(key+model.value);
      // An explicit Model default is distinct from a first visit.
      input.value=saved===null ? (prefer.find(level=>supported.includes(level))||'')
        : supported.includes(saved)?saved:'';
    }
    lock(busy);
    $('thinkingHelp').textContent=!chosen?'Sign in to see available levels.':
      supported.length?'Thinking levels apply independently. Lower levels can reduce time and usage. They do not set a spending limit.':
      'No adjustable levels are listed for this model.';
  }
  function setModels(available){
    models=available;
    model.replaceChildren(...models.map(m=>new Option(m.name,m.id)));
    const saved=readDefault('.model');
    const preferred=models.find(m=>m.id===saved)||models.find(m=>m.id==='gpt-6.2-sol')||models[0];
    if(preferred)model.value=preferred.id;
    displayLevels();
  }
  model.addEventListener('change',()=>{
    remember('.model',model.value);
    displayLevels();
  });
  for(const {input,key} of stages)input.addEventListener('change',()=>{
    remember('.model',model.value);
    remember(key+model.value,input.value);
  });

  function pane(description){
    $('viewDescription').setAttribute('aria-pressed',String(description));
    $('viewConfiguration').setAttribute('aria-pressed',String(!description));
    $('descriptionPane').hidden=!description;
    $('configurationPane').hidden=description;
  }
  function show(){
    const job=current;
    if(!job)return;
    const settings=job.settings, role=job.role;
    $('infoTitle').textContent=role.title;
    $('jdCaption').textContent=job.jd_filename?
      job.jd_filename+(job.uploaded_jd?' · Original text before edits':' · Extracted text'):
      'Saved text used for analysis';
    $('savedDescription').textContent=job.uploaded_jd||job.jd||'No saved description.';
    $('editedDescription').hidden=!job.uploaded_jd;
    $('editedDescription').open=false;
    $('analysisDescription').textContent=job.uploaded_jd?job.jd:'';
    const table=$('configurationPane');
    table.replaceChildren();
    function add(label,value){
      const title=document.createElement('dt'), detail=document.createElement('dd');
      title.textContent=label;
      detail.textContent=value==null || value===''?'Not specified':value;
      table.append(title,detail);
    }
    if(job.search_description)add('Search description',job.search_description);
    add('Job title',settings.title||role.title);
    add('Location',[settings.city,settings.country].filter(Boolean).join(', '));
    add('Required languages',settings.languages.join(', ')||'None specified');
    add('Output language',settings.output_language||'English');
    add('Public candidate limit',job.source_stats?.limits?.public);
    if(job.saved_limits){
      add('Connections',job.saved_limits.connections);
      add('Saved public profiles',job.saved_limits.public);
    }else if(job.saved_first?.limit!=null)add('Combined saved profile limit',job.saved_first.limit);
    add('Model',job.model);
    for(const {id,label} of stages){
      const level=job.efforts ? job.efforts[id] : job.reasoning_effort;
      add(label,job.provider==='chatgpt'?(names[level]||'Model default'):'Not applicable');
    }
    add(job.approved?'Approved search terms':'Suggested search terms',role.search_terms.join('\n'));
    add('Latest public query',job.discovery_query||'No query recorded');
    const trace=job.last_public_search_trace;
    if(trace?.input_query===job.discovery_query && trace?.requested_search_query){
      add('Query with site filter',trace.requested_search_query);
    }
    add('Job keywords',role.related_keywords.join(' · '));
    if(job.excluded_requirements?.length)add('Excluded requirements',job.excluded_requirements.join('\n'));
    pane(true);
    dialog.showModal();
    $('descriptionPane').scrollTop=$('configurationPane').scrollTop=0;
  }
  $('showSearchInfo').onclick=$('showAdvancedInfo').onclick=show;
  $('viewDescription').onclick=()=>pane(true);
  $('viewConfiguration').onclick=()=>pane(false);
  $('dismissInfo').onclick=()=>dialog.close();
  function reviewMode(job){
    const level=job.efforts ? job.efforts.profile : job.reasoning_effort;
    return 'ChatGPT · '+(names[level]||'Model default')+' reasoning · Reviews the saved profile against the JD criteria.';
  }
  return {setModels,lock,efforts,reviewMode};
})();
