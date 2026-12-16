'use strict';
(() => {
  const guest = document.body.hasAttribute('data-files-only');
  if (guest) return; // The PDF workflow needs no background profile reader.
  $('queueAccess').textContent = 'Verify the signed-in account. LinkedIn prohibits automated copying and may restrict the account.';
  $('removalRule').textContent = 'Profiles missing title, About and Experience are moved to the review CSV.';
  function showViews(result={}) {
    sampleBlocked = result.status === 'blocked';
    $('publicViewLabel').textContent = sampleBlocked ? 'Page when the test stopped' : 'First view';
    $('publicViews').hidden = !result.first_view;
    $('publicDismissed').hidden = !result.after_view;
    for (const [id,data] of [['publicFirst', result.first_view], ['publicAfter', result.after_view]]) {
      if (data) $(id).src = 'data:image/jpeg;base64,'+data;
      else $(id).removeAttribute('src');
    }
    if (sampleBlocked) {
      progress('Test stopped. '+result.reason+' No profile was changed.');
      return true;
    }
    if (result.status !== 'restricted') return false;
    items = items.filter(item => item.url !== selected.url);
    progress('Restricted · '+result.reason+(selected.saved ? '. Kept the saved text.' : '. Kept in Needs PDF.'));
    return true;
  }
  const dialog = $('connectionQueue'), owner = $('queueList'), consent = $('queueConsent');
  const start = $('queueStart'), pause = $('queuePause'), close = $('queueClose');
  const viewer = $('queueViewer'), skip = $('queueSkip'), state = $('queueState');
  const remaining = $('queueRemaining'), preview = $('queuePreview');
  const picker = $('queuePerson'), replace = $('queueReplace');
  const people = new Map();
  let collecting = false, sampleBlocked = false, selected = null, replacementDigest = '';
  const endpoint = guest ? '/api/public/connections/' : '/api/connections/collection/';
  let items = [], running = false, seq = 0, refresh, failed = false;
  let monitoring = false, job = {state:'idle'}, timer, pollId = 0, requesting = false;
  let lastPreview = '', lastIssues = '', refreshed = '';
  const active = () => ['running','waiting','pausing'].includes(job.state);
  const done = () => ['stopped','finished'].includes(job.state);
  window.profileCoverage = (text, details, totals = {}) => {
    const lines = new Set(text.split('\n'));
    const missing = ['Experience', 'Education', 'Skills'].filter(section =>
      !lines.has(section) && !(section === 'Skills' && lines.has('Top Skills')));
    const notes = [];
    if (missing.length) notes.push('Sections not found — ' + missing.join(', ') + '.');
    const counts = Object.entries(totals).map(([section,count]) => section + ' (' + count + ')');
    if (counts.length) notes.push('LinkedIn lists ' + counts.join(', ') + '. Check the preview for missing entries.');
    if (details) notes.push('“Show all” links may contain additional entries.');
    return notes.join(' ');
  };
  function controls() {
    if (monitoring) return;
    $('queueSetup').hidden = false;
    $('collectionProgress').hidden = $('collectionSkipped').hidden = $('queueCsv').hidden = true;
    $('queueTitle').textContent = collecting ? 'Collect missing profiles' : preview.hidden ? 'Test one profile' : 'Review profile text';
    $('queueChoose').hidden = collecting;
    $('removalRule').hidden = !collecting && preview.hidden;
    start.hidden = collecting || !preview.hidden;
    replace.hidden = !replacementDigest;
    replace.disabled = running || !consent.checked;
    remaining.hidden = (!collecting && preview.hidden) || !!replacementDigest;
    remaining.textContent = items.length ? 'Start background collection (' + items.length + ')' : 'Start background collection';
    remaining.disabled = running || requesting || !consent.checked || !items.length;
    picker.disabled = running || !people.size || !preview.hidden;
    start.disabled = sampleBlocked || running || !selected || !consent.checked;
    start.textContent = selected ? (failed ? 'Retry ' : selected.saved ? 'Retest ' : 'Test ') + selected.name : 'Test one profile';
    close.disabled = owner.disabled = consent.disabled = running;
    viewer.hidden = guest || collecting;
    viewer.disabled = running || !selected;
    $('queueNeedsPdf').hidden = !sampleBlocked;
    pause.hidden = skip.hidden = $('queueStop').hidden = $('queueResume').hidden = $('queueBackground').hidden = true;
  }
  picker.onchange = () => {
    showViews();
    selected = people.get(picker.value) || null;
    consent.checked = failed = false;
    $('queueUrl').textContent = selected?.url || '';
    state.textContent = selected
      ? (selected.saved ? 'Preview only. Your saved text stays in place until you replace it.' : 'Only this profile will be collected.')
      : 'Choose a person to test.';
    controls();
  };
  function progress(note) {
    state.textContent = items.length + ' remaining. ' + note;
  }
  async function plan() {
    showViews();
    const id = ++seq;
    items = [];
    people.clear();
    selected = null;
    replacementDigest = '';

    picker.replaceChildren(new Option('Choose a person',''));
    $('queueUrl').textContent = '';
    preview.hidden = true;
    $('queueSampleText').value = '';

    failed = consent.checked = false;
    $('queueIssues').textContent = $('queueCount').textContent = '';
    state.textContent = owner.value ? 'Checking saved profiles…' : 'Choose one list to see missing profiles.';
    controls();
    if (!owner.value) return;
    try {
      const result = await api(endpoint+'plan','POST',{owner:owner.value});
      if (id !== seq) return;
      items = result.items;
      $('queueCount').textContent = result.total + ' connections · ' +
        (result.total-items.length-result.pending-(result.restricted?.length||0)) + ' already saved · ' + result.pending + ' pending PDFs' +
        (result.restricted?.length ? ' · '+result.restricted.length+' restricted (Needs PDF)' : '');
      if (collecting) {
        state.textContent = items.length ? items.length + ' remaining. The job runs on this server.' : 'No missing profiles.';
        controls();
        return;
      }
      const choices = [...items, ...(result.restricted || []), ...result.retests.map(person => ({...person, saved:true}))];
      choices.sort((a,b) => a.name.localeCompare(b.name) || a.url.localeCompare(b.url));
      for (const person of choices) {
        people.set(person.url, person);
        const label = person.name + (person.saved ? ' (saved)' : '');
        picker.add(new Option(label, person.url));
      }
      state.textContent = items.length ? items.length + ' missing profiles. Choose a person to test.' : 'No missing profiles.';
      if (people.size && !items.length) state.textContent += ' Choose a person to retest.';
    } catch (e) { if (id === seq) state.textContent = e.message; }
    controls();
  }
  function target() {
    const person = monitoring ? job.current : selected;
    return {owner:monitoring ? job.owner : owner.value, url:person.url, name:person.name};
  }
  owner.onchange = plan;
  consent.onchange = controls;
  viewer.onclick = () => window.openConnectionViewer(target()).catch(e => { state.textContent = e.message; });
  async function capture(person) {
    progress('Reading ' + person.name + '… Waiting 5–10 seconds before scrolling to the end.');
    const result = await api(endpoint+'capture','POST',{owner:owner.value, ...person, confirmed:true});
    if (!['saved','already_saved','restricted','blocked'].includes(result.status)) {
      throw Error('Unexpected response.');
    }
    return result;
  }

  start.onclick = async () => {
    if (running || start.disabled || !preview.hidden) return;
    const person = selected;
    running = true;
    failed = false;
    controls();
    try {
      const fields = new FormData();
      fields.set('url',person.url);
      let result, text;
      if (person.saved) {
        progress('Retesting ' + person.name + '…');
        const old = await api('/api/connections/text','POST',fields);
        if (!old.digest) throw Error('Saved text changed. Reopen the list.');
        result = await api(endpoint+'capture','POST',{...target(), confirmed:true, preview_only:true});
        if (showViews(result)) return;
        if (result.status !== 'preview' || !result.text) throw Error('Could not load a new preview.');
        replacementDigest = old.digest;
        text = result.text;
      } else {
        result = await capture(person);
        if (showViews(result)) return;
        text = (await api('/api/connections/text','POST',fields)).text;
        if (!text) throw Error('Could not load the saved profile text for review.');
        items = items.filter(item => item.url !== person.url);
      }
      $('queueSampleName').textContent = 'Extracted text for ' + person.name;
      $('queueSampleText').value = text;
      preview.hidden = false;
      progress(person.saved ? 'Preview only. Close to keep the original or replace it below.' : 'Test complete. Review the saved text.');
      $('queueIssues').textContent = window.profileCoverage(text, result.details, result.totals);
    } catch (e) {
      failed = true;
      progress('Stopped at ' + person.name + '. ' + e.message + (guest ? '' : ' Choose View profile in app to inspect the page.'));
    } finally {
      running = false;
      controls();
    }
  };

  replace.onclick = async () => {
    if (running || !replacementDigest || replace.disabled) return;
    running = true;
    controls();
    try {
      await api('/api/connections/attach','POST',{
        url:selected.url, text:$('queueSampleText').value, confirmed:true, replace:true,
        previous_digest:replacementDigest
      });
      replacementDigest = '';
      progress('Saved the reviewed text for ' + selected.name + '.');
    } catch (e) {
      state.textContent = e.message;
    } finally {
      running = false;
      controls();
    }
  };


  function counts() {
    return job.saved+' saved · '+job.remaining+' remaining · '+(guest?'':job.removed+' removed · ')+job.skipped+' skipped'+
      (job.existing ? ' · '+job.existing+' previously saved' : '');
  }
  function currentText() {
    const name=job.current?.name || '';
    switch(job.state){
      case 'running': return 'Reading '+name+'…';
      case 'waiting': return 'Next up is '+name+'.';
      case 'pausing': return 'Pausing after the current profile…';
      case 'paused': return 'Paused before '+name+'.';
      case 'blocked': return 'Stopped at '+name+'. '+job.message;
      case 'finished': return 'Finished.';
      case 'stopped': return 'Run ended.';
      default: return 'No collection running.';
    }
  }
  function meter(node) {
    const completed=job.saved+job.skipped+job.removed+job.existing;
    node.max=Math.max(1,completed+job.remaining);
    node.value=completed;
  }
  function summary() {
    const idle=job.state==='idle', banner=$('collectionBanner');
    banner.hidden=idle;
    $('jobRunOpen').hidden=$('jobRunMeter').hidden=idle;
    $('queueCollect').textContent=!idle && !done()?'View collection progress':'Collect missing profiles';
    $('jobRunHeading').textContent=idle?'Connection collection':'Connection collection · '+job.owner;
    $('jobRunState').textContent=idle?currentText():counts()+' · '+currentText();
    $('jobRunLast').textContent=job.latest?'Latest saved profile · '+job.latest.name:'';
    if (idle) return;
    // Skipped profiles are review items. Only a blocked job needs intervention.
    const tone=job.state==='blocked'?'error':active() || job.state==='finished'?'running':'paused';
    banner.dataset.tone=$('jobRunState').dataset.tone=tone;
    $('collectionStatus').textContent='Connections · '+job.saved+' saved · '+job.remaining+' left · '+currentText();
    $('collectionDismiss').hidden=!done();
    meter($('jobRunMeter'));
    const version=job.id+'-'+job.saved+'-'+job.removed+'-'+job.skipped;
    if (refreshed!==version) {
      refreshed=version;
      if (!$('connectionQueue').open && $('connections').open && !$('profileEditor').open) window.refreshConnections();
    }
  }
  async function previewLatest() {
    const person=job.latest, key=job.id+'-'+job.saved;
    if (!person) { preview.hidden=true; return; }
    if (key===lastPreview) return;
    lastPreview=key;
    const fields=new FormData();
    fields.set('url',person.url);
    $('queueSampleName').textContent='Latest saved · '+person.name;
    $('queueSampleText').value='Loading preview…';
    preview.hidden=false;
    try {
      const result=await api('/api/connections/text','POST',fields);
      if (key!==lastPreview || !monitoring) return;
      const lines=result.text.split('\n');
      const name=lines.findIndex(line=>line.trim().toLocaleLowerCase()===person.name.toLocaleLowerCase());
      const first=lines.findIndex(line=>/^(summary|about|experience|職歴|概要)$/i.test(line));
      const from=name>=0 ? name : Math.max(0,first);
      const sample=$('queueSampleText');
      sample.value=lines.slice(from).join('\n').trim() || 'Saved text is no longer available.';
      sample.scrollTop=0;
    } catch {
      if (key===lastPreview) { lastPreview=''; $('queueSampleText').value='Preview unavailable. Retrying…'; }
    }
  }
  function clearStopView() {
    $('stopDetails').open=false;
    $('stopView').hidden=true;
    $('stopView').removeAttribute('src');
    $('stopViewNote').textContent='';
  }
  $('stopDetails').ontoggle=async()=>{
    if (!$('stopDetails').open || !job.has_view || $('stopView').hasAttribute('src')) return;
    const id=job.id;
    $('stopViewNote').textContent='Loading the saved view…';
    try {
      const result=await api(endpoint+'stopped-view?run_id='+encodeURIComponent(id));
      if (!monitoring || job.id!==id || !job.has_view) return;
      $('stopView').src='data:image/jpeg;base64,'+result.view;
      $('stopView').hidden=false;
      $('stopViewNote').textContent='This temporary view clears when you end the run.';
    } catch(e) {
      if (monitoring && job.id===id) $('stopViewNote').textContent=e.message;
    }
  };
  function renderJob() {
    if (!monitoring || !dialog.open) return;
    if (job.state==='idle') { dialog.close();return; }
    $('queueSetup').hidden=start.hidden=remaining.hidden=replace.hidden=true;
    $('collectionProgress').hidden=false;
    const blocked=job.state==='blocked';
    const help=$('collectionHelp');
    help.textContent=blocked ? (job.halted
      ? 'Collection has stopped. This profile and the remaining queue are unchanged. You can import saved PDFs without visiting the site.'
      : 'Collection has stopped. No more profiles will be visited until you resume.')
      : job.state==='paused' ? 'No profiles will be visited until you resume.'
      : job.state==='pausing' ? 'The current visit will finish before the job pauses.'
      : active() ? 'Close this window or leave the tab. Collection continues while the server is running.' : '';
    help.hidden=!help.textContent;
    $('stopDetails').hidden=!blocked || !job.has_view;
    if ($('stopDetails').hidden) clearStopView();
    $('queueNeedsPdf').hidden=!guest || !(blocked || (done() && job.skipped));
    $('queueTitle').textContent='Connection collection · '+job.owner;
    state.textContent=counts()+(done()?' · '+currentText():'');
    $('collectionCurrent').textContent=done()?'':currentText();
    $('collectionCurrent').dataset.tone=job.state==='blocked'?'error':'';
    meter($('collectionMeter'));
    close.disabled=false;
    skip.hidden=job.state!=='blocked' || !!job.halted;
    viewer.hidden=guest || skip.hidden;
    viewer.disabled=skip.disabled=requesting;
    pause.hidden=!active();
    pause.disabled=requesting || job.state==='pausing';
    $('queueStop').hidden=active() || done();
    $('queueResume').hidden=$('queueStop').hidden || !!job.halted;
    $('queueResume').textContent=job.state==='blocked'?'Retry and resume':'Resume';
    $('queueResume').disabled=$('queueStop').disabled=requesting;
    $('queueBackground').hidden=!active();
    $('queueCsv').hidden=!job.removed;
    $('queueIssues').textContent=job.removed?job.removed+' removed from this list. Review the CSV before taking any action.':'';
    $('collectionSkipped').hidden=!job.skipped;
    const issueKey=job.id+'-'+job.issues.length;
    if (lastIssues!==issueKey) {
      lastIssues=issueKey;
      $('skippedList').replaceChildren(...job.issues.map(item=>{
        const p=document.createElement('p'), link=document.createElement('a');
        link.href=item.url; link.textContent=item.name; link.target='_blank'; link.rel='noopener noreferrer';
        p.append(link,' · '+item.reason); return p;
      }));
    }
    if (blocked) {
      lastPreview='';
      preview.hidden=true;
      $('queueSampleText').value='';
    } else void previewLatest();
  }
  function display(result) {
    job=result;
    summary();
    renderJob();
  }
  function schedule() {
    clearTimeout(timer);
    timer=setTimeout(poll,monitoring || active()?1500:10000);
  }
  async function poll() {
    if (requesting) return;
    const id=++pollId;
    try {
      const result=await api(endpoint+'status'+(monitoring?'?details=true':''));
      if (id!==pollId || requesting) return;
      display(result);
    } catch {
      if (id!==pollId) return;
      if (job.id || monitoring) {
        $('collectionBanner').hidden=false;
        $('collectionBanner').dataset.tone='error';
        $('collectionStatus').textContent='Collection status unavailable. Reconnecting to the server…';
        if (monitoring) {
          state.textContent=$('collectionStatus').textContent;
          $('collectionHelp').hidden=true;
          $('collectionCurrent').textContent='';
        }
      }
    } finally { if (id===pollId) schedule(); }
  }
  function monitor() {
    showViews();
    ++seq;
    monitoring=true;
    lastPreview=lastIssues='';
    $('queueSampleText').value='';
    $('collectionSkipped').open=false;
    if(!dialog.open)dialog.showModal();
    renderJob();
  }
  async function command(action) {
    if (requesting) return;
    ++pollId;
    requesting=true;
    const starting=action==='start';
    if (starting) { running=true;controls();state.textContent='Starting background collection…'; }
    else renderJob();
    try {
      const result=await api(endpoint+(starting?'start':'control'),'POST',starting?
        {owner:owner.value,expected:items.length,confirmed:true}:{id:job.id,action});
      job=result;
      if (starting) monitor();
      summary();
    } catch(e) {
      if(dialog.open)state.textContent=e.message;
      else $('collectionStatus').textContent=e.message;
    } finally {
      requesting=false;
      running=false;
      if (monitoring)renderJob();else if(dialog.open)controls();
      schedule();
    }
  }
  remaining.onclick=()=>{if(!remaining.disabled && consent.checked && items.length)void command('start');};
  pause.onclick=()=>command('pause');
  skip.onclick=()=>command('skip');
  $('queueResume').onclick=()=>command('resume');
  $('queueStop').onclick=()=>command('stop');
  $('collectionDismiss').onclick=()=>command('dismiss');
  $('collectionView').onclick=$('jobRunOpen').onclick=()=>{
    if (!job.id) return;
    refresh=window.refreshConnections;
    monitor();
    void poll();
  };
  $('queueNeedsPdf').onclick=()=>{
    const list=monitoring ? job.owner : owner.value;
    refresh=null;
    dialog.close();
    void window.showMissingPdfs(list);
  };
  $('queueBackground').onclick=()=>{
    dialog.close();
    if ($('connections').open) $('connections').close();
  };
  close.onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(running && !monitoring)e.preventDefault();};
  dialog.onclose=()=>{
    clearStopView();
    showViews();
    ++seq;
    monitoring=false;
    lastPreview='';
    items=[];
    people.clear();
    selected=null;
    $('queueSampleText').value='';
    refresh?.();
  };
  window.connectionQueue=(owners,chosen,callback,collectMissing=false)=>{
    refresh=callback;
    if (job.id && !done()) {monitor();void poll();return;}
    collecting=collectMissing;
    owner.replaceChildren(new Option('Choose a list',''), ...owners.map(n=>new Option(n,n)));
    owner.value=chosen || (owners.length===1?owners[0]:'');
    dialog.showModal();
    plan();
  };
  window.refreshCollection=poll;
  window.addEventListener('focus',poll);
  void poll();
})();
