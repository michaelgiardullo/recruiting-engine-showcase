'use strict';
// The server's one persistent Chromium session is independent of ChatGPT.
(() => {
  const identity=$('linkedinIdentity'), note=$('linkedinNote'), panel=$('linkedinAccount');
  const actions=panel.querySelectorAll('button');
  let pending=false;
  function loading(value){
    pending=value;
    for(const button of actions)button.disabled=value;
  }
  function display(status, message=''){
    const {state,name,handle}=status;
    const connected=state==='connected';
    const out=state==='signed_out';
    $('linkedinLabel').classList.toggle('signedIn',connected);
    identity.textContent=connected ? (name || (handle ? '@'+handle : 'Signed in · name unavailable')) : out ? 'Signed out' :
      state==='verification' ? 'Verification required' : 'Unable to verify';
    $('linkedinSignIn').hidden=connected || state==='verification';
    $('linkedinCheck').hidden=out || (connected && !!name);
    $('linkedinSwitch').hidden=out;
    $('linkedinLogout').hidden=out;
    note.textContent=message || (state==='verification' ? 'Open Check account to finish verification in the server browser.' :
      status.local_only ?
      'Signed out of this server browser. LinkedIn did not confirm remote sign-out.' : '');
    note.hidden=!note.textContent;
  }
  function checking(){
    $('linkedinLabel').classList.remove('signedIn');
    identity.textContent='Checking…';
    note.hidden=true;
  }
  async function refresh(){
    if(pending)return;
    loading(true);
    checking();
    try{display(await api('/api/linkedin/status','POST',{}));}
    catch(e){display({},e.message);}
    finally{loading(false);}
  }
  async function action(kind){
    if(pending || busy)return;
    const reset=kind==='switch'||kind==='logout';
    if(reset && !confirm((kind==='switch'?'Sign out and choose another LinkedIn account':'Sign out of LinkedIn')+
        ' in the shared server browser? Your regular browser and ChatGPT will stay signed in.'))return;
    loading(true);
    try{
      if(reset)checking();
      if(kind==='logout'){
        display(await api('/api/linkedin/logout','POST',{confirmed:true}));
        changed();
      }else{
        await window.openLinkedInAccount({action:kind,confirmed:reset});
      }
    }catch(e){display({},e.message);}
    finally{loading(false);}
  }
  function changed(){
    try{localStorage.setItem('recruiting.linkedin.changed',String(Date.now()));}catch{}
  }
  window.addEventListener('storage',e=>{
    if(e.key==='recruiting.linkedin.changed')void refresh();
  });
  $('linkedinSignIn').onclick=()=>action('signin');
  $('linkedinSwitch').onclick=()=>action('switch');
  $('linkedinCheck').onclick=()=>action('check');
  $('linkedinLogout').onclick=()=>action('logout');
  $('linkedinRefresh').onclick=refresh;
  window.linkedinAccount={refresh,closed:()=>{changed();void refresh();}};
  window.addEventListener('DOMContentLoaded',refresh,{once:true});
  window.addEventListener('pageshow',e=>{if(e.persisted)void refresh();});
})();
