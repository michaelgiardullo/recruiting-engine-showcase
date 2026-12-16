"""No LinkedIn connection: exercise remote sign-in viewer in a real local Chromium."""
import base64
from pathlib import Path
import re
import shutil

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHROME = shutil.which('chromium') or shutil.which('google-chrome')

@pytest.mark.skipif(not CHROME, reason='Local Chromium not installed')
def test_remote_login_viewer_clicks_scrolls_and_recovers():
    from playwright.sync_api import sync_playwright

    markup = (ROOT / 'static/index.html').read_text()
    markup = re.sub(r'<script[^>]+src="[^"]+"[^>]*></script>', '', markup)
    markup = re.sub(r'<link[^>]+rel="stylesheet"[^>]*>', '', markup)
    style = (ROOT / 'static/style.css').read_text()
    viewer = (ROOT / 'static/remote_browser.js').read_text()

    with sync_playwright() as play:
        browser = play.chromium.launch(executable_path=CHROME,headless=True,args=['--no-sandbox'])
        try:
            source = browser.new_page(viewport={'width':1280,'height':900})
            source.set_content('<body style="margin:0;background:white">'
                               '<div style="width:1280px;height:900px;background:#eee">'
                               '<button style="position:absolute;top:820px;left:500px">Sign in</button></div></body>')
            photo = base64.b64encode(source.screenshot(type='jpeg')).decode()
            source.close()

            page = browser.new_page(viewport={'width':1545,'height':950})
            page.set_content(markup)
            page.add_style_tag(content=style)
            page.evaluate('''photo => {
              const bytes=Uint8Array.from(atob(photo), c=>c.charCodeAt(0));
              window.current={id:'test',provider:'chatgpt'};
              window.message=()=>{};
              window.refresh=async()=>{};
              window.calls=[];
              window.failScreen=false;
              window.fetch=async(url,options={})=>{
                if(options.method==='POST'){
                  const body=JSON.parse(options.body);calls.push(body);
                  return new Response(JSON.stringify(url.endsWith('/open')?
                    {session:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',candidate:'Fixture',
                     filename:'2026-12-12-fixture.pdf'}:{url:'https://linkedin.com'}),
                    {status:200,headers:{'Content-Type':'application/json'}});
                }
                if(failScreen)return new Response(
                  JSON.stringify({detail:'Synthetic screenshot error'}),
                  {status:409,headers:{'Content-Type':'application/json'}});
                return new Response(bytes,{status:200,headers:{'Content-Type':'image/jpeg'}});
              };
            }''',photo)
            page.add_script_tag(content=viewer)
            page.evaluate("openServerProfile('candidate-id')")
            page.wait_for_function("document.querySelector('#remoteScreen').naturalWidth===1280")

            def visible_frame():
                image=page.locator('#remoteScreen').bounding_box()
                viewport=page.locator('.remoteViewport').bounding_box()
                assert image and viewport
                assert image['height'] <= viewport['height'] + 2
                assert image['y'] >= viewport['y'] - 1
                return image

            image=visible_frame()
            # Bottom right of the 900px screenshot remains accessible.
            page.mouse.click(image['x'] + 650/1280*image['width'],
                             image['y'] + 850/900*image['height'])
            page.wait_for_function(
                "calls.some(c=>c.action==='click' && Math.abs(c.x-650)<=4 && Math.abs(c.y-850)<=4)")
            page.locator('#remotePageDown').click()
            page.wait_for_function("calls.some(c=>c.action==='key' && c.key==='PageDown')")
            page.locator('#remoteType').fill('fixture-only')
            page.locator('#remoteTypeSend').click()
            page.wait_for_function("calls.some(c=>c.action==='type' && c.text==='fixture-only')")

            page.set_viewport_size({'width':650,'height':800})
            visible_frame()
            page.evaluate("failScreen=true")
            page.locator('#remoteRefresh').click()
            page.wait_for_function(
                "document.querySelector('#remoteStatus').textContent.includes('Synthetic screenshot error')")
            assert page.locator('#remoteScreen').evaluate("(img)=>img.naturalWidth") == 1280
            page.evaluate("failScreen=false")
            page.locator('#remoteRefresh').click()
            page.wait_for_function(
                "document.querySelector('#remoteStatus').textContent.includes('Screenshot restored')")
            assert page.locator('#remoteScreen').evaluate("(img)=>img.naturalWidth") == 1280
        finally:
            browser.close()
