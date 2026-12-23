"""The wallet replaces a stored OLD DEFAULT node with the network's own address; a node the user entered stays."""
import pytest

from test_wallet_connect_e2e import extension  # noqa: F401

pw = pytest.importorskip("playwright.sync_api")
OLD, SEED = "https://artcoinexplorer.vercel.app", "http://149.28.21.138"
MAIN, TEST = "https://node1.artcoin.network", "https://seed1.artcoin.network"
EXPL = "https://testnet-explorer.artcoin.network"
OWN = "http://localhost:5001"


def test_old_default_nodes_are_replaced(extension, tmp_path):  # noqa: F811
    with pw.sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True, channel="chromium",
                                                   args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}"])
        try:
            sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=20000)
            w = ctx.new_page()
            url = f"chrome-extension://{sw.url.split('/')[2]}/popup.html"

            def after(**ls):
                w.goto(url)
                w.evaluate("(o) => { localStorage.clear(); for (const k in o) localStorage.setItem(k, o[k]); }", ls)
                w.reload()
                return w.evaluate("[getNodeUrl(), nodeFor('mainnet'), nodeFor('testnet')]")

            assert after() == [MAIN, MAIN, TEST]                                              # a fresh install starts on the mainnet
            assert after(aw_network="testnet", aw_node_url=OLD, aw_node_mainnet=OLD, aw_node_testnet=OLD) == [TEST, MAIN, TEST]
            assert after(aw_network="testnet", aw_node_url=SEED + "/", aw_node_testnet=SEED) == [TEST, MAIN, TEST]
            assert after(aw_network="testnet", aw_node_url=EXPL, aw_node_testnet=EXPL) == [TEST, MAIN, TEST]
            assert after(aw_network="mainnet", aw_node_url=OLD) == [MAIN, MAIN, TEST]
            assert after(aw_network="testnet", aw_node_url=OWN, aw_node_testnet=OWN, aw_node_mainnet=OLD) == [OWN, MAIN, OWN]
            assert after(aw_network="testnet", aw_node_url=OLD, aw_node_testnet=OWN) == [OWN, MAIN, OWN]
            assert after(aw_network="testnet", aw_node_url=OLD, aw_contacts="{}") and w.evaluate("localStorage.getItem('aw_contacts')") == "{}"
        finally:
            ctx.close()
