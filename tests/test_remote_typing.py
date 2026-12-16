"""Browser-input regression: clicking a pictured field and typing with the real keyboard.

Uses local Chromium and synthetic LinkedIn-like markup only. No LinkedIn login.
"""
import base64
from pathlib import Path
import re
import shutil
from unittest import mock

import pytest

ROOT=Path(__file__).resolve().parents[1]
CHROMIUM=shutil.which('chromium') or shutil.which('google-chrome')
BRAVE=shutil.which('brave-browser') or shutil.which('brave-browser-stable')

@pytest.mark.parametrize('executable', [
    pytest.param(CHROMIUM,id='Chromium',marks=pytest.mark.skipif(not CHROMIUM,reason='Chromium unavailable')),
    pytest.param(BRAVE,id='Brave',marks=pytest.mark.skipif(not BRAVE,reason='Brave unavailable')),
])
def test_real_keyboard_types_into_remote_screenshot(executable):
    from playwright.sync_api import sync_playwright

    html=(ROOT/'static/index.html').read_text()
    html=re.sub(r'<script[^>]+src="[^"]+"[^>]*></script>','',html)
    html=re.sub(r'<link[^>]+rel="stylesheet"[^>]*>','',html)
    css=(ROOT/'static/style.css').read_text()
    script=(ROOT/'static/remote_browser.js').read_text()
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=executable,
                                  args=['--no-sandbox'])
        try:
            source=browser.new_page(viewport={'width':1280,'height':900})
            source.set_content('<body style="margin:0"><form style="margin:280px auto;width:330px">'
                '<input id="username" type="email" placeholder="Email" style="width:100%;height:45px">'
                '<input id="password" type="password" placeholder="Password" style="width:100%;height:45px">'
                '<button id="login" type="button">Sign in</button></form></body>')
            screenshot=base64.b64encode(source.screenshot(type='jpeg')).decode()
            source.close()

            viewer=browser.new_page(viewport={'width':1500,'height':920})
            viewer.set_content(html)
            viewer.add_style_tag(content=css)
            viewer.evaluate("""encoded=>{
              const image=Uint8Array.from(atob(encoded),x=>x.charCodeAt(0));
              window.current={id:'job',provider:'chatgpt'};
              window.calls=[];
              window.message=()=>{};
              window.refresh=async()=>{};
              window.fetch=async(path,options={})=>{
                if(options.method==='POST'){
                  const body=JSON.parse(options.body);
                  calls.push({path,body});
                  if(path.endsWith('/open'))
                    return new Response(JSON.stringify({session:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                      candidate:'Fixture Candidate',filename:'2026-12-12-fixture.pdf'}),
                      {headers:{'Content-Type':'application/json'}});
                  if(path.endsWith('/save'))
                    return new Response(JSON.stringify({status:'review',filename:'test.pdf'}),
                      {headers:{'Content-Type':'application/json'}});
                  const field=body.action==='focus-password'?
                    {tag:'input',type:'password',label:'Password'}:
                    {tag:'input',type:'email',label:'Email'};
                  return new Response(JSON.stringify({url:'https://www.linkedin.com/login',focus:field}),
                    {headers:{'Content-Type':'application/json'}});
                }
                return new Response(image,{headers:{'Content-Type':'image/jpeg'}});
              };
            }""",screenshot)
            viewer.add_script_tag(content=script)
            viewer.evaluate("openServerProfile('candidate')")
            viewer.wait_for_function("document.querySelector('#remoteScreen').naturalWidth===1280")

            image=viewer.locator('#remoteScreen')
            image.click(position={'x':image.bounding_box()['width']*0.47,
                                  'y':image.bounding_box()['height']*0.33})
            viewer.wait_for_function("calls.some(c=>c.body.action==='click')")
            assert image.evaluate("node=>document.activeElement===node")

            # The user does not click Type or use any special input: they type
            # normally while the screenshot has focus.
            viewer.keyboard.type('hello@example.com',delay=5)
            viewer.wait_for_function("""()=>
              calls.filter(c=>c.body.action==='type')
                .map(c=>c.body.text).join('')==='hello@example.com'""")

            # A Mac visitor presses Command+A; the Linux server needs Ctrl+A.
            viewer.keyboard.press('Meta+A')
            viewer.wait_for_function("calls.some(c=>c.body.action==='key' && c.body.key==='Control+A')")
            viewer.keyboard.press('Tab')
            viewer.keyboard.type('Secret123!',delay=4)
            viewer.keyboard.press('Backspace')
            viewer.wait_for_function("""()=>calls.some(c=>c.body.action==='key'&&c.body.key==='Backspace')
              &&calls.filter(c=>c.body.action==='type')
                  .map(c=>c.body.text).join('')==='hello@example.comSecret123!'""")
            assert image.evaluate("node=>document.activeElement===node")
            viewer.locator('#remoteLogin').click()
            viewer.wait_for_function("calls.some(c=>c.body.action==='login')")
            assert image.evaluate("node=>document.activeElement===node")
            viewer.locator('#remoteFocusPassword').click()
            viewer.keyboard.type('AnotherPassword',delay=3)
            viewer.wait_for_function("""()=>calls.some(c=>c.body.action==='focus-password')
              &&calls.filter(c=>c.body.action==='type')
                   .map(c=>c.body.text).join('').endsWith('AnotherPassword')""")
            actions=viewer.evaluate("calls.map(c=>c.body.action).filter(Boolean)")
            assert actions.index('click') < actions.index('type')
            assert actions.index('login') < actions.index('focus-password')
            assert 'key' in actions

            viewer.set_viewport_size({'width':600,'height':760})
            assert image.evaluate("el=>el.getBoundingClientRect().width <= innerWidth")
        finally:
            browser.close()


@pytest.mark.skipif(not CHROMIUM,reason='Chromium unavailable')
def test_server_mouse_focus_and_typed_content_without_secrets_in_response():
    from playwright.sync_api import sync_playwright
    from recruiting.remote_browser import RemoteBrowser

    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,executable_path=CHROMIUM,args=['--no-sandbox'])
        try:
            page=browser.new_page(viewport={'width':1280,'height':900})
            page.set_content('''<body><input id="username" type="email" placeholder="Email"
              style="position:absolute;left:420px;top:300px;width:350px;height:50px">
              <input id="password" type="password" placeholder="Password"
              style="position:absolute;left:420px;top:380px;width:350px;height:50px"></body>''')
            rb=RemoteBrowser.__new__(RemoteBrowser)
            rb._active=lambda jid,sid:page
            rb._url='https://www.linkedin.com/in/fixture/'
            clicked=rb._interact('job','sid','click',{'x':550,'y':325})
            assert clicked['focus']['tag']=='input'
            assert clicked['focus']['type']=='email'
            rb._interact('job','sid','type',{'text':'hello@example.com'})
            rb._interact('job','sid','key',{'key':'Tab'})
            rb._interact('job','sid','type',{'text':'Secret123!'})
            assert page.locator('#username').input_value()=='hello@example.com'
            assert page.locator('#password').input_value()=='Secret123!'
            focus=rb._interact('job','sid','focus-password',{})
            assert focus['focus']['type']=='password'
            assert 'Secret123!' not in str(focus)
            rb._interact('job','sid','key',{'key':'Control+A'})
            rb._interact('job','sid','type',{'text':'SecondPassword'})
            assert page.locator('#password').input_value()=='SecondPassword'
        finally:
            browser.close()
