"""The wallet with a slow or stalled node (testnet, 20 December): the popup sat on its placeholders for as long as one
request hung. Now the balance shows as soon as /address answers (the activity list follows on its own), every request
has a deadline, and the last balance seen is shown the moment the popup opens. The real extension against a regtest
node behind a proxy that stalls chosen paths."""
import functools
import http.server
import threading
import time
import urllib.request

import pytest

from test_stress_assets import live  # noqa: F401  (the regtest node fixture)
from test_wallet_connect_e2e import extension, PASSWORD  # noqa: F401

pw = pytest.importorskip("playwright.sync_api")


def wait_text(page, sel, part, timeout):
    """Poll an element's text from Python (the extension's CSP forbids Playwright's wait_for_function)."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            if part in (page.text_content(sel) or ""):
                return
        except Exception:
            pass
        time.sleep(0.1)
    raise AssertionError(f"{sel} never showed {part!r}: {page.text_content(sel)!r}")


@pytest.fixture
def proxy(live):  # noqa: F811
    _, node, _, _ = live
    stall = {"re": None}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if stall["re"] and stall["re"] in self.path:
                time.sleep(30)
            try:
                r = urllib.request.urlopen(node + self.path, timeout=30)
                body, code = r.read(), r.status
            except urllib.error.HTTPError as e:
                body, code = e.read(), e.code
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", stall
    srv.shutdown()


def test_balance_first_deadlines_and_last_known_view(live, proxy, extension, tmp_path):  # noqa: F811
    e = live[0]
    url, stall = proxy
    key = e.miner.private_key_hex + e.miner.rescue_commitment_hex
    with pw.sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True, channel="chromium",
                                                   args=[f"--disable-extensions-except={extension}",
                                                         f"--load-extension={extension}"])
        try:
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
            ext_id = sw.url.split("/")[2]
            w = ctx.new_page()
            w.goto(f"chrome-extension://{ext_id}/popup.html")
            w.evaluate("([u]) => { localStorage.setItem('aw_node_url', u); localStorage.setItem('aw_network', 'testnet'); }", [url])
            w.reload()
            w.wait_for_selector("#s-welcome.on")
            w.click("[data-go=import]")
            w.wait_for_selector("#s-import.on")
            w.wait_for_timeout(100)
            w.fill("#i-secret", key)
            w.fill("#i-p1", PASSWORD)
            w.fill("#i-p2", PASSWORD)
            w.click("#i-go")
            w.wait_for_selector("#s-home.on", timeout=30000)
            wait_text(w, "#h-bal", "ART", 15)
            bal = w.text_content("#h-bal")

            # 1. the activity list hangs: the balance still shows at once
            stall["re"] = "/txs"
            w.reload()
            w.wait_for_selector("#s-home.on, #s-unlock.on", timeout=15000)
            if w.evaluate("document.getElementById('s-unlock').classList.contains('on')"):
                w.fill("#u-pass", PASSWORD); w.press("#u-pass", "Enter")
                w.wait_for_selector("#s-home.on", timeout=15000)
            # timed from the home screen (unlocking derives a key: slow on a loaded machine); the stalled request never
            # answers, so a balance that waited for it would never show
            wait_text(w, "#h-bal", "ART", 6)

            # 2. the whole node hangs: the last balance seen shows the moment the popup opens, and a deadline ends the wait
            stall["re"] = "/"
            w.reload()
            w.wait_for_selector("#s-home.on, #s-unlock.on", timeout=15000)
            if w.evaluate("document.getElementById('s-unlock').classList.contains('on')"):
                w.fill("#u-pass", PASSWORD); w.press("#u-pass", "Enter")
                w.wait_for_selector("#s-home.on", timeout=15000)
            wait_text(w, "#h-bal", "ART", 5)
            # (the fixture mines a block to this wallet every second: the last balance seen may be a few rewards above `bal`)
            art = lambda t: float(t.replace("₳", "").replace("ART", "").replace(",", ""))
            assert art(w.text_content("#h-bal")) >= art(bal)
            wait_text(w, "#h-sub", "not answering", 25)
        finally:
            stall["re"] = None
            ctx.close()
