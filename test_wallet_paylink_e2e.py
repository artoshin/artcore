"""The full web wallet (wallet/artcoin-wallet.html): a pasted payment link fills the Send form and is paid with its invoice."""
import os
import time

import pytest

from artcoin.wallet.wallet import Wallet
from test_stress_assets import live  # noqa: F401  (a regtest node that mines a block every second)

pw = pytest.importorskip("playwright.sync_api")
HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wallet", "artcoin-wallet.html")


def test_a_payment_link_fills_the_form_and_is_paid(live):  # noqa: F811
    e, node, _, _ = live
    to, exp = Wallet("shop").address, int(time.time()) + 3600
    link = f"https://testnet-explorer.artcoin.network/pay?to={to}&amount=2.25&label=Coffee%20%26%20Co&invoice=INV-7K2QH9MA&exp={exp}&net=testnet"
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        w = b.new_page()
        errors = []
        w.on("pageerror", lambda x: errors.append(str(x)))
        w.route(node + "/full", lambda r: r.fulfill(path=HTML, content_type="text/html"))
        w.goto(node + "/full")
        w.evaluate("([a, k, r, c]) => { localStorage.setItem(LS_NETWORK, 'testnet'); PINNED_CHAINS.testnet = c; "
                   "session = { address: a, privHex: k, pubHex: r, balance: null, nfts: [] }; }",
                   [e.miner.address, e.miner.private_key_hex, e.miner.public_key_hex, e.bc.chain_id])
        put = lambda t: w.evaluate("async (t) => { $('sendMsg').textContent = ''; $('sendToAddr').value = t; const ok = await applyPayText(); return [ok, $('sendToAddr').value, $('sendAmount').value, $('sendMemo').value, $('sendMsg').textContent]; }", t)
        ok, addr, amount, memo, msg = put("Invoice: " + link + ".")
        assert (ok, addr, amount, memo) == (True, to, "2.25", "INV-7K2QH9MA") and "Coffee & Co" in msg
        assert put(link.replace("net=testnet", "net=mainnet"))[0] is False
        assert "expired" in put(link.replace(str(exp), "1700000000"))[4]
        assert put("my address " + to + ",")[:2] == [True, to]
        assert w.evaluate("([a, l]) => [pastedAddress(a + '.'), pastedAddress('https://x.example/address/' + a), pastedAddress(l) === a]", [to, link]) == [to, to, False]
        w.evaluate("(t) => { $('sendToAddr').value = t; sendArt(); }", link)
        w.wait_for_selector("#dlg[open]")
        w.click("#dlgAct button:not(.secondary)")
        for _ in range(100):
            if e.bc.get_balance(to):
                break
            w.wait_for_timeout(200)
        assert e.bc.get_balance(to) == 225_000_000, w.evaluate("$('sendMsg').textContent")
        b.close()
    assert not errors, errors
