'use strict';
// Use the same server viewer and download endpoints as a single manual export.
// Keep the run in this tab so closing it never starts another profile.
(() => {
  const start = $('downloadOutstanding'), stop = $('stopOutstanding');
  const html = $('saveOutstandingHtml');
  const status = $('outstandingStatus');
  let pending = [], jobId = '', stopping = false, wake = null;

  window.updatePdfBatchControls = () => {
    html.textContent = 'Save all outstanding HTML profiles (' + pending.length + ')';
    html.disabled = start.disabled = busy || !pending.length;
    start.textContent = 'Download all outstanding PDFs (' + pending.length + ')';
  };

  window.updateOutstandingPdfs = view => {
    if (jobId !== current.id) status.textContent = '';
    jobId = current.id;
    $('pdfBatch').hidden = document.body.hasAttribute('data-files-only') || !current.approved || current.provider !== 'chatgpt';
    pending = view.filter(r => !r.has_pdf && !window.downloadedPdfStatusForCandidate?.(r.id)
      && /^https:\/\/(?:[\w-]+\.)*linkedin\.com\/in\/[^/?#]+(?:\/[a-z]{2}(?:-[a-z]{2})?)?\/?(?:[?#].*)?$/i.test(r.candidate.profile_url));
    window.updatePdfBatchControls();
  };

  window.profileCollection = {
    count: () => pending.length,
    start: useHtml => batchSave(useHtml),
    pause: () => stop.click()
  };

  stop.onclick = () => {
    stopping = true;
    stop.disabled = true;
    status.textContent = 'Stopping downloads. Any save in progress will finish.';
    wake?.();
  };

  function pause(next) {
    const ms = 5000 + Math.floor(Math.random() * 5001);
    status.textContent = next + ' in ' + (ms / 1000).toFixed(1) + ' seconds…';
    return new Promise(resolve => {
      const timer = setTimeout(resolve, ms);
      wake = () => { clearTimeout(timer); resolve(); };
    }).finally(() => { wake = null; });
  }

  start.onclick = () => batchSave(false);
  html.onclick = () => batchSave(true);
  const batchSave = useHtml => run(async () => {
    if (document.body.hasAttribute('data-files-only')) return;
    const action = useHtml ? 'Saving profile text' : 'Saving PDF';
    if (!current?.approved || current.id !== jobId || current.provider !== 'chatgpt'
        || $('remoteDialog').open) return;
    const jid = current.id, base = '/api/jobs/' + encodeURIComponent(jid) + '/browser/';
    const unavailable = [], details = [];
    let saved = 0, progress = '', session = '', failure = '';
    stopping = false;
    stop.hidden = stop.disabled = false;
    $('filter').disabled = $('sort').disabled = true;
    $('downloadToast').hidden = true;
    // Keep the analysis selection intact and prevent concurrent analysis.
    $('downloadQueue').inert = true;
    status.textContent = 'Checking saved profiles…';
    try {
      await window.refreshDownloadedPdfs();
      // Rendering each new history snapshot recomputes pending. Freeze this run's order.
      const batch = pending.slice();
      for (const [index, row] of batch.entries()) {
        if (stopping || current?.id !== jid) break;
        if (window.downloadedPdfStatusForCandidate(row.id)) continue;
        progress = (index + 1) + ' / ' + batch.length + ' · ' + row.candidate.name;
        window.recruiter?.progress('Collecting '+progress+'…');
        if (index) await pause(progress + ' · Opening profile');
        if (stopping || current?.id !== jid) break;
        status.textContent = progress + ' · Opening profile…';
        let result;
        const opened = await api(base + 'open', 'POST', {candidate_id:row.id});
        session = opened.session;
        if (!session) throw Error('Server browser did not return a session.');
        if (stopping) break;
        await pause(progress + ' · ' + action);
        if (stopping || current?.id !== jid) break;
        status.textContent = progress + ' · ' + action + '…';
        result = await api(base + (useHtml ? 'page' : 'download'), 'POST',
          {session, outstanding_candidate_id:row.id});
        if (result.status === 'unavailable') {
          unavailable.push(row.candidate.name + (result.reason ? ' (' + result.reason + ')' : ''));
          if (session) await api(base + 'close', 'POST', {session});
          session = '';
          continue;
        }
        if (!['downloaded','already_saved'].includes(result.status) || result.candidate_id !== row.id)
          throw Error('Unexpected save response. Check Stage 4.');
        session = ''; // The save endpoint owns closing after durable storage.
        if (!Array.isArray(result.items) || !result.items.some(item =>
          item.candidate_id === row.id && (!result.filename || item.filename === result.filename)))
          throw Error('Save not confirmed in Stage 4. Refresh downloads before retrying.');
        window.applyDownloadedSnapshot(jid, result.items);
        window.highlightDownloadedCandidate(row.id);
        if (result.status === 'downloaded') saved++;
        if (result.details) details.push(row.candidate.name);
        if (result.closed === false) throw Error('Saved but could not close the server tab.');
      }
    } catch (error) {
      failure = progress + ' · ' + error.message + ' Check the app browser before retrying.';
    } finally {
      if (session) {
        try { await api(base + 'close', 'POST', {session}); }
        catch { failure ||= 'Could not confirm the server tab closed.'; }
      }
      $('filter').disabled = $('sort').disabled = false;
      $('downloadQueue').inert = false;
      stop.hidden = true;
      const summary = (stopping || failure ? 'Stopped' : 'Finished') + ' · ' + saved +
        ' saved · ' + pending.length + ' outstanding · No analysis.' +
        (unavailable.length ? (useHtml ? ' Skipped ' : ' Save to PDF unavailable for ') + unavailable.join(', ') + '.' : '') +
        (details.length ? ' Separate detail pages were excluded for ' + details.join(', ') + '.' : '');
      status.textContent = summary + (failure ? ' ' + failure : '');
      if (failure) message(status.textContent, true);
      window.recruiter?.collected({saved, stopping, unavailable, details, failure});
    }
  });
})();
