"""A payment that waits for its block is off the balance at once (the wallet showed the old balance, and Max filled in more
than the node lets the address spend); an incoming one is named but not counted; both settle with the block."""
import pytest

from test_stress_assets import live  # noqa: F401
from test_wallet_connect_e2e import extension, PASSWORD  # noqa: F401
from test_wallet_slow_node_e2e import wait_text

pw = pytest.importorskip("playwright.sync_api")
ART = 100_000_000


def test_sent_art_leaves_the_balance_at_once(live, extension, tmp_path):  # noqa: F811
    from artcoin.wallet.wallet import Wallet
    e, node, _, _ = live
    bc, w1 = e.bc, Wallet("one")
    ok, msg = bc.add_transaction(e.miner.create_tx(bc, w1.address, 20.0, fee=0.001))
    assert ok, msg
    for _ in range(200):
        if bc.get_balance(w1.address):
            break
        __import__("time").sleep(0.1)
    assert bc.get_balance(w1.address) == 20 * ART
    hold = {"on": True}                                    # the test decides when the next block comes
    real = bc.create_candidate
    bc.create_candidate = lambda *a, **k: _empty(bc, real, hold, *a, **k)
    with pw.sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True, channel="chromium",
                                                   args=[f"--disable-extensions-except={extension}",
                                                         f"--load-extension={extension}"])
        try:
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
            w = ctx.new_page()
            w.set_viewport_size({"width": 360, "height": 600})
            errors = []
            w.on("pageerror", lambda x: errors.append(str(x)))
            w.goto(f"chrome-extension://{sw.url.split('/')[2]}/popup.html")
            w.evaluate("([u]) => { localStorage.setItem('aw_node_url', u); localStorage.setItem('aw_network', 'testnet'); }", [node])
            w.reload()
            w.click("[data-go=import]")
            w.wait_for_selector("#s-import.on")
            w.wait_for_timeout(100)
            w.fill("#i-secret", w1.private_key_hex + w1.rescue_commitment_hex)
            w.fill("#i-p1", PASSWORD)
            w.fill("#i-p2", PASSWORD)
            w.click("#i-go")
            w.wait_for_selector("#s-home.on", timeout=30000)
            wait_text(w, "#h-bal", "20.00", 15)
            wait_text(w, "#h-sub", "Available ₳20", 5)

            fee = 5_000
            for _ in range(2):
                ok, msg = bc.add_transaction(w1.create_tx(bc, e.miner.address, 1.0, fee=fee / ART))
                assert ok, msg
            ok, msg = bc.add_transaction(e.miner.create_tx(bc, w1.address, 5.0, fee=0.001))
            assert ok, msg
            w.reload()
            wait_text(w, "#h-sub", "sending ₳2.0001", 15)
            assert "Available ₳17.9999 " in w.text_content("#h-sub") and "receiving ₳5" in w.text_content("#h-sub")
            assert "18.00" in w.text_content("#h-bal")
            w.screenshot(path="/tmp/waiting.png")
            w.click("[data-go=send]")
            w.wait_for_selector("#s-send.on")
            assert "17.9999" in w.text_content("#x-avail")
            w.click("#x-max")
            assert 17.99 < float(w.input_value("#x-amt")) < 17.9999
            w.evaluate("home()")

            hold["on"] = False
            wait_text(w, "#h-sub", "Available ₳22.9999", 30)
            w.wait_for_timeout(300)
            assert "sending" not in w.text_content("#h-sub") and "receiving" not in w.text_content("#h-sub")
            assert not errors, errors
        finally:
            hold["on"] = False
            ctx.close()


def _empty(bc, real, hold, *a, **k):
    """A block template without the waiting payments while hold is on."""
    if not hold["on"]:
        return real(*a, **k)
    with bc._lock:
        keep, bc.pending_tx = list(bc.pending_tx), []
        try:
            return real(*a, **k)
        finally:
            bc.pending_tx = keep
