'use strict';
(() => {
  const pdfOnly = document.body.hasAttribute('data-files-only');
  const dialog = $('connections'), form = $('connectionsForm'), owner = $('connectionOwner');
  const query = $('connectionQuery'), rows = $('connectionRows'), note = $('connectionNote');
  const index = $('indexConnections'), status = $('indexStatus');
  const coverage = $('connectionStatus'), importFiles = $('openProfileImport');
  let sequence = 0, timer, page = 1, saving = false, indexing = false, paused = false;
  let membershipChanged = false;
  index.onclick = async () => {
    if (indexing) {
      paused = true;
      index.disabled = true;
      status.textContent = 'Pausing after this batch…';
      return;
    }
    if (saving) return;
    indexing = true;
    paused = false;
    index.textContent = 'Pause indexing';
    status.textContent = 'Checking saved profiles across all lists…';
    for (const id of ['connectionImport','profileBatch','queueOpen','queueCollect','connectionRows','removeList']) $(id).inert = true;
    try {
      while (!paused) {
        const data = await api('/api/connections/index', 'POST');
        if (data.complete) {
          status.textContent = 'All lists · ' + data.indexed + ' indexed locally · ' + (data.duplicates ? data.duplicates + ' exact duplicates · ' : '') + data.missing + ' still need profile text.';
          return;
        }
        status.textContent = data.pending_pdfs ? 'Checking local PDFs · ' + data.pending_pdfs + ' remaining' :
          'All lists · Indexed ' + data.indexed + ' of ' + data.total + ' locally…';
      }
      status.textContent = 'Paused. Choose Index saved profiles to resume.';
    } catch (e) {
      status.textContent = e.message;
    } finally {
      indexing = false;
      index.textContent = 'Index saved profiles';
      index.disabled = false;
      for (const id of ['connectionImport','profileBatch','queueOpen','queueCollect','connectionRows','removeList']) $(id).inert = false;
    }
  };

  function render(person) {
    const row = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = person.name;
    const details = document.createElement('div');
    details.append(title);
    for (const role of person.roles) {
      const line = document.createElement('div');
      line.textContent = [role.title, role.company].filter(Boolean).join(' · ');
      details.append(line);
    }
    const via = document.createElement('small');
    via.textContent = 'Connected to ' + person.via.map(v => v.owner + (v.date ? ' (' + v.date + ')' : '')).join(' · ');
    details.append(via);
    if (person.pdf_reason) {
      const reason = document.createElement('small');
      reason.className = 'pdfReason';
      reason.textContent = person.pdf_reason;
      details.append(reason);
    }
    const link = document.createElement('a');
    link.textContent = 'Open profile ↗';
    link.href = person.url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.setAttribute('aria-label', 'Open LinkedIn profile for ' + person.name);
    const edit = document.createElement('button');
    edit.className = 'linkButton';
    edit.textContent = person.saved ? 'Review text' : 'Add text';
    edit.onclick = () => window.localProfiles.edit(person, () => show(page));
    const actions = document.createElement('div');
    actions.className = 'profileActions';
    actions.append(link);
    if (person.saved || !pdfOnly) actions.append(edit);
    row.append(details, actions);
    return row;
  }

  async function show(requested = 1, selected = owner.value) {
    clearTimeout(timer);
    const id = ++sequence;
    try {
      const result = await api('/api/connections/search', 'POST', {
        query:query.value, owner:selected, page:requested, needs_pdf:coverage.value==='needs'
      });
      if (id !== sequence) return;
      if (selected && !result.owners.includes(selected)) return show(1, '');
      page = result.page;
      owner.replaceChildren(new Option('Everyone', ''), ...result.owners.map(name => new Option(name, name)));
      owner.value = selected;
      $('knownOwners').replaceChildren(...result.owners.map(name => new Option(name, name)));
      $('pdfChecklist').hidden = !result.total || coverage.value!=='needs';
      $('downloadNeedsPdf').disabled = !result.matched;
      importFiles.disabled = $('queueOpen').disabled = $('queueCollect').disabled = !result.total;
      if (!indexing) {
        index.disabled = !result.total;
        status.textContent = result.total ? 'Index saved text across all lists locally. Searches also index new or changed profiles automatically.' : '';
      }
      $('queueCollect').onclick = () => window.connectionQueue(result.owners,owner.value,()=>show(page),true);
      $('queueHint').hidden = !!result.total;
      $('removedCsv').hidden = !result.removed;
      $('removedCsv').textContent = 'Download removed connections CSV (' + result.removed + ')';
      $('queueOpen').onclick = () => window.connectionQueue(result.owners,owner.value,()=>show(page));
      $('profileBatch').hidden = pdfOnly || !result.total;
      $('connectionFilters').hidden = !result.total;
      $('removeList').hidden = !selected;
      $('connectionCount').textContent = result.total
        ? result.matched.toLocaleString() + ' of ' + result.total.toLocaleString() + ' profiles'
        : 'No connections imported yet';
      if (!result.total) $('connectionImport').open = true;
      rows.replaceChildren(...result.people.map(render));
      if (!result.matched && result.total) rows.textContent = coverage.value==='needs'
        ? 'No profiles need a PDF with these filters.' : 'No matches. Try another name, title or company.';
      rows.scrollTop = 0;
      $('connectionPages').hidden = result.pages <= 1;
      $('connectionPage').textContent = 'Page ' + page + ' of ' + result.pages;
      $('connectionPrevious').disabled = page === 1;
      $('connectionNext').disabled = page === result.pages;
    } catch (e) {
      if (id === sequence) note.textContent = e.message;
    }
  }

  function ownersForFiles() {
    const files = Array.from($('listFile').files), multiple = files.length > 1;
    $('listOwner').disabled = multiple;
    $('listOwner').parentElement.hidden = multiple;
    $('fileOwners').hidden = !multiple;
    $('fileOwners').replaceChildren();
    if (!multiple) return;
    files.forEach((file, i) => {
      const label = document.createElement('label'), input = document.createElement('input');
      label.textContent = (i+1) + '. ' + file.name;
      input.placeholder = 'Team member';
      input.required = true;
      input.maxLength = 100;
      input.setAttribute('list','knownOwners');
      label.append(input);
      $('fileOwners').append(label);
    });
  }
  $('listFile').onchange = ownersForFiles;

  async function changeList(remove) {
    if (saving) return;
    const name = owner.value;
    if (remove && (!name || !confirm('Remove the entire list for ' + name +
        '? People in other lists will stay.'))) return;
    saving = true;
    membershipChanged = true;
    $('importList').disabled = $('removeList').disabled = true;
    note.textContent = remove ? 'Removing list…' : 'Reading connections…';
    try {
      if (remove) {
        const data = new FormData();
        data.set('owner', name);
        await api('/api/connections/remove', 'POST', data);
        note.textContent = 'Removed the list for ' + name + '.';
      } else {
        const files = Array.from($('listFile').files);
        const names = files.length===1 ? [$('listOwner')] : [...$('fileOwners').querySelectorAll('input')];
        const labels = names.map(input => input.value.trim().replace(/\s+/g,' '));
        if (labels.some(x=>!x) || new Set(labels.map(x=>x.normalize('NFKC').toLowerCase())).size!==labels.length)
          throw Error('Enter a distinct team member for each list.');
        const outcomes = [];
        let failed = false;
        form.inert = true;
        for (const [i,file] of files.entries()) {
          note.textContent = 'Importing list ' + (i+1) + ' of ' + files.length;
          const data = new FormData();
          data.append('owner',labels[i]);
          data.append('file',file);
          try {
            const info = await api('/api/connections/import','POST',data);
            outcomes.push(info.owner + ' · ' + info.added + ' new · ' + info.matched +
              ' already saved · ' + (info.excluded ? info.excluded + ' previously removed · ' : '') + info.duplicates + ' repeated in file · ' + info.skipped + ' skipped' +
              (info.skipped ? ' (check names, links and column counts)' : ''));
          } catch (e) {
            failed = true;
            outcomes.push(labels[i] + ' · ' + e.message);
          }
        }
        note.textContent = outcomes.join('\n');
        if (!failed) {
          form.reset();
          ownersForFiles();
          $('connectionImport').open = false;
        }
      }
      coverage.value = query.value = '';
      await show(1, '');
    } catch (e) {
      note.textContent = e.message;
    } finally {
      form.inert = false;
      saving = false;
      $('importList').disabled = $('removeList').disabled = false;
    }
  }

  importFiles.onclick = () => {
    if (pdfOnly) return window.openConnectionPdfs({
      owner:owner.value, query:query.value, needs_pdf:coverage.value==='needs'
    });
    $('profileBatch').open = true;
    $('profileBatch').scrollIntoView({block:'nearest'});
    $('profileFiles').click();
  };
  coverage.onchange = () => show();
  $('downloadNeedsPdf').onclick = async () => {
    try {
      const response = await fetch('/api/connections/needs-pdf.csv', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({owner:owner.value,query:query.value})
      });
      if (!response.ok) throw Error('Could not download the checklist.');
      const link = document.createElement('a');
      link.href = URL.createObjectURL(await response.blob());
      link.download = 'connections-needing-pdfs.csv';
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    } catch (e) { note.textContent = e.message; }
  };
  $('saveProfileFiles').onclick = () => window.localProfiles.files(() => show(page));
  window.showMissingPdfs = name => {
    query.value = '';
    coverage.value = 'needs';
    if (!dialog.open) dialog.showModal();
    return show(1, name);
  };
  window.refreshConnections = () => { if (dialog.open) return show(page); };
  $('goConnections').onclick = () => {
    dialog.showModal();
    show(page);
  };
  $('closeConnections').onclick = () => dialog.close();
  dialog.onclose = () => {
    paused = true;
    if (membershipChanged && document.body.dataset.view === 'results') refresh().catch(e=>message(e.message,true));
    membershipChanged = false;
  };
  form.onsubmit = e => { e.preventDefault(); changeList(false); };
  $('removeList').onclick = () => changeList(true);
  query.oninput = () => {
    ++sequence;
    clearTimeout(timer);
    timer = setTimeout(() => show(), 200);
  };
  owner.onchange = () => show();
  $('connectionPrevious').onclick = () => show(page - 1);
  $('connectionNext').onclick = () => show(page + 1);
})();
