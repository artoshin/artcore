"""Importing a seed phrase in the extension: a phrase made by an earlier version opens the address it always had, a new one the
standard address, one used in both versions both; without an answer from the node the wallet asks instead of guessing."""
import pytest

from artcoin.wallet.wallet import Wallet
from test_wallet_connect_e2e import extension, PASSWORD  # noqa: F401
from test_wallet_slow_node_e2e import wait_text

pw = pytest.importorskip("playwright.sync_api")
NODE = "http://127.0.0.1:59999"


@pytest.fixture
def popup(extension, tmp_path):  # noqa: F811
    used, down = set(), {"on": False}

    def answer(route):
        path = route.request.url[len(NODE):].split("?")[0]
        if down["on"]:
            return route.abort()
        if path.startswith("/address/") and path.count("/") == 2:
            a = path.split("/")[2]
            return route.fulfill(json={"address": a, "balance": 0, "tx_count": int(a in used), "nonce": 0, "next_nonce": 1,
                                       "nft_count": 0, "nfts": [], "txs": [], "breakdown": {"utxo": 0}, "chain_id": "547dae78dc7dtest"})
        return route.fulfill(status=404, json={"error": "not found"})

    with pw.sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True, channel="chromium",
                                                   args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}"])
        sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=20000)
        w = ctx.new_page()
        w.route(NODE + "/**", answer)
        w.goto(f"chrome-extension://{sw.url.split('/')[2]}/popup.html")
        w.evaluate("([u]) => { localStorage.setItem('aw_node_url', u); localStorage.setItem('aw_network', 'testnet'); }", [NODE])
        w.reload()

        def run(phrase, kind="auto"):
            w.evaluate("show('import')")
            w.evaluate("prepPw('i')")
            w.fill("#i-secret", phrase)
            w.select_option("#i-scheme", kind)
            w.fill("#i-p1", PASSWORD)
            if w.is_visible("#i-p2"):
                w.fill("#i-p2", PASSWORD)
            w.click("#i-go")
        yield w, run, used, down
        ctx.close()


def stored(w):
    return set(w.evaluate("getIndex()"))


def test_the_node_tells_which_version_made_the_phrase(popup):
    w, run, used, down = popup
    std = Wallet("x"); old = Wallet.from_seed_phrase("x", std.seed_phrase, scheme="v2")
    addr = lambda: w.evaluate("S && S.address")

    down["on"] = True                                   # no answer: nothing is imported
    run(std.seed_phrase)
    wait_text(w, "#i-err", "did not answer", 20)
    assert stored(w) == set()
    down["on"] = False

    used.add(old.address)                               # an earlier wallet's phrase
    run(std.seed_phrase)
    w.wait_for_selector("#s-home.on", timeout=20000)
    assert addr() == old.address and stored(w) == {old.address}
    sec = w.evaluate("async ([a, p]) => parseSecret(await decryptSecret(p, getWalletRec(a)))", [old.address, PASSWORD])
    assert sec["scheme"] == "v2" and sec["priv"] == old.private_key_hex

    fresh = Wallet("y")                                 # never used: the standard address
    run(fresh.seed_phrase)
    for _ in range(100):
        if addr() == fresh.address:
            break
        w.wait_for_timeout(100)
    assert addr() == fresh.address
    sec = w.evaluate("async ([a, p]) => parseSecret(await decryptSecret(p, getWalletRec(a)))", [fresh.address, PASSWORD])
    assert sec["scheme"] == "bip44" and sec["priv"] == fresh.private_key_hex

    both = Wallet("z"); both_old = Wallet.from_seed_phrase("z", both.seed_phrase, scheme="v2")
    used |= {both.address, both_old.address}            # used in both: both accounts appear
    run(both.seed_phrase)
    for _ in range(100):
        if addr() == both.address:
            break
        w.wait_for_timeout(100)
    assert {both.address, both_old.address} <= stored(w)


def test_a_new_wallet_is_standard_and_its_phrase_restores_it_everywhere(popup):
    w, run, used, down = popup
    got = w.evaluate("async () => { const x = await phraseWallet(entropyToMnemonic(randomHex(16)), 'bip44'); return [x.seed, x.address, x.priv]; }")
    p = Wallet.from_seed_phrase("p", got[0])
    assert [p.address, p.private_key_hex] == got[1:]
