"""Real-browser regression of successive Save PDF clicks and legacy PDF visibility.

Simulates the exact user workflow with 6 previously analyzed PDFs and two
pending downloads; no real LinkedIn or ChatGPT requests.
"""
import base64
from pathlib import Path
import re
import shutil

import pytest

ROOT=Path(__file__).resolve().parents[1]
CHROMIUM=shutil.which('chromium') or shutil.which('google-chrome')
BRAVE=shutil.which('brave-browser') or shutil.which('brave-browser-stable')


@pytest.mark.parametrize('executable',[
    pytest.param(CHROMIUM,id='Chromium',
                 marks=pytest.mark.skipif(not CHROMIUM,reason='Chromium unavailable')),
    pytest.param(BRAVE,id='Brave',
                 marks=pytest.mark.skipif(not BRAVE,reason='Brave unavailable')),
])
def test_history_and_two_more_saves_refresh_without_reloading(executable):
    from playwright.sync_api import sync_playwright
    html=(ROOT/'static/index.html').read_text()
    html=re.sub(r'<script[^>]+src="[^"]+"[^>]*></script>','',html)
    html=re.sub(r'<link[^>]+rel="stylesheet"[^>]*>','',html)
    css=(ROOT/'static/style.css').read_text()
    queue=(ROOT/'static/download_queue.js').read_text()
    viewer=(ROOT/'static/remote_browser.js').read_text()

    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path=executable,
                                  args=['--no-sandbox'])
        try:
            source=browser.new_page(viewport={'width':1280,'height':900})
            source.set_content('<body>Screenshot fixture</body>')
            photo=base64.b64encode(source.screenshot(type='jpeg')).decode()
            source.close()

            page=browser.new_page(viewport={'width':1440,'height':950})
            page.set_content(html)
            page.add_style_tag(content=css)
            page.evaluate("""jpg=>{
              const image=Uint8Array.from(atob(jpg), c=>c.charCodeAt(0));
              window.current={id:'job',approved:true,provider:'chatgpt'};
              window.messages=[];
              window.message=(msg,error=false)=>messages.push({msg,error});
              window.refreshCandidateBadges=()=>{};
              window.historyRows=[];
              window.operations=[];
              for(let i=0;i<6;i++){
                historyRows.push({candidate_id:'old-'+i,name:'Old PDF '+i,
                  filename:'2026-12-12-old_'+i+'.pdf',status:'analyzed',
                  source:'previous_analysis',has_analysis_pdf:true});
              }
              for(let i=0;i<2;i++){
                historyRows.push({candidate_id:'pending-'+i,name:'Pending PDF '+i,
                  filename:'2026-12-12-pending_'+i+'.pdf',status:'pending',
                  source:'server_download',has_analysis_pdf:false});
              }
              window.api=async path=>{
                if(path==='/api/jobs/job/downloads')return {items:historyRows};
                throw Error('Unexpected API '+path);
              };
              window.fetch=async(url,opts={})=>{
                if(opts.method==='POST'){
                  const action=url.split('/').pop();
                  const args=JSON.parse(opts.body);
                  operations.push({action,args});
                  if(action==='open')return new Response(JSON.stringify({
                    session:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                    candidate:'New candidate '+args.candidate_id,
                    filename:'2026-12-12-'+args.candidate_id+'.pdf'
                  }),{status:200,headers:{'Content-Type':'application/json'}});
                  if(action==='download'){
                    const cid=operations.filter(x=>x.action==='open').at(-1).args.candidate_id;
                    const row={candidate_id:cid,name:'New candidate '+cid,
                      filename:'2026-12-12-'+cid+'.pdf',status:'pending',
                      source:'server_download',has_analysis_pdf:false};
                    historyRows=[row,...historyRows];
                    return new Response(JSON.stringify({
                      status:'downloaded',filename:row.filename,
                      candidate_id:cid,queue_count:historyRows.length,items:historyRows,
                      closed:true}),{status:200,headers:{'Content-Type':'application/json'}});
                  }
                  return new Response(JSON.stringify({host:'linkedin.com',focus:{}}),
                    {status:200,headers:{'Content-Type':'application/json'}});
                }
                return new Response(image,{status:200,
                  headers:{'Content-Type':'image/jpeg'}});
              };
            }""",photo)
            page.add_script_tag(content=queue)
            page.add_script_tag(content=viewer)
            page.locator('#import').evaluate('(n)=>n.hidden=false')
            page.evaluate('refreshDownloadedPdfs()')
            page.wait_for_function("document.querySelectorAll('.queueRow').length===8")
            assert page.locator('.queueRow').filter(has_text='Old PDF').count()==6
            assert page.locator('.queueRow').filter(has_text='Pending PDF').count()==2
            assert page.locator('.queueRow').filter(has_text='Old PDF 0').locator('input[type=checkbox]').first.is_disabled()
            assert page.locator('.queueRow').filter(has_text='Pending PDF 0').locator('input[type=checkbox]').first.is_enabled()
            assert page.evaluate("operations.length")==0

            for count,cid in [(9,'candidate-3'),(10,'candidate-4')]:
                page.evaluate('(cid)=>openServerProfile(cid)',cid)
                page.wait_for_function("document.querySelector('#remoteDialog').open")
                page.locator('#remoteSave').click()
                page.wait_for_function('(count)=>document.querySelectorAll(".queueRow").length===count',arg=count)
                page.wait_for_function("!document.querySelector('#remoteDialog').open")
                assert page.locator('#downloadToast').is_visible()
                assert cid in page.locator('#downloadToast').inner_text()
                assert 'No analysis was performed' in page.locator('#downloadToast').inner_text()
                assert page.locator('.queueRow.justSaved').filter(has_text=cid).count()==1
                assert page.locator('.queueRow').filter(has_text='Old PDF').count()==6
                assert page.evaluate("operations.filter(x=>x.action==='download').length")==count-8
                assert page.evaluate("operations.filter(x=>x.action==='analyze').length")==0
            assert page.locator('.queueRow').count()==10
        finally:
            browser.close()


@pytest.mark.skipif(not CHROMIUM,reason='Chromium unavailable')
def test_missing_queue_row_shows_error_not_false_success():
    from playwright.sync_api import sync_playwright
    html=(ROOT/'static/index.html').read_text()
    html=re.sub(r'<script[^>]+src="[^"]+"[^>]*></script>','',html)
    html=re.sub(r'<link[^>]+rel="stylesheet"[^>]*>','',html)
    viewer=(ROOT/'static/remote_browser.js').read_text()
    queue=(ROOT/'static/download_queue.js').read_text()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path=CHROMIUM,args=['--no-sandbox'])
        try:
            page=browser.new_page()
            page.set_content(html)
            page.evaluate("""()=>{
              window.current={id:'job',approved:true,provider:'chatgpt'};
              window.api=async()=>({items:[]});
              window.message=(text,error)=>{window.report={text,error}};
              window.fetch=async(url,opts={})=>{
                if(opts.method==='POST'){
                  if(url.endsWith('/open'))return new Response(JSON.stringify({
                    candidate:'Fixture',filename:'fixture.pdf',
                    session:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
                  }),{headers:{'Content-Type':'application/json'}});
                  if(url.endsWith('/download'))return new Response(JSON.stringify({
                    status:'downloaded',candidate_id:'new',
                    filename:'2026-12-12-new.pdf',items:[],queue_count:0
                  }),{headers:{'Content-Type':'application/json'}});
                  return new Response('{}',{headers:{'Content-Type':'application/json'}});
                }
                return new Response('{}',{status:409,
                  headers:{'Content-Type':'application/json'}});
              };
            }""")
            page.add_script_tag(content=queue)
            page.add_script_tag(content=viewer)
            page.evaluate("openServerProfile('new')")
            page.wait_for_function("document.querySelector('#remoteDialog').open")
            page.locator('#remoteSave').click()
            page.wait_for_function("window.report && window.report.error===true")
            assert 'entry is missing' in page.evaluate('report.text')
            assert page.locator('#downloadToast').is_visible()
            assert page.evaluate("document.querySelector('#downloadToast').classList.contains('error')")
        finally:
            browser.close()
