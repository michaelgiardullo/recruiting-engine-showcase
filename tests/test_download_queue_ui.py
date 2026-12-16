"""Real-browser UI regression: download queue does not analyze until selected."""
from pathlib import Path
import re
import shutil

import pytest

ROOT=Path(__file__).resolve().parents[1]
CHROMIUM=shutil.which('chromium') or shutil.which('google-chrome')
BRAVE=shutil.which('brave-browser') or shutil.which('brave-browser-stable')

@pytest.mark.parametrize('executable', [
    pytest.param(CHROMIUM,id='Chromium',
                 marks=pytest.mark.skipif(not CHROMIUM,reason='Chromium unavailable')),
    pytest.param(BRAVE,id='Brave',
                 marks=pytest.mark.skipif(not BRAVE,reason='Brave unavailable')),
])
def test_can_select_one_of_two_downloads_without_analyzing_the_other(executable):
    from playwright.sync_api import sync_playwright

    html=(ROOT/'static/index.html').read_text()
    html=re.sub(r'<script[^>]+src="[^"]+"[^>]*></script>','',html)
    html=re.sub(r'<link[^>]+rel="stylesheet"[^>]*>','',html)
    script=(ROOT/'static/download_queue.js').read_text()

    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=executable,headless=True,args=['--no-sandbox'])
        try:
            page=browser.new_page(viewport={'width':1250,'height':1000})
            page.set_content(html)
            page.evaluate("""() => {
              window.current={id:'test-job',approved:true,provider:'chatgpt'};
              window.logged=[];
              window.state=[
                {candidate_id:'candidate-a',name:'Alex Kim',
                 filename:'2026-12-12-alex_kim.pdf',status:'pending'},
                {candidate_id:'candidate-b',name:'Jamie Lee',
                 filename:'2026-12-12-jamie_lee.pdf',status:'pending'}
              ];
              window.api=async(path,method='GET',body)=>{
                if(path.endsWith('/downloads'))return {items:state};
                if(path.includes('/analyze')){
                  logged.push({path,method,body});
                  const id=path.split('/')[5];
                  state=state.map(item=>item.candidate_id===id?
                    {...item,status:'analyzed'}:item);
                  return {status:'analyzed',score:90};
                }
                throw Error('Unexpected endpoint: '+path);
              };
              window.message=()=>{};
              window.run=async fn=>await fn();
              window.refresh=async()=>{await refreshDownloadedPdfs();};
            }""")
            page.add_script_tag(content=script)
            # The actual app reveals Stage 4 for an approved search.
            page.locator('#import').evaluate('(node)=>{node.hidden=false;}')
            page.evaluate('refreshDownloadedPdfs()')
            page.wait_for_function("document.querySelectorAll('.queueRow').length === 2")
            assert page.evaluate("logged.length")==0
            assert page.locator('#analyzeSelected').is_disabled()
            rows=page.locator('.queueRow')
            # Human explicitly chooses only the second PDF.
            rows.filter(has_text='Jamie Lee').locator('input[type=checkbox]').first.check()
            page.locator('#downloadAuthorized').check()
            assert page.locator('#analyzeSelected').is_enabled()
            assert page.evaluate("logged.length")==0
            page.locator('#analyzeSelected').click()
            page.wait_for_function('logged.length===1')
            assert page.evaluate("logged[0].path") == '/api/jobs/test-job/downloads/candidate-b/analyze'
            assert page.evaluate("state.find(x=>x.candidate_id==='candidate-a').status") == 'pending'
            assert page.evaluate("state.find(x=>x.candidate_id==='candidate-b').status") == 'analyzed'
            assert rows.filter(has_text='Alex Kim').locator('input[type=checkbox]').first.is_enabled()
            assert rows.filter(has_text='Jamie Lee').locator('input[type=checkbox]').first.is_disabled()
            assert page.evaluate('logged.length')==1
        finally:
            browser.close()
