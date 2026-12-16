"""Real user clicks in a disposable, local-only Chrome session on CI."""
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time

import httpx
from unittest import skipUnless


STATIC = Path(__file__).resolve().parents[1] / "static"
CHROME = shutil.which("google-chrome") or shutil.which("chromium")
DRIVER = shutil.which("chromedriver")


class FixtureSite(SimpleHTTPRequestHandler):
    def __init__(self, *args):
        super().__init__(*args, directory=str(STATIC))

    def do_GET(self):
        if self.path == "/api/jobs":
            body = b"[]"
        elif self.path == "/api/config":
            body = b'{"auth":{"connected":false,"accounts":[]}}'
        elif self.path == "/profile":
            body = b"Local profile fixture"
        else:
            self.path = self.path.removeprefix("/static")
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", "application/json" if self.path.startswith("/api/") else "text/plain")
        self.end_headers()
        self.wfile.write(body)


def wait_for(check):
    until = time.monotonic() + 8
    while time.monotonic() < until:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {check!r}")


@contextmanager
def browser(tmp_path):
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        number = port.getsockname()[1]
    with ThreadingHTTPServer(("127.0.0.1", 0), FixtureSite) as server, httpx.Client(
        base_url=f"http://127.0.0.1:{number}", trust_env=False, timeout=20
    ) as client:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        process = subprocess.Popen([DRIVER, f"--port={number}"])
        try:
            def ready():
                try:
                    return client.get("/status").is_success
                except httpx.ConnectError:
                    return False

            wait_for(ready)
            args = ["--headless=new", "--disable-background-networking", "--disable-sync",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                    f"--user-data-dir={tmp_path / 'chrome'}"]
            caps = {"browserName": "chrome", "goog:chromeOptions": {"binary": CHROME, "args": args}}
            session = client.post("/session", json={"capabilities": {"alwaysMatch": caps}})
            assert session.is_success, session.text
            base = "/session/" + session.json()["value"]["sessionId"]

            def command(path, data=None):
                response = client.get(base + path) if data is None else client.post(base + path, json=data)
                assert response.is_success, response.text
                return response.json()["value"]

            try:
                yield command, f"http://127.0.0.1:{server.server_port}"
            finally:
                client.delete(base)
        finally:
            process.terminate()
            process.wait(timeout=10)
            server.shutdown()


@skipUnless(CHROME and DRIVER, "Requires local Chrome and ChromeDriver")
def test_copy_and_open_profile(tmp_path):
    with browser(tmp_path) as (command, origin):
        def js(script):
            return command("/execute/sync", {"script": script, "args": []})

        def click(selector):
            element = command("/element", {"using": "css selector", "value": selector})
            uid = element["element-6066-11e4-a52e-4f735466cecf"]
            command(f"/element/{uid}/click", {})

        command("/goog/cdp/execute", {"cmd": "Browser.grantPermissions", "params": {
            "origin": origin, "permissions": ["clipboardReadWrite", "clipboardSanitizedWrite"]}})
        command("/url", {"url": origin + "/"})
        wait_for(lambda: js("return document.body.dataset.view === 'new'"))
        assert js("return document.getElementById('welcome').offsetWidth > 0")
        click("#goAdvanced")
        assert js("return document.body.dataset.view === 'advanced'")
        js("""
            current={id:'job',role:{criteria:[]},discovery:[],approved:true};
            records=['Example Person','Second Person'].map((name,i)=>({
              id:'id'+i, score:80-i, coverage:71, model:'fixture', source_kind:'cached_search_summary',
              candidate:{name,profile_url:location.origin+(i ? '/other' : '/profile'),profile_text:'Example text'},
              analysis:{current:{},previous:{},languages:[],evidence:[],location_status:'unconfirmed',
                        summary:'Expanded evidence'}
            }));
            document.getElementById('results').hidden=false;
            render();
        """)
        assert js("return document.querySelectorAll('#cards article.candidate details.candidateDetails:not([open])').length") == 2
        assert js("return document.getElementById('results').compareDocumentPosition(document.getElementById('import')) & 4")
        original = command("/window")
        click("#cards article:last-of-type button.copyFilename")
        second = wait_for(lambda: js("return navigator.clipboard.readText()"))
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}-second_person\.pdf", second)
        assert command("/window/handles") == [original]
        click("#cards article:first-of-type a.openProfile")
        popup = wait_for(lambda: set(command("/window/handles")) - {original})
        assert len(popup) == 1
        command("/window", {"handle": popup.pop()})
        wait_for(lambda: command("/url") == origin + "/profile")
        command("/window", {"handle": original})
        wait_for(lambda: js("return document.hasFocus()"))
        wait_for(lambda: js("return navigator.clipboard.readText()") == second.replace("second_", "example_"))
        click("#cards article:first-of-type details.candidateDetails > summary")
        assert js("return document.querySelector('#cards details.candidateDetails').open")
        assert "Expanded evidence" in js("return document.getElementById('cards').innerText")
        click("#cards article:first-of-type details.candidateDetails > summary")
        assert "Expanded evidence" not in js("return document.getElementById('cards').innerText")
        # Same-name collisions must survive sorting and filtering. Local date, including leap day.
        assert js("""
            const make = name => ({candidate:{name}, id:name});
            const names = pdfNames.forJob([make(' 山田　太郎 '),make('山田 太郎'),make('///')],[]);
            return [...names.values()].map(base => pdfNames.filename(base, new Date(2024,1,29,0,5)));
        """) == ["2024-02-29-山田_太郎.pdf", "2024-02-29-山田_太郎-2.pdf", "2024-02-29-candidate.pdf"]
        js("""
            records = Array.from({length:50},(_,i)=>({...records[0],id:String(i),score:i,
                candidate:{...records[0].candidate,profile_url:location.origin+'/profile/'+i}}));
            render();
        """)
        command("/window/rect", {"width": 1250, "height": 850})
        assert js("return document.querySelector('#cards article').offsetHeight") < 82
        click("#cards article:first-of-type button.copyFilename")
        wait_for(lambda: js("return navigator.clipboard.readText()").endswith("-example_person-50.pdf"))
        assert js("return document.querySelectorAll('#cards .candidateDetails[open]').length") == 0
        command("/window/rect", {"width": 530, "height": 790})
        assert js("""
            const first = document.querySelector('#cards article');
            const tools = first.querySelector('.profileTools').getBoundingClientRect();
            const text = first.querySelector('.rowPerson').getBoundingClientRect();
            return tools.top >= text.bottom && first.scrollWidth <= first.clientWidth;
        """)
        js("Object.defineProperty(navigator, 'clipboard', {value:undefined})")
        click("#cards article:first-of-type button.copyFilename")
        manual = wait_for(lambda: js("return document.querySelector('#cards .copyFeedback input')?.value"))
        assert manual.endswith("-example_person-50.pdf")
