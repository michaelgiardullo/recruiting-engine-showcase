'use strict';
// No access to LinkedIn's authenticated browser session; only local user-selected files.
(() => {
  let prepared=[], preparedJob=null, progress=()=>{};
  const preview=$('pdfPreview');
  function field(labelText,value){
    const label=document.createElement('label'),input=document.createElement('input');
    label.textContent=labelText;input.value=value||'';label.append(input);
    return {label,input};
  }
  function addNote(filename,description){
    const p=document.createElement('p');p.textContent=filename+' — '+description;preview.append(p);
  }
  function showReview(file,item){
    const card=document.createElement('article');card.className='candidate';
    const title=document.createElement('h3');title.textContent=item.filename||file.name;card.append(title);
    const note=document.createElement('p');note.textContent=item.reason;card.append(note);
    const name=field('Confirmed candidate name',item.name);
    const url=field('Confirmed LinkedIn URL (leave blank only if unavailable)',item.profile_url);
    url.input.type='url';card.append(name.label,url.label);
    const details=document.createElement('details'),summary=document.createElement('summary'),text=document.createElement('pre');
    summary.textContent='Inspect extracted PDF text';text.textContent=item.text;text.style.whiteSpace='pre-wrap';text.style.overflowWrap='anywhere';details.append(summary,text);card.append(details);
    const label=document.createElement('label'),check=document.createElement('input');check.type='checkbox';
    label.append(check,' I have verified this identity.');card.append(label);
    const status=document.createElement('p');status.className='muted';card.append(status);
    preview.append(card);prepared.push({file,name:name.input,url:url.input,check,status});
  }
  function clearBatch(){
    prepared=[];preview.replaceChildren();progress=()=>{};
    $('pdfAuthorized').checked=false;
    $('analyzePdfs').hidden=true;$('pdfBatchStatus').textContent='';
  }
  $('candidatePdfs').onchange=clearBatch;
  window.resetPdfPreview=(jobId)=>{
    if(preparedJob===jobId)return;
    preparedJob=jobId;$('candidatePdfs').value='';clearBatch();
  };
  $('pdfStop').onclick=()=>{stopBatch=true;$('pdfStop').disabled=true;message('Stopping after the current PDF. Saved results are retained.');};
  $('previewPdfs').onclick=()=>run(async()=>{
    if(!current?.approved||current.provider!=='chatgpt')throw Error('Approve a ChatGPT job first.');
    if(!$('pdfAuthorized').checked)throw Error('Confirm authorization for this PDF batch.');
    const files=[...$('candidatePdfs').files];if(!files.length)throw Error('Choose downloaded candidate PDFs.');
    prepared=[];preparedJob=current.id;preview.replaceChildren();$('analyzePdfs').hidden=true;
    stopBatch=false;$('pdfStop').disabled=false;
    let saved=0,duplicates=0,failed=0,processed=0,halt='';
    progress=()=>{
      const reviewed=prepared.filter(p=>p.done).length;
      const repeated=prepared.filter(p=>p.duplicate).length;
      $('pdfBatchStatus').textContent=processed+'/'+files.length+' processed · '+(saved+reviewed-repeated)+' saved · '+(duplicates+repeated)+' duplicates skipped · '+(prepared.length-reviewed)+' need identity review · '+failed+' invalid files';
    };
    try{
      for(const file of files){
        if(stopBatch)break;
        message('Processing PDF '+(processed+1)+' / '+files.length+'…');
        const form=new FormData();form.append('file',file);form.append('authorized','true');
        try{
          const item=await api('/api/jobs/'+preparedJob+'/pdf/auto','POST',form);
          if(item.status==='review')showReview(file,item);
          else if(item.status==='duplicate'){duplicates++;addNote(file.name,'Duplicate skipped · '+(item.record.pdf_filename||item.record.candidate.name));}
          else if(item.status==='saved'){saved++;addNote(file.name,'Saved: '+item.record.candidate.name+' · '+item.record.score+'/100 · '+(item.record.pdf_filename||'PDF saved')+' · '+item.reason);await refresh();}
          else throw Error('Unexpected PDF response.');
          processed++;
        }catch(e){
          if(e.status===400||e.status===422){failed++;processed++;addNote(file.name,e.message);}
          else{halt=e.message;addNote(file.name,'Stopped: '+e.message);break;}
        }
        progress();
      }
    }finally{$('pdfStop').disabled=true;$('analyzePdfs').hidden=!prepared.length;progress();}
    message($('pdfBatchStatus').textContent+(halt?' · Stopped: '+halt:stopBatch?' · Stopped by user.':' · Batch complete.'),!!halt);
  });
  $('analyzePdfs').onclick=()=>run(async()=>{
    if(!current||current.id!==preparedJob)throw Error('Upload PDFs for this job first.');
    if(!$('pdfAuthorized').checked)throw Error('Confirm authorization for this PDF batch.');
    const selected=prepared.filter(p=>p.check.checked&&!p.done);
    if(!selected.length)throw Error('Confirm at least one uncertain identity.');
    stopBatch=false;$('pdfStop').disabled=false;
    let failed=0,halt='';
    try{
      for(const p of selected){
        if(stopBatch)break;
        if(!p.name.value.trim()){p.status.textContent='Enter the confirmed name.';failed++;continue;}
        const form=new FormData();form.append('file',p.file);form.append('name',p.name.value.trim());form.append('profile_url',p.url.value.trim());
        try{
          const record=await api('/api/jobs/'+preparedJob+'/pdf/analyze-file','POST',form);
          p.duplicate=!!record.duplicate;
          p.status.textContent=(p.duplicate?'Duplicate skipped · ':'Saved · ')+(record.pdf_filename||record.candidate.name)+' · '+record.score+'/100';
          p.done=true;p.check.checked=false;progress();await refresh();
        }catch(e){p.status.textContent=e.message;failed++;if(e.status!==400&&e.status!==422){halt=e.message;break;}}
      }
    }finally{$('pdfStop').disabled=true;$('analyzePdfs').hidden=prepared.every(p=>p.done);progress();}
    message($('pdfBatchStatus').textContent+(halt?' · Stopped: '+halt:stopBatch?' · Stopped by user.':''),!!halt||failed>0);
  });
})();
