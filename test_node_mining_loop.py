"""ArtCoin -- network/node.py mining_loop background-thread tests (Step 6).

mining_loop() had 0% coverage -- it's the actual code path a running node
uses to mine continuously, so bugs here would only show up by actually
running a node, never in a unit test suite.
"""
import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import create_node


def _wait_until(pred, timeout=5.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred(): return True
        time.sleep(interval)
    return pred()


def test_mining_loop_actually_mines_and_submits_blocks():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w  = Wallet("nodeminer")
    m  = ArtMiner(w.address, verbose=False)
    mining_state = {"active": True}
    chain_ref = [bc]

    app, p2p_net, syncer, sync_fn, mining_loop = create_node(
        chain_ref, set(), w, m, mining_state, testnet=True)

    t = threading.Thread(target=mining_loop, daemon=True)
    t.start()
    try:
        assert _wait_until(lambda: bc.height >= 2, timeout=10.0), \
            f"mining_loop failed to mine at least 2 blocks in 10 seconds (height={bc.height})"
    finally:
        mining_state["active"] = False
        t.join(timeout=3.0)

    assert bc.is_valid()
    assert bc.get_balance(w.address) > 0
    try: p2p_net._server.close()
    except Exception: pass


def test_mining_loop_stops_when_flag_cleared():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w  = Wallet("nodeminer2")
    m  = ArtMiner(w.address, verbose=False)
    mining_state = {"active": True}
    chain_ref = [bc]

    app, p2p_net, syncer, sync_fn, mining_loop = create_node(
        chain_ref, set(), w, m, mining_state, testnet=True)

    t = threading.Thread(target=mining_loop, daemon=True)
    t.start()
    _wait_until(lambda: bc.height >= 1, timeout=10.0)
    mining_state["active"] = False
    t.join(timeout=3.0)
    assert not t.is_alive(), "mining_loop did not stop even after active=False"
    try: p2p_net._server.close()
    except Exception: pass


def test_mine_start_stop_endpoints_control_the_loop():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w  = Wallet("nodeminer3")
    m  = ArtMiner(w.address, verbose=False)
    mining_state = {"active": False}
    chain_ref = [bc]

    app, p2p_net, syncer, sync_fn, mining_loop = create_node(
        chain_ref, set(), w, m, mining_state, testnet=True)
    app.config["TESTING"] = True
    client = app.test_client()

    r1 = client.post("/node/mine/start")
    assert r1.get_json().get("ok") is not False
    assert mining_state["active"] is True

    r2 = client.post("/node/mine/stop")
    assert mining_state["active"] is False
    try: p2p_net._server.close()
    except Exception: pass
