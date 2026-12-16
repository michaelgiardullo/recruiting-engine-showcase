'use strict';
/* Server-hosted browser: visitors control only the screenshot in this dialog. */
(() => {
  const el=id=>document.getElementById(id);
  const dlg=el('remoteDialog'), shot=el('remoteScreen'), note=el('remoteStatus');
  const input=el('remoteType'), proceed=el('remoteContinue');
  let accountChanged=false;
  function showSession(visible){
    dlg.querySelector('.remoteControls').hidden=!visible;
    shot.parentElement.hidden=!visible;
    el('remoteHelp').hidden=!visible;
  }
  function profileState(state){
    const ready=state==='connected';
    accountChanged ||= !ready;
    el('remoteSave').disabled=!ready;
    el('remoteSave').hidden=!ready;
    el('remoteFilename').parentElement.hidden=!ready;
    el('remoteProfile').hidden=!ready;
    proceed.hidden=ready;
    if(ready)status('Check the profile before saving. Save PDF adds the original to the search database without analysis.');
    else if(state==='verification')status('Finish LinkedIn verification below, then choose Continue to candidate.');
    else if(state==='unknown')status('LinkedIn sign-in could not be confirmed. Check the page below, then choose Continue to candidate.',true);
    else status('Sign in to LinkedIn below, then choose Continue to candidate.');
  }
  let session='', job='', accountView=false, busy=false, poll=null;
  let connectionSaved=null;
  let actionChain=Promise.resolve(),queuedActions=0,typingBuffer='',typingTimer=null;
  let screenshotBusy=false, pictureURL='', screenshotFailures=0, sceneVersion=0;
  function status(s,error=false){note.textContent=s;note.className=error?'error':'muted';}
  const base = () => accountView ? '/api/linkedin/browser/' : job ? '/api/jobs/'+encodeURIComponent(job)+'/browser/' : '/api/connections/browser/';
  async function request(path, body) {
    const r=await fetch(base()+path,{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    let data;
    try {data=await r.json();} catch {data={};}
    if(!r.ok)throw Error(data.detail || 'Server browser request failed ('+r.status+')');
    return data;
  }
  function screenshotURL() {
    return base()+'screenshot?session='+
      encodeURIComponent(session)+'&v='+Date.now();
  }
  function clearPicture() {
    shot.hidden=true;
    shot.removeAttribute('src');
    if(pictureURL)URL.revokeObjectURL(pictureURL);
    pictureURL='';screenshotFailures=0;
  }
  function stopPoll(){if(poll)clearInterval(poll);poll=null;}
  function resume(){
    stopPoll();
    if(session)poll=setInterval(()=>{if(!busy&&dlg.open)void refreshShot();},3000);
  }
  async function refreshShot(force=false) {
    // One HTTP screenshot request at a time: never cancel an image already visible.
    // On persistent server capture errors, stop polling rather than flooding logs.
    if(screenshotFailures>=3&&!force)return;
    if(!session||busy||!dlg.open||screenshotBusy||queuedActions||typingBuffer)return;
    screenshotBusy=true;
    const sid=session, version=sceneVersion;
    try {
      const response=await fetch(screenshotURL(),{cache:'no-store'});
      if(!response.ok){
        let detail='';
        try {detail=(await response.json()).detail || '';} catch {}
        throw Error(detail || 'HTTP '+response.status);
      }
      const contentType=response.headers.get('content-type')||'';
      if(!contentType.startsWith('image/jpeg'))throw Error('The server did not return a JPEG screenshot.');
      const blob=await response.blob();
      const next=URL.createObjectURL(blob);
      try {
        // Decode before replacing the last good image. This prevents a blank viewer.
        await new Promise((resolve,reject)=>{
          const picture=new Image();
          picture.onload=resolve;
          picture.onerror=()=>reject(Error('Could not decode screenshot.'));
          picture.src=next;
        });
        if(session!==sid||!dlg.open||version!==sceneVersion){
          URL.revokeObjectURL(next);
          return;
        }
        const previous=pictureURL;
        pictureURL=next;
        shot.src=next;
        shot.hidden=false;
        if(previous)URL.revokeObjectURL(previous);
        if(screenshotFailures)status('Screenshot restored. Click or scroll the LinkedIn page.');
        screenshotFailures=0;
      } catch(err){URL.revokeObjectURL(next);throw err;}
    } catch(err) {
      if(session!==sid||!dlg.open)return;
      screenshotFailures++;
      // Keep the last successful screenshot and provide a meaningful diagnostic.
      if(screenshotFailures===1||screenshotFailures>=3){
        status('Screenshot refresh failed: '+err.message+
          (screenshotFailures>=3?' Automatic retries paused. Click Refresh screenshot to retry.':
            ' Retrying briefly…'),true);
      }
    } finally {screenshotBusy=false;}
  }
  // Queue actions rather than dropping keystrokes while the previous HTTP
  // request is still executing on the server browser.
  function enqueue(action,args={}){
    if(!session||busy)return Promise.resolve();
    const sid=session;
    queuedActions++;sceneVersion++;
    actionChain=actionChain.catch(()=>{}).then(async()=>{
      if(session!==sid||!dlg.open)return;
      const result=await request('interact',{session:sid,action,...args});
      const focus=result.focus||{};
      const host=(result.host||'').toLowerCase();
      if(session!==sid||!dlg.open)return;
      if(job && result.account_state){
        profileState(result.account_state);
      }else if(action==='switch-tab'){
        status('Now viewing '+(result.active_tab==='popup'?'Google sign-in popup':'LinkedIn tab')+
          (host?' ('+host+')':'')+'.');
      }else if(result.active_tab==='popup'){
        status('Google sign-in popup is open'+(host?' ('+host+')':'')+
          '. This is the active server-browser window. Complete sign-in here.');
      }else if(action==='click'||action==='focus-email'||action==='focus-password'){
        if(focus.tag==='input'||focus.tag==='textarea'){
          const description=focus.type==='password'?'password':(focus.label||focus.type||'text');
          status('Remote '+description+' field focused. Type directly into the screenshot.');
        }else if(action==='click'){
          status('Click delivered. The remote page is updating.');
        }
      }else if(action==='login'){
        status('LinkedIn sign-in opened. Click email or use Focus email.');
      }else if(action==='profile'){
        status('Returned to candidate. Review the profile before saving.');
      }
    }).catch(e=>{
      if(session===sid)status('Remote action failed: '+e.message,true);
    }).finally(()=>{
      queuedActions--;
      if(!queuedActions&&!busy&&session===sid)void refreshShot(true);
    });
    return actionChain;
  }
  function flushTyped(){
    if(typingTimer)clearTimeout(typingTimer);
    typingTimer=null;
    if(!typingBuffer)return actionChain;
    const value=typingBuffer;typingBuffer='';
    return enqueue('type',{text:value});
  }
  function bufferText(value){
    if(!value||!session||busy)return;
    if(value.length>2000){status('Pasted text exceeds 2000 characters.',true);return;}
    if(typingBuffer.length+value.length>2000)flushTyped();
    typingBuffer+=value;
    if(typingTimer)clearTimeout(typingTimer);
    typingTimer=setTimeout(flushTyped,65);
  }
  function act(action,args={}){flushTyped();return enqueue(action,args);}

  window.openLinkedInAccount=target=>openViewer('',target,true);
  window.openConnectionViewer=target=>openViewer('',target);
  window.openServerProfile=async candidateId=>{
    if(!current||current.provider!=='chatgpt')throw Error('Choose an approved ChatGPT job.');
    return openViewer(current.id,{candidate_id:candidateId});
  };
  window.openConnectionPdf=(jid,url,saved)=>openViewer(jid,{url},false,saved);
  async function openViewer(jobId,target,account=false,saved=null){
    if(dlg.open)throw Error('Close the current remote profile first.');
    job=jobId;
    connectionSaved=saved;
    el('remoteSave').disabled=true;
    accountView=account;
    accountChanged=false;
    proceed.hidden=true;
    showSession(false);
    el('remoteProfile').hidden=accountView;
    el('remoteClose').textContent=accountView?'Done':'Close candidate tab';
    dlg.setAttribute('aria-label',accountView?'LinkedIn account sign-in':'Server-side LinkedIn profile browser');
    el('remoteSave').hidden=el('remoteFilename').parentElement.hidden=true;
    el('remoteClose').disabled=true;
    el('remoteCandidate').textContent=accountView?'LinkedIn account':'Opening profile…';
    el('remoteConfirm').hidden=true;
    const toast=el('downloadToast');
    if(toast)toast.hidden=true;
    clearPicture();sceneVersion++;
    dlg.showModal();
    status('Opening the server-hosted LinkedIn browser…');
    try{
      const response=await request(connectionSaved?'connection':'open',target);
      if(!response.session)throw Error('The server did not open a browser tab.');
      session=response.session;
      showSession(true);
      el('remoteCandidate').textContent=response.candidate;
      el('remoteFilename').textContent=response.filename || '';
      el('remoteConfirm').hidden=true;
      if(job)profileState(response.account_state || 'connected');
      else status(accountView?'Use the pictured LinkedIn page to sign in and finish any verification. Choose Done to check the account.':
        'Check the signed-in account, then close this tab to return to collection.');
      void refreshShot();resume();
    }catch(e){
      el('remoteCandidate').textContent='Could not open tab';
      el('remoteClose').textContent='Close';
      status(e.message,true);
    }finally{el('remoteClose').disabled=false;}
  }
  proceed.onclick=async()=>{
    if(!session||busy||proceed.disabled)return;
    proceed.disabled=true;
    status('Checking LinkedIn sign-in…');
    try{await act('profile');}finally{proceed.disabled=false;}
  };
  el('remoteRefresh').onclick=()=>{void refreshShot(true);};
  // The remote page is an image, not a browser frame. Give the image
  // local keyboard focus and forward typing to the server's active input.
  shot.tabIndex=0;
  shot.addEventListener('click',e=>{
    if(!session||!shot.naturalWidth||!shot.naturalHeight)return;
    shot.focus({preventScroll:true});
    const box=shot.getBoundingClientRect();
    const x=Math.floor(shot.naturalWidth*(e.clientX-box.left)/box.width);
    const y=Math.floor(shot.naturalHeight*(e.clientY-box.top)/box.height);
    if(x<0||x>=shot.naturalWidth||y<0||y>=shot.naturalHeight)return;
    void act('click',{x,y});
  });
  const keys={Tab:'Tab',Enter:'Enter',Backspace:'Backspace',
    Delete:'Delete',Escape:'Escape',ArrowUp:'ArrowUp',ArrowDown:'ArrowDown',
    ArrowLeft:'ArrowLeft',ArrowRight:'ArrowRight',
    PageUp:'PageUp',PageDown:'PageDown',Home:'Home',End:'End'};
  shot.addEventListener('keydown',e=>{
    if(!session||busy||e.isComposing||e.key==='Process')return;
    if(e.key==='F8'||(e.ctrlKey&&e.shiftKey&&e.code==='KeyS'))return;
    if((e.ctrlKey||e.metaKey)&&e.code==='KeyA'){
      e.preventDefault();// The server runs Linux Chromium even when the visitor uses macOS Brave.
      void act('key',{key:'Control+A'});
      return;
    }
    if(e.metaKey||e.ctrlKey||e.altKey)return;
    if(keys[e.key]){
      e.preventDefault();
      void act('key',{key:e.key==='Tab'&&e.shiftKey?'Shift+Tab':keys[e.key]});
    }else if(e.key.length===1){
      e.preventDefault();bufferText(e.key);
    }
  });
  shot.addEventListener('paste',e=>{
    const pasted=e.clipboardData?.getData('text/plain')||'';
    if(pasted){e.preventDefault();bufferText(pasted);}
  });
  shot.addEventListener('compositionend',e=>{if(e.data)bufferText(e.data);});
  for(const [id,action] of [
    ['remoteLogin','login'],['remoteSwitchTab','switch-tab'],
    ['remoteProfile','profile'],
    ['remoteFocusEmail','focus-email'],['remoteFocusPassword','focus-password']
  ]){
    el(id).onclick=()=>{void act(action);shot.focus({preventScroll:true});};
  }
  shot.addEventListener('wheel',e=>{
    if(!session)return;
    e.preventDefault();
    void act('scroll',{delta:Math.max(-1400,Math.min(1400,Math.round(e.deltaY)))});
  },{passive:false});
  el('remoteDown').onclick=()=>act('scroll',{delta:600});
  el('remoteUp').onclick=()=>act('scroll',{delta:-600});
  el('remotePageDown').onclick=()=>act('key',{key:'PageDown'});
  el('remotePageUp').onclick=()=>act('key',{key:'PageUp'});
  el('remoteTypeSend').onclick=()=>{
    const value=input.value;input.value='';
    if(value)void act('type',{text:value});
  };
  input.addEventListener('keydown',e=>{
    if(e.key==='Enter'){e.preventDefault();el('remoteTypeSend').click();}
  });
  el('remoteKey').onchange=()=>{
    const key=el('remoteKey').value;el('remoteKey').value='';
    if(key)void act('key',{key});
  };
  async function done(result){
    // The backend already persisted the PDF and included its authoritative
    // SQLite history in this response. Never silently swallow a queue refresh
    // error, close the modal and claim a successful UI update.
    const savedJob=job;
    const notify=connectionSaved;
    if(notify){
      session='';stopPoll();sceneVersion++;clearPicture();
      if(dlg.open)dlg.close();
      notify(result);
      return;
    }
    let displayed=false,problem='';
    try{
      let entries=[];
      if(Array.isArray(result.items) &&
         typeof window.applyDownloadedSnapshot==='function'){
        entries=window.applyDownloadedSnapshot(savedJob,result.items);
      }else if(typeof window.refreshDownloadedPdfs==='function'){
        entries=await window.refreshDownloadedPdfs();
      }
      displayed=entries.some(item=>item.candidate_id===result.candidate_id &&
        (item.filename===result.filename || result.status==='already_saved'));
      if(!displayed)problem='The PDF was stored, but its Stage 4 entry is missing.';
      else window.highlightDownloadedCandidate?.(result.candidate_id);
    }catch(err){problem='The PDF was stored, but Stage 4 could not refresh: '+err.message;}
    session='';stopPoll();sceneVersion++;clearPicture();
    if(dlg.open)dlg.close();
    const summary=result.status==='already_saved'?'Already saved in this search.':displayed?
      'PDF stored in the search database · '+result.filename+
      ' ('+result.queue_count+' total). No analysis was performed.' :
      problem+' Click Refresh downloads in Stage 4; do not re-download the PDF.';
    if(typeof message==='function')message(summary,!displayed);
    const toast=el('downloadToast');
    if(toast){
      toast.textContent=summary;
      toast.className=displayed?'downloadToast':'downloadToast error';
      toast.hidden=false;
    }
  }
  el('remoteSave').onclick=async()=>{
    if(!job||!session||busy)return;
    flushTyped();
    busy=true;stopPoll();sceneVersion++;
    status('Downloading LinkedIn PDF to the local queue… No ChatGPT analysis.');
    try{
      await actionChain;
      const result=await request('download',{session});
      if(!['downloaded','already_saved'].includes(result.status))throw Error('Unexpected PDF download response.');
      await done(result);
    }catch(e){
      status('PDF download failed: '+e.message+
        '. Check the open page before continuing.',true);
    }finally{busy=false;resume();}
  };
  el('remoteConfirm').onclick=async()=>{
    if(!session||busy)return;busy=true;stopPoll();sceneVersion++;
    try{const r=await request('confirm',{session,confirmed:true});await done(r.filename);}
    catch(e){status(e.message,true);}
    finally{busy=false;resume();}
  };
  el('remoteClose').onclick=async()=>{
    if(busy)return;
    el('remoteClose').disabled=true;
    stopPoll();const sid=session;session='';sceneVersion++;clearPicture();input.value='';
    if(typingTimer)clearTimeout(typingTimer);
    typingTimer=null;typingBuffer='';
    try{
      if(sid)await request('close',{session:sid});
    }catch(e){
      status(e.message,true);
    }finally{
      el('remoteClose').disabled=false;
      if(dlg.open)dlg.close();
    }
  };
  dlg.addEventListener('keydown',e=>{
    if(((e.ctrlKey&&e.shiftKey&&e.code==='KeyS')||e.key==='F8')&&!busy){
      e.preventDefault();el('remoteSave').click();
    }
  });
  el('downloadToast')?.addEventListener('click',()=>{
    el('downloadToast').hidden=true;
  });
  dlg.addEventListener('cancel',e=>{e.preventDefault();el('remoteClose').click();});
  dlg.addEventListener('close',()=>{
    stopPoll();
    if(accountView||accountChanged)window.linkedinAccount?.closed();
    else if(!document.body.hasAttribute('data-files-only'))window.linkedinAccount?.refresh();
    connectionSaved=null;
  });
})();
