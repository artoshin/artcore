"""The Android app's page (apps/android) as its WebView loads it: from the app's own origin, with the system bridge, talking to a
node on another origin. The native part (MainActivity) is not run here."""
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request

import pytest

from artcoin.wallet.wallet import Wallet
from test_stress_assets import live  # noqa: F401  (a regtest node that mines a block every second)
from test_wallet_slow_node_e2e import wait_text

pw = pytest.importorskip("playwright.sync_api")
ROOT = os.path.dirname(os.path.abspath(__file__))
ORIGIN, SEED = "https://appassets.androidplatform.net", "https://seed1.artcoin.network"
PASSWORD = "correct horse battery"
BRIDGE = """window.calls = []; window.ArtApp = { copy: (t, s) => calls.push(['copy', t, s]), open: (u) => calls.push(['open', u]), secure: (o) => calls.push(['secure', o]),
  share: (t) => calls.push(['share', t]), bioState: () => sessionStorage.fp ? 'on' : 'off', bioOff: () => sessionStorage.removeItem('fp'),
  bio: (pw) => { calls.push(['bio', !!pw]); if (pw) sessionStorage.fp = pw; setTimeout(() => window.fpError ? artBio(null, window.fpError) : artBio(sessionStorage.fp, ''), 30); } };"""


CAMERA = """(text) => { const q = qrcode(0, 'M'); q.addData(text); q.make(); const n = q.getModuleCount(), k = 6, c = document.createElement('canvas');
  c.width = 1280; c.height = 720; const x = c.getContext('2d'); window.tracks = [];
  const draw = () => { x.fillStyle = '#999'; x.fillRect(0, 0, 1280, 720); x.fillStyle = '#fff'; const s = (n + 8) * k; x.fillRect(400, 60, s, s); x.fillStyle = '#000';
    for (let r = 0; r < n; r++) for (let m = 0; m < n; m++) if (q.isDark(r, m)) x.fillRect(400 + (m + 4) * k, 60 + (r + 4) * k, k, k); };
  draw(); setInterval(draw, 50);
  navigator.mediaDevices.getUserMedia = async (want) => { if (want.audio) throw new Error('no microphone'); const s = c.captureStream(20); tracks.push(...s.getTracks()); return s; }; }"""


def unlock(w, address):
    w.wait_for_timeout(300)
    if w.is_visible("#s-unlock.on"):
        w.fill("#u-pass", PASSWORD); w.press("#u-pass", "Enter")
    w.wait_for_selector("#s-home.on", timeout=20000)
    w.wait_for_function("(a) => S && S.address === a && info && info.address === a", arg=address, timeout=20000)


@pytest.fixture
def files(tmp_path):
    ext, app, out = os.path.join(ROOT, "apps", "wallet-extension"), os.path.join(ROOT, "apps", "android"), tmp_path / "web"
    work = tmp_path / "apps" / "wallet-extension"
    shutil.copytree(ext, work, ignore=shutil.ignore_patterns("dist", "dist-web"))
    (tmp_path / "wallet").mkdir()
    shutil.copy(os.path.join(ROOT, "wallet", "artcoin-wallet.html"), tmp_path / "wallet")
    subprocess.run(["sh", "make.sh"], cwd=work, check=True, capture_output=True)
    shutil.copytree(work / "dist-web" / "w", out / "w")
    subprocess.run(["python3", os.path.join(app, "pack_web.py"), str(work / "dist-web" / "wallet.html"), os.path.join(app, "app.js"), "release", str(out)], check=True)
    shutil.copy(os.path.join(app, "vendor", "jsqr.js"), out / "w" / "jsqr.js")
    return out


def test_the_app_creates_imports_sends_and_goes_back(live, files, tmp_path):  # noqa: F811
    e, node, _, _ = live
    asked = []

    def serve(route):
        p = route.request.url[len(ORIGIN) + 1:].split("?")[0]
        f = files / p
        if not f.is_file():
            asked.append("missing " + p)
            return route.fulfill(status=404)
        route.fulfill(path=str(f), content_type={"html": "text/html", "js": "text/javascript", "css": "text/css", "png": "image/png"}[p.rsplit(".", 1)[1]])

    def api(route):
        r = route.request
        req = urllib.request.Request(node + r.url[len(SEED):], data=r.post_data_buffer, method=r.method,
                                     headers={"Origin": ORIGIN, **({"Content-Type": "application/json"} if r.post_data_buffer else {})})
        try:
            a = urllib.request.urlopen(req, timeout=20)
        except urllib.error.HTTPError as x:
            a = x
        if a.headers.get("Access-Control-Allow-Origin") not in ("*", ORIGIN):
            asked.append("no CORS " + r.url)
        route.fulfill(status=a.status, body=a.read(), headers={k: v for k, v in a.headers.items() if k.lower() in ("content-type", "access-control-allow-origin")})

    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 360, "height": 740}, device_scale_factor=2, is_mobile=True, has_touch=True)
        ctx.route("**/*", lambda r: (asked.append("outside " + r.request.url), r.abort()))
        ctx.route(ORIGIN + "/**", serve)
        ctx.route("https://node1.artcoin.network/**", lambda r: r.abort())   # the mainnet before its launch
        ctx.route(SEED + "/**", api)
        w = ctx.new_page()
        errors = []
        w.on("pageerror", lambda x: errors.append(str(x)))
        w.on("console", lambda m: errors.append(m.text) if m.type == "error" and "404" not in m.text and "ERR_FAILED" not in m.text else None)
        w.add_init_script(BRIDGE)
        w.goto(ORIGIN + "/wallet.html")
        shot = lambda n: w.screenshot(path=os.path.join(os.environ["ANDROID_SHOTS"], n + ".png")) if os.environ.get("ANDROID_SHOTS") else None
        back = lambda: w.evaluate("artBack()")
        # (the test node is a regtest chain: the wallet's chain pin is told to expect it)
        w.evaluate("(c) => { PINNED_CHAINS.testnet = c; }", e.bc.chain_id)
        w.wait_for_selector("#s-welcome.on"); shot("1-welcome")
        assert w.evaluate("[document.getElementById('app').offsetWidth, document.getElementById('app').offsetHeight]") == [360, 740]
        assert w.query_selector(".webtop") is None
        assert back() is False                                             # the first screen: the app goes to the background

        w.click("[data-go=create]"); w.wait_for_selector("#s-create.on")
        assert "in this app only" in w.text_content("#s-create")
        assert back() is True and w.is_visible("#s-welcome.on")
        w.click("[data-go=create]")
        w.fill("#c-p1", PASSWORD); w.fill("#c-p2", PASSWORD); w.click("#c-go")
        w.wait_for_selector("#s-seed.on", timeout=30000); shot("2-phrase")
        assert w.evaluate("calls.filter(c => c[0] === 'secure').pop()") == ["secure", True]        # no screenshots of the phrase
        assert back() is True and w.is_visible("#s-seed.on")
        words = " ".join(w.eval_on_selector_all("#seedWords li", "l => l.map(x => x.textContent)"))
        w.check("#seedOk"); w.click("#seedDone"); w.wait_for_selector("#quiz")
        for bad in (True, False):                                          # two of the words are asked
            for lab, box in zip(w.query_selector_all("#quiz label"), w.query_selector_all("#quiz input")):
                box.fill("zebra" if bad else " " + words.split()[int(lab.text_content().split()[1]) - 1].upper())
            shot("2-quiz"); w.click("#quiz .btn.primary")
            assert w.is_visible("#quiz") is bad
        w.wait_for_selector("#s-home.on", timeout=20000)
        assert w.evaluate("S.address") == Wallet.from_seed_phrase("x", words).address
        w.wait_for_timeout(100)
        assert w.evaluate("calls.filter(c => c[0] === 'secure').pop()") == ["secure", False]
        assert "Mainnet" in w.text_content("#h-net")                       # a new wallet starts on the mainnet
        w.wait_for_function("() => document.getElementById('t-ast').textContent.includes('not started yet') || Date.now() / 1000 > MAINNET_LAUNCH", timeout=30000); shot("3-mainnet")
        w.evaluate("switchNetwork('testnet')"); w.wait_for_function("() => document.getElementById('h-net').textContent.includes('Testnet')")
        w.wait_for_selector(".tnet:not(.hidden)")

        w.evaluate("show('import'); prepPw('i')")                          # a wallet with coins
        w.fill("#i-secret", e.miner.private_key_hex + e.miner.rescue_commitment_hex); w.fill("#i-p1", PASSWORD); w.click("#i-go")
        wait_text(w, "#h-bal", "ART", 20)
        for _ in range(100):
            if w.evaluate("S.address") == e.miner.address and "0.00ART" != (w.text_content("#h-bal") or "").replace("₳", ""):
                break
            w.wait_for_timeout(100)
        shot("3-home")
        w.evaluate("copyAddr()")
        assert w.evaluate("calls.filter(c => c[0] === 'copy').pop()") == ["copy", e.miner.address, False]

        to = Wallet("to").address
        w.evaluate("show('send')")
        w.fill("#x-to", to); w.fill("#x-amt", "1.5"); shot("4-send")
        w.press("#x-amt", "Enter"); w.wait_for_selector("#s-review.on", timeout=20000); shot("5-review")
        w.click("#s-review .btn.primary"); w.wait_for_selector("#s-done.on", timeout=20000)
        for _ in range(100):
            if e.bc.get_balance(to):
                break
            w.wait_for_timeout(200)
        assert e.bc.get_balance(to) == 150_000_000
        # an invoice: made by one account, its link pasted (with the words of a chat around it) or scanned by the other
        payer, shop = e.miner.address, w.evaluate("getIndex().find(a => a !== S.address)")
        for step, how in enumerate(("paste", "scan")):
            w.evaluate("switchTo(%s)" % json.dumps(shop)); unlock(w, shop)
            w.evaluate("show('receive')"); w.click("[data-go=request]"); w.wait_for_selector("#s-request.on")
            w.fill("#rq-amt", "2.25"); w.fill("#rq-label", "Coffee & Co"); w.fill("#rq-msg", "Latte"); w.press("#rq-msg", "Enter")
            w.wait_for_selector("#s-invoice.on"); shot("6-invoice")
            w.click("#iv-link"); link = w.evaluate("calls.filter(c => c[0] === 'copy').pop()")[1]
            assert link.startswith("https://testnet-explorer.artcoin.network/pay?to=" + shop)
            w.click("#iv-uri"); uri = w.evaluate("calls.filter(c => c[0] === 'copy').pop()")[1]
            w.evaluate("switchTo(%s)" % json.dumps(payer)); unlock(w, payer)
            if how == "paste":
                w.evaluate("show('send')"); w.fill("#x-to", "Invoice: " + link + ".")
            else:
                w.evaluate(CAMERA, uri); w.wait_for_selector("#s-home.on"); w.click(".scan-top"); w.wait_for_selector("#s-send.on", timeout=15000)
                assert w.evaluate("tracks.every(t => t.readyState === 'ended')") and w.query_selector("#scan") is None
            w.wait_for_selector("#x-req:not(.hidden)"); shot("7-request-" + how)
            assert w.input_value("#x-amt") == "2.25" and "Coffee & Co" in w.text_content("#x-req")
            w.press("#x-amt", "Enter") if w.is_enabled("#x-amt") else w.click("#s-send .btn.primary")
            w.wait_for_selector("#s-review.on", timeout=20000)
            w.click("#s-review .btn.primary"); w.wait_for_selector("#s-done.on", timeout=20000)
            for _ in range(100):
                if e.bc.get_balance(shop) == 225_000_000 * (step + 1):
                    break
                w.wait_for_timeout(200)
            assert e.bc.get_balance(shop) == 225_000_000 * (step + 1)
        w.evaluate("show('home')"); w.evaluate("(u) => { let n = u; ArtApp.link = () => { const x = n; n = ''; return x; }; }", uri)     # tapped in another app
        w.wait_for_function("() => document.getElementById('s-send').classList.contains('on') && document.getElementById('x-amt').value === '2.25'")
        w.click("#x-max"); assert w.input_value("#x-amt") == "2.25"          # the request fixes the amount
        w.evaluate(CAMERA, "https://example.com/"); w.evaluate("show('send')"); w.click("#x-to + .scan-in")
        w.wait_for_function("() => document.querySelector('#scan p').textContent.startsWith('This is not an ArtCoin')"); shot("8-scan")
        assert back() is True and w.query_selector("#scan") is None and w.is_visible("#s-send.on")
        w.evaluate("() => { navigator.mediaDevices.getUserMedia = () => Promise.reject(new Error('denied')); }"); w.click("#x-to + .scan-in")
        w.wait_for_function("() => document.querySelector('#scan p').textContent.startsWith('The camera is not available')"); w.click("#scan button")
        for text, why in (("ART1abc", "not complete"), ("hello", "payment link")):
            w.fill("#x-to", text); w.fill("#x-amt", "1"); w.press("#x-amt", "Enter")
            w.wait_for_function("(t) => document.getElementById('x-err').textContent.includes(t)", arg=why)
        assert sorted(w.evaluate("Object.keys(NET_NODES)")) == ["mainnet", "testnet"]
        w.evaluate("openUrl('https://testnet-explorer.artcoin.network/')")
        assert ["open", "https://testnet-explorer.artcoin.network/"] in w.evaluate("calls")
        w.evaluate("show('receive')"); w.click("#q-copy + .btn"); assert w.evaluate("calls.filter(c => c[0] === 'share').pop()") == ["share", e.miner.address]
        # the fingerprint: turned on with the password, then it opens the wallet by itself; an error leaves the password
        w.evaluate("show('settings')"); shot("9-settings")
        assert w.query_selector("#st-sites:not(.hidden)") is None and "ArtCoin Wallet 1." in w.text_content("#s-settings")
        w.fill("#bio-pw", "wrong password"); w.click("#bio-go"); w.wait_for_function("() => document.getElementById('bio-err').textContent === 'Wrong password'")
        w.fill("#bio-pw", PASSWORD); w.click("#bio-go"); w.wait_for_function("() => document.getElementById('bio-go').textContent === 'Turn off'")
        w.locator("#bio-go").scroll_into_view_if_needed(); shot("9-settings2")
        w.evaluate("lock()"); w.wait_for_selector("#s-home.on", timeout=20000)
        w.evaluate("() => { window.fpError = 'Too many attempts'; lock(); }"); w.wait_for_function("() => document.getElementById('u-err').textContent === 'Too many attempts'"); shot("9-unlock")
        w.evaluate("() => { window.fpError = ''; }"); w.click("#u-bio"); w.wait_for_selector("#s-home.on", timeout=20000)
        w.evaluate("show('settings')"); w.click("#bio-go"); assert w.evaluate("ArtApp.bioState()") == "off"
        w.reload(); w.wait_for_selector("#s-home.on, #s-unlock.on", timeout=15000)
        assert w.evaluate("getIndex().length") == 2                        # both wallets are still there, encrypted
        assert e.miner.private_key_hex not in json.dumps(w.evaluate("Object.assign({}, localStorage)"))
        b.close()
    assert not asked and not errors, (asked, errors)
