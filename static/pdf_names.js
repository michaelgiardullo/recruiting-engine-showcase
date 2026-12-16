'use strict';
// A clipboard suggestion for Save As. Stored PDF names and identity checks are separate.
const pdfNames = (() => {
  function stem(name) {
    const words = String(name || '').normalize('NFKC').toLowerCase()
      .replace(/[^\p{L}\p{M}\p{N}]+/gu, '_').replace(/^_+|_+$/g, '');
    // Leave room for the date, a duplicate suffix and the extension on a Mac.
    const encoder = new TextEncoder();
    let shortened = '', bytes = 0;
    for (const ch of words) {
      bytes += encoder.encode(ch.normalize('NFD')).length;
      if (bytes > 210) break;
      shortened += ch;
    }
    return shortened.replace(/_+$/, '') || 'candidate';
  }

  function forJob(records, links) {
    const names = new Map(), counts = new Map();
    function allocate(key, name) {
      if (!key || names.has(key)) return;
      const base = stem(name);
      const n = (counts.get(base) || 0) + 1;
      counts.set(base, n);
      names.set(key, n === 1 ? base : base + '-' + n);
    }
    // Always use saved order before sorting or filtering the visible list.
    for (const r of records) allocate(r.candidate.profile_url || r.id, r.candidate.name);
    for (const link of links) if (link.name) allocate(link.url, link.name);
    return names;
  }

  function filename(base, now = new Date()) {
    const two = n => String(n).padStart(2, '0');
    return [now.getFullYear(), two(now.getMonth() + 1), two(now.getDate()), base].join('-') + '.pdf';
  }

  let last = null;
  function bind(group, base) {
    const copy = group.querySelector('.copyFilename');
    const link = group.querySelector('.openProfile');
    const feedback = group.querySelector('.copyFeedback');
    const preview = () => {
      const name = filename(base);
      copy.title = 'Copy ' + name;
      if (link) link.title = 'Copy ' + name + ' and open profile in a new tab';
    };
    function clear() {
      feedback.replaceChildren();
      copy.textContent = 'Copy filename';
      group.closest('.candidate, .publicLead')?.classList.remove('lastCopy');
    }
    async function write() {
      // Invoke writeText in this click before the native link can move focus.
      const name = filename(base);
      last?.clear();
      const action = {clear};
      last = action;
      try {
        await navigator.clipboard.writeText(name);
        if (last !== action || !group.isConnected) return;
        group.closest('.candidate, .publicLead')?.classList.add('lastCopy');
        copy.textContent = '✓ Copied';
        feedback.textContent = name;
        feedback.classList.add('visuallyHidden');
      } catch {
        if (last !== action || !group.isConnected) return;
        feedback.classList.remove('visuallyHidden');
        const input = document.createElement('input');
        input.readOnly = true;
        input.value = name;
        input.setAttribute('aria-label', 'PDF filename');
        input.onfocus = () => input.select();
        feedback.replaceChildren('Clipboard unavailable. Copy this filename manually.', input);
        input.focus({preventScroll:true});
        input.select();
      }
    }
    preview();
    for (const control of [copy, link].filter(Boolean)) {
      control.addEventListener('focus', preview);
      control.addEventListener('mouseenter', preview);
      control.addEventListener('click', write);
    }
  }
  return {forJob, filename, bind};
})();
