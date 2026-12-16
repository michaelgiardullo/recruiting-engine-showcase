'use strict';
// Only user-initiated clipboard input; never inspect or control a LinkedIn page.
(() => {
  let jobId=null, links=[], previews=new Map();
  const text=$('searchPageText'), results=$('pageResults');
  function clear(){
    links=[];previews.clear();text.value='';$('pageAuthorized').checked=false;
    results.replaceChildren();$('pageStatus').textContent='';
  }
  window.updateManualSearchLink=()=>{
    const query=$('manualQuery').value.trim();
    const url=new URL('https://www.linkedin.com/search/results/people/');
    url.searchParams.set('keywords',query);
    $('searchLink').href=url.href;$('searchLink').title=query;
  };
  window.setupSearchPreview=j=>{
    if(jobId!==(j?.id??null)){clear();jobId=j?.id??null;}
    $('manualSearch').hidden=!j?.approved;
    $('shortSearches').replaceChildren();
    if(!j)return;
    const suggestions=j.short_searches||[];
    $('manualQuery').value=suggestions[0]||j.role.title;
    for(const query of suggestions){
      const a=document.createElement('a'),url=new URL('https://www.linkedin.com/search/results/people/');
      url.searchParams.set('keywords',query);a.href=url.href;a.textContent=query;
      a.target='_blank';a.rel='noopener noreferrer';$('shortSearches').append(a);
    }
    window.updateManualSearchLink();
  };
  $('manualQuery').oninput=window.updateManualSearchLink;
  // Rich clipboard may include real profile links. Parse only inert template
  // contents; never attach copied markup to the document or fetch remote assets.
  text.addEventListener('paste',e=>{
    links=[];
    const raw=e.clipboardData?.getData('text/html');
    if(!raw)return;
    const template=document.createElement('template');template.innerHTML=raw;
    for(const a of template.content.querySelectorAll('a[href]')){
      const name=a.textContent.trim();
      if(name)links.push({name,url:a.getAttribute('href')});
    }
  });
  text.addEventListener('input',e=>{if(e.inputType!=='insertFromPaste')links=[];});
  $('clearPage').onclick=clear;
  $('screenPage').onclick=()=>run(async()=>{
    if(!current?.approved)throw Error('Approve the search terms first.');
    if(!$('pageAuthorized').checked)throw Error('Confirm authorization for the copied text.');
    if(!text.value.trim())throw Error('Paste visible search result cards first.');
    const response=await api('/api/jobs/'+current.id+'/search-page/preview','POST',
      {text:text.value,links,authorized:true});
    for(const row of response.profiles){
      const key=row.url||JSON.stringify([row.name.toLowerCase(),row.evidence.toLowerCase()]);
      previews.set(key,row);
    }
    results.replaceChildren();
    const rows=[...previews.values()].sort((a,b)=>Number(a.recruiter_title)-Number(b.recruiter_title)||b.search_matches.length-a.search_matches.length||b.keyword_matches.length-a.keyword_matches.length);
    for(const row of rows){
      const card=document.createElement('article');card.className='candidate';
      const title=document.createElement('h3');
      if(row.url){
        const a=document.createElement('a');a.href=row.url;a.target='_blank';a.rel='noopener noreferrer';a.textContent=row.name;title.append(a);
      }else title.textContent=row.name;
      card.append(title);
      const headline=document.createElement('p');headline.textContent=row.headline;card.append(headline);
      for(const snippet of row.snippets){const p=document.createElement('p');p.textContent=snippet;card.append(p);}
      const evidence=document.createElement('p');evidence.textContent='Search terms: '+row.search_matches.length+'/'+row.search_total+
        ' · '+(row.search_matches.join(', ')||'No literal matches')+' · JD keywords: '+(row.keyword_matches.join(', ')||'None found in excerpt');
      card.append(evidence);
      if(row.recruiter_title){const note=document.createElement('p');note.className='muted';note.textContent='Headline contains recruiting terminology; check actual role.';card.append(note);}
      if(!row.url){const note=document.createElement('p');note.className='muted';note.textContent='No direct URL in clipboard; locate this name in your original LinkedIn tab.';card.append(note);}
      results.append(card);
    }
    $('pageStatus').textContent=response.profiles.length+' cards recognized on this page · '+rows.length+
      ' distinct preview entries · 0 model calls. '+(response.profiles.length?'Check for missed cards; evidence is incomplete.':'No recognizable cards. Try copying names and connection degree lines with their headlines.');
    if(response.profiles.length){text.value='';links=[];}
    message($('pageStatus').textContent);
  });
})();
