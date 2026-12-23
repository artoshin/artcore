"""A validator's later stake on itself is listed in the wallet with an Unstake button (it was only part of a total, with
"You are not staking yet" under it); the registration stake is named separately. The real extension, a regtest node."""
import pytest

from artcoin.core.regtest import do_action
from test_stress_assets import live  # noqa: F401
from test_validator_lifecycle import _register_validator
from test_wallet_connect_e2e import extension, PASSWORD  # noqa: F401
from test_wallet_slow_node_e2e import wait_text

pw = pytest.importorskip("playwright.sync_api")


def test_own_stake_can_be_unstaked_and_the_validator_stays(live, extension, tmp_path):  # noqa: F811
    e, node, _, _ = live
    me = e.miner.address
    with e.bc._lock:
        _register_validator(e.bc, e.miner, name="mine-v")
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
            w.fill("#i-secret", e.miner.private_key_hex + e.miner.rescue_commitment_hex)
            w.fill("#i-p1", PASSWORD)
            w.fill("#i-p2", PASSWORD)
            w.click("#i-go")
            w.wait_for_selector("#s-home.on", timeout=30000)
            wait_text(w, "#h-bal", "ART", 15)

            def staking():
                w.reload()
                w.wait_for_selector("#s-home.on", timeout=15000)
                w.click("#t-ast [data-go=stake]")
                w.wait_for_selector("#s-stake.on")

            staking()                                   # only the registration stake: no button, no "not staking"
            wait_text(w, "#k-list", "registration stake", 15)
            assert w.locator("#k-list [data-unstake]").count() == 0 and "not staking" not in w.text_content("#k-list")

            with e.bc._lock:
                ok, msg = do_action(e.bc, me, e.miner.stake_tx(e.bc, me, 50))
                assert ok, msg
            staking()
            wait_text(w, "#k-list", "(yours)", 15)
            wait_text(w, "#k-staked", "own validator stake", 5)
            w.screenshot(path="/tmp/own_stake.png")
            w.click("#k-list [data-unstake]")
            w.wait_for_selector("#s-stakeamt.on")
            assert w.text_content("#sa-title") == "Unstake" and "50" in w.text_content("#sa-avail")
            w.fill("#sa-amt", "20")
            w.click("#sa-go")
            w.wait_for_selector("#s-done.on", timeout=15000)
            for _ in range(100):
                if e.bc.registry.staker_balances[me].get(me) == 30.0:
                    break
                w.wait_for_timeout(100)
            v = e.bc.registry.get_info(me)
            assert e.bc.registry.staker_balances[me].get(me) == 30.0 and not v.exited and v.active
            assert not errors, errors
        finally:
            ctx.close()
