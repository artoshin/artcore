"""Wallet connect end to end: the real Chrome extension (apps/wallet-extension/dist), a dApp page that uses the SDK browser
bundle (apps/sdk/examples/demo-dapp), and a regtest node. Skipped without Playwright + Chromium or without the builds
(cd apps/sdk && npm install && npm run build)."""
import functools
import http.server
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.request

import pytest

from test_stress_assets import live  # noqa: F401  (the regtest node fixture)

ROOT = os.path.dirname(os.path.abspath(__file__))
SDK = os.path.join(ROOT, "apps", "sdk")
PASSWORD = "correct horse 42"

pw = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.skipif(not os.path.isfile(os.path.join(SDK, "dist", "artcoin-sdk.js")),
                                reason="the SDK browser bundle is missing (cd apps/sdk && npm install && npm run build)")


@pytest.fixture
def extension(tmp_path):
    """The extension, built by its own make.sh into a temporary copy (the packaging test removes apps/.../dist)."""
    src = os.path.join(ROOT, "apps", "wallet-extension")
    dst = tmp_path / "ext"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("dist"))
    subprocess.run(["sh", "make.sh", os.path.join(ROOT, "wallet", "artcoin-wallet.html")], cwd=dst, check=True,
                   stdout=subprocess.DEVNULL)
    return str(dst / "dist")


@pytest.fixture
def site():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=SDK)
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/examples/demo-dapp/index.html"
    srv.shutdown()


def node_tx(url, h, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        try:
            d = json.load(urllib.request.urlopen(f"{url}/tx/{h}"))
            if "block_idx" in d:
                return d
        except Exception:
            pass
        time.sleep(0.4)
    raise AssertionError(f"tx {h} not confirmed")


def test_dapp_connects_sends_signs_and_is_refused_after_disconnect(live, site, extension, tmp_path):  # noqa: F811
    e, url, _, _ = live
    EXT = extension
    key = e.miner.private_key_hex + e.miner.rescue_commitment_hex
    bob = e.bob.address
    with pw.sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True, channel="chromium",
                                                   args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"])
        try:
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
            ext_id = sw.url.split("/")[2]

            # 1. the wallet: point it at the regtest node, import the funded key
            w = ctx.new_page()
            w.goto(f"chrome-extension://{ext_id}/popup.html")
            w.evaluate("([u]) => { localStorage.setItem('aw_node_url', u); localStorage.setItem('aw_network', 'testnet'); }", [url])
            w.reload()
            w.wait_for_selector("#s-welcome.on")
            w.click("[data-go=import]")
            w.wait_for_selector("#s-import.on")
            w.wait_for_timeout(100)                     # the screen focuses its first field after 30 ms
            w.fill("#i-secret", key)
            w.fill("#i-p1", PASSWORD)
            w.fill("#i-p2", PASSWORD)
            w.click("#i-go")
            try:
                w.wait_for_selector("#s-home.on", timeout=30000)
            except Exception:
                raise AssertionError("import failed: " + w.text_content("#i-err") + " | " + w.evaluate("document.querySelector('.scr.on').id"))

            # 2. the dApp, before connecting: no accounts, sending is refused
            d = ctx.new_page()
            d.goto(site)
            d.wait_for_function("window.artcoin && window.artcoin.isArtcoin")
            assert d.evaluate("artcoin.request({method: 'art_accounts'})") == []
            assert d.evaluate("artcoin.request({method: 'art_chainId'})") == e.bc.chain_id
            err = d.evaluate("""artcoin.request({method: 'art_sendTransaction', params: {recipient: 'x', amount: 1}})
                                .then(() => null, (x) => x.code)""")
            assert err == 4100

            def approve(click, fill_password=False, expect_title=None, reject=False, check=None):
                d.evaluate("document.getElementById('out').textContent = ''")
                with ctx.expect_page(timeout=15000) as pi:
                    d.click(click)
                a = pi.value
                a.wait_for_load_state()
                a.wait_for_selector("#q-yes")
                if expect_title:
                    a.wait_for_function("(t) => document.getElementById('q-title').textContent === t", arg=expect_title)
                if os.environ.get("ARTCOIN_SHOTS"):            # pictures of the approval window, for a look at the UI
                    a.wait_for_timeout(300)
                    a.screenshot(path=os.path.join(os.environ["ARTCOIN_SHOTS"], click.strip("#") + ".png"))
                if check:
                    check(a)
                if reject:
                    a.close()
                    return
                if fill_password:
                    a.wait_for_selector("#q-lock:not(.hidden)")
                    a.fill("#q-pass", PASSWORD)
                a.click("#q-yes")

            # 3. connect
            approve("#connect", expect_title="Connect")
            d.wait_for_function("document.getElementById('addr').textContent.startsWith('ART1')")
            assert d.text_content("#addr") == e.miner.address
            assert d.evaluate("artcoin.request({method: 'art_accounts'})") == [e.miner.address]

            # 4. send 1.5 ART. The approval shows the WHOLE recipient address (in groups of 4), and since a contact of this
            # browser starts and ends like it (address poisoning), a DANGER warning (review of release67)
            fake = bob[:10] + ("0" if bob[10] != "0" else "1") * (len(bob) - 14) + bob[-4:]
            w.evaluate("([f]) => localStorage.setItem('aw_contacts', JSON.stringify({[f]: 'Bob'}))", [fake])
            d.fill("#to", bob)
            d.fill("#amt", "1.5")
            before = e.bc.get_balance(bob)

            def shows_full_address_and_danger(a):
                a.wait_for_selector("#q-warn:not(.hidden)")
                rows = a.text_content("#q-rows").replace(" ", "")
                assert bob in rows, rows
                warn = a.text_content("#q-warn")
                assert warn.startswith("DANGER") and "Bob" in warn, warn
            approve("#send", expect_title="Send ART", check=shows_full_address_and_danger)
            d.wait_for_function("document.getElementById('out').textContent.includes('hash')", timeout=30000)
            h = json.loads(d.text_content("#out"))["hash"]
            t = node_tx(url, h)
            assert t["tx_type"] == "transfer" and t["amount"] == 150_000_000 and t["recipient"] == bob
            assert e.bc.get_balance(bob) == before + 150_000_000

            # 5. register an ArtName with the wallet LOCKED: the approval window asks for the password
            w.evaluate("chrome.storage.session.remove('s')")
            d.fill("#name", "dappgallery")
            approve("#reg", fill_password=True, expect_title="Register an ArtName")
            d.wait_for_function("document.getElementById('out').textContent.includes('hash')", timeout=30000)
            h = json.loads(d.text_content("#out"))["hash"]
            assert node_tx(url, h)["tx_type"] == "name_register"

            # 6. sign a message (verified in the page with the SDK)
            approve("#sign", expect_title="Sign a message")
            d.wait_for_function("document.getElementById('out').textContent.includes('verified')")
            r = json.loads(d.text_content("#out"))
            assert r["verified"] is True and r["address"] == e.miner.address

            # 7. closing the approval window rejects
            d.fill("#amt", "2")
            approve("#send", reject=True)
            d.wait_for_function("document.getElementById('out').textContent.startsWith('Error 4001')")

            # 8. a bad request never reaches the user
            bad = d.evaluate("""artcoin.request({method: 'art_sendTransaction', params: {tx_type: 'shield_deposit'}})
                                .then(() => null, (x) => [x.code, x.message])""")
            assert bad[0] == -32602 and "shield_deposit" in bad[1]

            # 8b. a batch shows every receiver; a memo the window cannot read never reaches the user; a multisig approval shows
            # what it pays (the transaction only names the proposal)
            def ask(params, check):
                with ctx.expect_page(timeout=15000) as pi:
                    d.evaluate("(p) => { window.last = artcoin.request({method: 'art_sendTransaction', params: p}).then(() => 0, (x) => x.message); }", params)
                a = pi.value
                a.wait_for_load_state()
                if check:
                    a.wait_for_selector("#q-warn:not(.hidden)")
                    check(a.text_content("#q-rows").replace(" ", ""), a.text_content("#q-warn"))
                    a.close()
                return d.evaluate("window.last")

            def batch(rows, warn):
                assert bob in rows and e.carol.address in rows and "₳2" in rows, rows
                assert warn.startswith("DANGER: Entry 1") and "1 of the addresses" in warn, warn
            outs = [{"to": bob, "amount": 2 * 10 ** 8}, {"to": e.carol.address, "amount": 5}]
            ask({"tx_type": "art_multisend", "amount": 2 * 10 ** 8 + 5, "memo": json.dumps({"outputs": outs})}, batch)
            hidden = ' {"asset":"0011223344556677","to":"' + bob + '","amount":5}'
            ask({"tx_type": "token_transfer", "memo": hidden}, lambda rows, warn: (_ for _ in ()).throw(AssertionError(rows)) if bob not in rows else None)
            assert "must be a JSON object" in ask({"tx_type": "token_transfer", "memo": "[1]"}, None)

            ms = e.miner.asset_tx(e.bc, "msig_create", {"owners": [e.miner.address, bob], "threshold": 2})
            e.step([ms])
            mid = ms.tx_hash()[:16]
            e.step([e.miner.asset_tx(e.bc, "msig_deposit", {"msig": mid, "amount": 7 * 10 ** 8}, 7 * 10 ** 8)])
            prop = e.bob.asset_tx(e.bc, "msig_propose", {"msig": mid, "to": bob, "amount": 7 * 10 ** 8})
            e.step([prop])

            def pays(rows, warn):
                assert bob in rows and "₳7" in rows and warn.startswith("DANGER"), (rows, warn)
            ask({"tx_type": "msig_approve", "memo": json.dumps({"proposal": prop.tx_hash()[:16]})}, pays)

            # 9. disconnect: accounts are gone and sending is refused again
            d.click("#disconnect")
            d.wait_for_function("document.getElementById('out').textContent === 'disconnected'")
            assert d.evaluate("artcoin.request({method: 'art_accounts'})") == []
            assert d.evaluate("artcoin.request({method: 'art_signMessage', params: {message: 'x'}}).then(() => 0, (x) => x.code)") == 4100
        finally:
            ctx.close()
