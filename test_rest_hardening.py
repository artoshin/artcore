"""REST layer: garbage query params -> 200 (not 500); requests take the chain lock;
X-Forwarded-For is only trusted when explicitly enabled."""
import sys, os, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.explorer.server import create_explorer
from artcoin.wallet.wallet import Wallet


def _client():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("m")
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    app = create_explorer([bc])
    app.config["TESTING"] = True
    return bc, w, app.test_client()


def test_garbage_and_negative_query_params_do_not_crash():
    bc, w, c = _client()
    for url in ("/chain?size=abc", "/chain?offset=-5", "/chain?size=-1", "/nfts?limit=zzz",
                "/holders?limit=x", "/holders?limit=-3", "/fee?size=NaN", "/chain?size=99999999999999999999"):
        r = c.get(url)
        assert r.status_code == 200, (url, r.status_code)
    assert len(c.get("/chain?size=2").get_json()["blocks"]) == 2


def test_address_endpoint_reports_next_nonce_including_the_mempool():
    bc, w, c = _client()
    d = Wallet("d").address
    assert bc.add_transaction(w.create_tx(bc, d, 1.0))[0]
    assert bc.add_transaction(w.create_tx(bc, d, 1.0))[0]
    j = c.get(f"/address/{w.address}").get_json()
    assert j["nonce"] == 0 and j["next_nonce"] == 3


def test_rest_requests_wait_for_the_chain_lock():
    bc, w, c = _client()
    started, done = threading.Event(), []
    def hold():
        with bc._lock:
            started.set()
            time.sleep(0.4)
    t = threading.Thread(target=hold); t.start(); started.wait()
    t0 = time.time()
    assert c.get("/stats").status_code == 200
    done.append(time.time() - t0)
    t.join()
    assert done[0] >= 0.3          # it really waited for the writer


def _node_ip_seen(monkeypatch, trust):
    from artcoin.network.node import _build_rest
    from artcoin.miner.miner import ArtMiner
    from flask import request
    if trust:
        monkeypatch.setenv("ARTCOIN_TRUST_PROXY", "1")
    else:
        monkeypatch.delenv("ARTCOIN_TRUST_PROXY", raising=False)
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("m")
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), {"active": False}, testnet=True)
    app.add_url_rule("/_ip", "ip_probe", lambda: request.remote_addr)
    r = app.test_client().get("/_ip", headers={"X-Forwarded-For": "203.0.113.9"},
                              environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
    return r.get_data(as_text=True)


def test_forwarded_for_is_ignored_unless_the_proxy_is_trusted(monkeypatch):
    assert _node_ip_seen(monkeypatch, trust=False) == "127.0.0.1"     # spoofing does nothing
    assert _node_ip_seen(monkeypatch, trust=True) == "203.0.113.9"    # behind Caddy it is honoured


def test_node_can_stop_its_own_mining_and_still_serve_external_miners():
    """`GET /node/mine/stop` turns the node's built-in miner off; the node keeps running and an external
    (standalone) miner can still fetch candidates and submit blocks -- so stopping the built-in miner
    does NOT stop miner #2 (killing the whole node process does)."""
    from artcoin.network.node import _build_rest
    from artcoin.miner.miner import ArtMiner
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("m")
    state = {"active": True}
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), state, testnet=True)
    c = app.test_client()
    assert c.post("/node/mine/stop", environ_overrides={"REMOTE_ADDR": "127.0.0.1"}).status_code == 200
    assert state["active"] is False
    ext = Wallet("external")
    cand = c.get(f"/mine/candidate?miner={ext.address}")
    assert cand.status_code == 200 and cand.get_json()["index"] == 1
    assert c.post("/node/mine/start", environ_overrides={"REMOTE_ADDR": "127.0.0.1"}).status_code == 200
    assert state["active"] is True
