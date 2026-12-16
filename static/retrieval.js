'use strict';
(() => {
  const modal = $('localResults'), editor = $('profileEditor'), status = $('localStatus');
  const list = $('localRows'), consent = $('localConsent'), limit = $('localLimit'), external = $('localExternal');
  let running = false, paused = false, items = [], showReport;
  const endpoint = () => '/api/jobs/' + encodeURIComponent(current.id) + '/saved/';
  const chosen = () => [...list.querySelectorAll('input:checked:not(:disabled)')];

  function selection() {
    const count = chosen().length;
    $('selectLocal').textContent = count && count === list.querySelectorAll('input:not(:disabled)').length
      ? 'Clear selection' : 'Select all';
    $('analyzeLocal').textContent = count ? 'Analyze ' + count + (count===1?' profile':' profiles') : 'Analyze selected';
    $('analyzeLocal').disabled = running || !consent.checked || !count;
  }
  function loading(value) {
    running = value;
    $('localFilters').inert = value;
    $('localMatches').inert = value;
    $('pauseLocal').hidden = !value;
    $('pauseLocal').textContent = 'Pause';
    $('closeLocal').disabled = value;
    selection();
  }
  function pause() {
    paused = true;
    $('pauseLocal').textContent = 'Pausing…';
  }
  function render(result) {
    items = result.items;
    const requirements = new Map(current.role.criteria.map(c=>[c.id, c.requirement]));
    status.textContent = result.total
      ? 'Showing ' + items.length + ' of ' + result.total + ' available profiles.'
      : 'No additional profiles with saved text. Add files under Connections or use saved pages from another search.';
    if (result.duplicates) status.textContent += ' Skipped ' + result.duplicates + ' exact vector matches.';
    if (result.missing) status.textContent += ' ' + result.missing + (result.missing===1?' team connection still needs':' team connections still need') + ' profile text. Choose Save profile PDFs in Connections.';
    if (result.unverified) status.textContent += ' ' + result.unverified + ' PDFs need a file or identity check.';
    $('localMatches').hidden = !items.length;
    list.innerHTML = items.map((item,i) => {
      const mentions = item.mentions.map(m=>esc(m.section)+' ('+esc(m.terms.join(', '))+')').join(' · ');
      const passages = item.evidence.map(group => '<b>' + esc(group.section) + ' · ' +
        esc(group.criteria.map(id => requirements.get(id)).join(' · ')) + '</b><blockquote>' +
        esc(group.passage) + '</blockquote>').join('');
      return '<div class="localHit"><div class="line"><label class="localCheck"><input type="checkbox" value="'+i+'">' +
        esc(item.name) + '</label><a target="_blank" rel="noopener noreferrer" href="'+esc(item.url)+'">Open profile ↗</a></div>' +
        '<small>' + esc([item.direct && item.acquired==='public'?'Connection · Public source':item.source==='public'?'Saved public':item.source==='connection'?'Connection':'Saved profile',item.origin,item.date,...item.owners].filter(Boolean).join(' · ')) + '</small>' +
        '<div class="roleMentions">'+(mentions?'Role wording in '+mentions:'No exact role wording found')+'</div>'+
        '<details><summary>View matching passages</summary>' + passages + '</details></div>';
    }).join('');
    list.scrollTop = 0;
  }
  async function search() {
    if (running || !limit.reportValidity() || !external.reportValidity()) return;
    const limits = {connections:Number(limit.value),public:Number(external.value)};
    paused = false;
    consent.checked = false;
    $('localMatches').hidden = true;
    list.replaceChildren();
    loading(true);
    status.textContent = 'Checking the local index. New profiles are indexed once…';
    try {
      while (!paused) {
        const result = await api(endpoint()+'search','POST',{
          limits
        });
        if (result.complete) return render(result);
        status.textContent = result.pending_pdfs ? 'Reading local PDFs · ' + result.pending_pdfs + ' remaining' : 'Indexed ' + result.indexed + ' of ' + result.total + ' profiles locally…';
      }
      status.textContent = 'Paused. Search again to resume indexing.';
    } catch(e) {
      status.textContent = e.message;
    } finally {
      loading(false);
    }
  }
  async function analyze() {
    if (running || !consent.checked || !chosen().length) return;
    const inputs = chosen();
    paused = false;
    loading(true);
    let done = 0, error = '';
    try {
      const needed = (current.source_stats?.internal_count || 0) + inputs.length;
      if (needed > Number($('internalLimit').value)) {
        $('internalLimit').value = needed;
        await saveLimits();
      }
      for (const input of inputs) {
        if (paused) break;
        const {key,token,name} = items[Number(input.value)];
        status.textContent = 'Reviewing ' + (done+1) + ' of ' + inputs.length + ' · ' + name;
        const response = await api(endpoint()+'analyze','POST',{key,token,authorized:true});
        input.checked = false;
        input.disabled = true;
        input.parentNode.append(response.status === 'analyzed' ? ' · Reviewed' : ' · Already saved');
        done++;
      }
    } catch(e) {
      error = e.message;
    }
    try {
      if (done) await loadJob(current.id);
      if (error || paused) {
        status.textContent = done + ' of ' + inputs.length + ' saved. ' + (error || 'Paused.');
        modal.scrollTop = 0;
      } else {
        modal.close();
        showReport();
      }
    } catch(e) {
      status.textContent = 'Reopen the saved job to view completed reviews. ' + e.message;
    } finally {
      consent.checked = false;
      loading(false);
    }
  }
  $('repeatLocal').onclick = search;
  $('pauseLocal').onclick = pause;
  $('closeLocal').onclick = () => modal.close();
  modal.oncancel = e => { if (running) { e.preventDefault(); pause(); } };
  list.onchange = consent.onchange = selection;
  $('analyzeLocal').onclick = analyze;
  $('selectLocal').onclick = () => {
    const inputs = [...list.querySelectorAll('input:not(:disabled)')];
    const value = chosen().length < inputs.length;
    inputs.forEach(input => input.checked = value);
    selection();
  };
  async function open(callback,limits) {
    showReport = callback;
    $('localRole').textContent = current.role.title;
    $('localReviewMode').textContent = window.searchDetails.reviewMode(current);
    limit.value = limits?.connections ?? 50;
    external.value = limits?.public ?? 50;
    const closed = new Promise(resolve=>modal.addEventListener('close',resolve,{once:true}));
    modal.showModal();
    await search();
    await closed;
  }

  async function preview(file) {
    const data = new FormData();
    data.append('file',file);
    return api('/api/connections/preview','POST',data);
  }
  async function files(refresh) {
    const selected = Array.from($('profileFiles').files), note = $('batchNote');
    if (!selected.length) { note.textContent = 'Choose saved profile files first.'; return; }
    const errors = [];
    const upgrade = $('upgradePartial').checked;
    $('upgradePartial').disabled = $('openProfileImport').disabled = true;
    $('saveProfileFiles').disabled = $('profileFiles').disabled = true;
    $('batchErrors').replaceChildren();
    let saved = 0, unchanged = 0;
    try {
      for (const [i,file] of selected.entries()) {
        note.textContent = 'Reading ' + (i+1) + ' of ' + selected.length + '…';
        try {
          const data = await preview(file);
          if (!data.profile_url) throw Error('No profile URL. Use Add text next to the correct person.');
          const result = await api('/api/connections/attach','POST',{
            url:data.profile_url,text:data.text,confirmed:true,
            upgrade_incomplete:upgrade && /\.pdf$/i.test(file.name)
          });
          if (result.status === 'saved') saved++; else unchanged++;
        } catch(e) {
          errors.push(file.name + ' — ' + e.message);
        }
      }
      note.textContent = saved + ' saved · ' + unchanged + ' unchanged · ' + errors.length + ' need review';
      $('batchErrors').textContent = errors.join('\n');
      $('profileFiles').value = '';
      await refresh();
    } finally {
      $('upgradePartial').checked = false;
      $('upgradePartial').disabled = $('openProfileImport').disabled = false;
      $('saveProfileFiles').disabled = $('profileFiles').disabled = false;
    }
  }
  const body = $('attachedText'), confirm = $('confirmText'), file = $('profileFile');
  let editing = 0;
  editor.onclose = () => { ++editing; body.value=''; file.value=''; };
  $('cancelText').onclick = () => editor.close();
  async function edit(person,refresh) {
    const seq = ++editing;
    const note = $('attachError'), save = $('saveText');
    const retest = $('retestProfile');
    let previousDigest;
    retest.hidden = true;
    retest.disabled = false;
    const fields = new FormData();
    fields.set('url',person.url);
    $('editName').textContent = person.name;
    file.value = note.textContent = body.value = '';
    confirm.checked = false;
    file.disabled = body.disabled = save.disabled = confirm.disabled = true;
    editor.showModal();
    try {
      const data = await api('/api/connections/text','POST',fields);
      if (seq !== editing) return;
      body.value = data.text;
      previousDigest = data.digest;
      retest.hidden = document.body.hasAttribute('data-files-only') || !data.text || !person.capture_owner;
    } catch(e) {
      note.textContent = e.message;
      return;
    }
    file.disabled = body.disabled = confirm.disabled = false;
    confirm.onchange = () => { save.disabled = !confirm.checked || !body.value.trim(); };
    body.oninput = () => { confirm.checked = false; confirm.onchange(); };
    retest.onclick = async () => {
      const question = 'Read only ' + person.name + ' in the app browser? This reloads the editor. ' +
        'Your saved text stays in place until you save. LinkedIn may restrict automated collection. Continue only with permission.';
      if (retest.disabled || !window.confirm(question)) return;
      retest.disabled = file.disabled = body.disabled = confirm.disabled = save.disabled = true;
      confirm.checked = false;
      note.textContent = 'Waiting 5–10 seconds, then checking the end of the profile…';
      try {
        const result = await api('/api/connections/collection/capture','POST',{
          owner:person.capture_owner, name:person.name, url:person.url, confirmed:true, preview_only:true
        });
        if (seq !== editing) return;
        if (result.status !== 'preview' || !result.text) throw Error('Could not load a new preview.');
        body.value = result.text;
        body.scrollTop = 0;
        file.value = '';
        note.textContent = 'Review this preview before saving. ' + window.profileCoverage(result.text,result.details,result.totals);
      } catch(e) {
        if (seq === editing) note.textContent = e.message;
      } finally {
        if (seq === editing) retest.disabled = file.disabled = body.disabled = confirm.disabled = false;
      }
    };
    file.onchange = async () => {
      if (!file.files.length) return;
      note.textContent = '';
      body.value = '';
      body.oninput();
      retest.disabled = file.disabled = body.disabled = confirm.disabled = true;
      try {
        const result = await preview(file.files[0]);
        if (seq !== editing) return;
        if (result.profile_url && decodeURIComponent(result.profile_url).toLowerCase() !== decodeURIComponent(person.url).toLowerCase())
          throw Error('This file identifies a different person.');
        body.value = result.text;
      } catch(e) {
        if (seq === editing) note.textContent = e.message;
      } finally {
        if (seq === editing) retest.disabled = file.disabled = body.disabled = confirm.disabled = false;
      }
    };
    save.onclick = async () => {
      if (!confirm.checked) return;
      retest.disabled = save.disabled = true;
      try {
        await api('/api/connections/attach','POST',{url:person.url,text:body.value,confirmed:true,replace:true,previous_digest:previousDigest});
        if (seq === editing) editor.close();
        await refresh();
      } catch(e) {
        if (seq === editing) { note.textContent = e.message; retest.disabled = save.disabled = false; }
      }
    };
  }
  window.localProfiles = {open,edit,files};
})();
