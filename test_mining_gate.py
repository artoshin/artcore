"""A node must not mine before it has the network's chain.

Testnet regression: a second node started with an empty database began mining 0.5 s after it started syncing. Its
genesis-era difficulty fell to the floor (ASERT, genesis timestamp hours old), it found hundreds of easy blocks of its
own within minutes, forked deeper than MAX_REORG_DEPTH and could never return to the real chain. The node's miner and
/mine/candidate now wait until no peer is ahead (network/sync.py MiningGate).
"""
import sys, os, time, socket, threading, contextlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import create_node
from artcoin.network.p2p import P2PNetwork
from artcoin.network.sync import MiningGate


def _wait_until(pred, timeout=10.0, interval=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(interval)
    return pred()


def _free_port():
    # REST port p and P2P port p + 1000 must both be free
    for _ in range(50):
        with contextlib.closing(socket.socket()) as s:
            s.bind(("127.0.0.1", 0))
            p = s.getsockname()[1]
        if p + 1000 >= 65535:
            continue
        try:
            with contextlib.closing(socket.socket()) as s2:
                s2.bind(("127.0.0.1", p + 1000))
            return p
        except OSError:
            continue
    raise RuntimeError("no free port pair")


class FakeNet:
    def __init__(self, best=-1, n=0):
        self.best, self.n = best, n

    def best_peer_height(self):
        return self.best, self.n


class FakeChain:
    def __init__(self, h):
        self.height = h


# -- the gate itself ----------------------------------------------------------------

def test_gate_waits_while_a_peer_is_ahead_and_opens_when_caught_up():
    c, net = FakeChain(10), FakeNet(best=500, n=2)
    g = MiningGate([c], net, solo=False)
    ready, why = g.check()
    assert not ready and "10 of 500" in why
    c.height = 500
    assert g.check() == (True, "")


def test_gate_without_peers_mines_only_when_started_solo():
    assert MiningGate([FakeChain(0)], FakeNet(), solo=True).check() == (True, "")
    ready, why = MiningGate([FakeChain(0)], FakeNet(), solo=False).check()
    assert not ready and "peer" in why


def test_gate_ignores_a_peer_that_claims_more_but_sends_nothing():
    c, net = FakeChain(10), FakeNet(best=10_000, n=1)
    g = MiningGate([c], net, solo=False)
    assert not g.check()[0]
    g._last_progress -= MiningGate.STALL_SECS + 1
    assert g.check() == (True, "")
    c.height = 11                                     # progress resets the stall clock: wait again
    assert not g.check()[0]


class _Tip:
    def __init__(self, ts):
        self.timestamp = ts


class OldChain(FakeChain):
    """A chain whose tip block is `age` seconds old."""
    def __init__(self, h, age):
        super().__init__(h)
        self.chain = [_Tip(time.time() - age)]


def test_gate_never_races_ahead_on_an_old_tip_when_a_slow_peer_is_far_ahead():
    """Testnet, block 52671: the seed ran out of memory and sent nothing for minutes; a node that had been off overnight
    (tip 16 h old, ASERT eased) fell back to mining its own branch and found 5,900 blocks -- past the finality depth."""
    from artcoin.core import constants as C
    c, net = OldChain(52690, age=16 * 3600), FakeNet(best=56834, n=1)
    g = MiningGate([c], net, solo=False)
    for _ in range(3):                                # stall after stall: never opens
        g._last_progress -= MiningGate.STALL_SECS + 1
        g._searched = True
        ready, why = g.check()
        assert not ready and "waiting for peers" in why
    c.chain = [_Tip(time.time() - (MiningGate.OLD_TIP_BLOCKS - 1) * C.BLOCK_TIME)]    # recent tip: fallback as before
    g._last_progress -= MiningGate.STALL_SECS + 1
    assert g.check() == (True, "")


def test_gate_falls_back_on_an_old_tip_when_the_peer_is_only_a_few_blocks_ahead():
    c, net = OldChain(100, age=16 * 3600), FakeNet(best=100 + MiningGate.FALLBACK_GAP, n=1)
    g = MiningGate([c], net, solo=False)
    g._last_progress -= MiningGate.STALL_SECS + 1
    g._searched = True
    assert g.check() == (True, "")


def test_peer_heights_come_from_handshake_inv_and_blocks():
    net = P2PNetwork("127.0.0.1", _free_port(), chain_ref=[FakeChain(0)], testnet=True)

    class P:
        connected = handshaked = True
        best_height = -1
    p = P()
    net._note_height(p, 7)
    net._note_height(p, 3)                            # never goes down
    net._note_height(p, True)                         # junk ignored
    net._note_height(p, "99")
    assert p.best_height == 7
    net.peers = {"x": p}
    assert net.best_peer_height() == (7, 1)
    p.handshaked = False
    assert net.best_peer_height() == (-1, 0)


# -- the node ------------------------------------------------------------------------

def _node(peers, port=0, active=True):
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("gate-miner")
    m = ArtMiner(w.address, verbose=False)
    state = {"active": active}
    app, p2p, syncer, sync_fn, loop = create_node([bc], set(peers), w, m, state, testnet=True, port=port)
    return bc, w, m, state, app, p2p, syncer, sync_fn, loop


def test_node_with_unreachable_peer_does_not_mine_and_refuses_candidates():
    bc, w, m, state, app, p2p, _s, _f, loop = _node({"127.0.0.1:1"})
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    try:
        time.sleep(1.5)
        assert bc.height == 0, "a node with a configured but unreachable peer mined on its own"
        app.config["TESTING"] = True
        r = app.test_client().get(f"/mine/candidate?miner={w.address}")
        assert r.status_code == 503 and "not synced" in r.get_json()["error"]
    finally:
        state["active"] = False
        t.join(timeout=3)


def test_solo_node_mines_and_serves_candidates():
    bc, w, m, state, app, p2p, _s, _f, loop = _node(set())
    app.config["TESTING"] = True
    r = app.test_client().get(f"/mine/candidate?miner={w.address}")
    assert r.status_code == 200 and r.get_json()["index"] == 1
    t = threading.Thread(target=loop, daemon=True)
    t.start()
    try:
        assert _wait_until(lambda: bc.height >= 2)
    finally:
        state["active"] = False
        t.join(timeout=3)


def test_mine_start_runs_the_loop_of_a_node_started_with_no_mine():
    bc, w, m, state, app, p2p, _s, _f, loop = _node(set(), active=False)
    app.config["TESTING"] = True
    assert app.test_client().post("/node/mine/start").get_json()["ok"] is True
    try:
        assert _wait_until(lambda: bc.height >= 2), "/node/mine/start did not start mining"
    finally:
        app.test_client().post("/node/mine/stop")
        t = state.get("_thread")
        if t:
            t.join(timeout=3)


def test_fresh_node_syncs_before_it_mines_and_never_forks():
    RegtestConfig.apply()
    # node A: the network, 40 blocks
    bc_a = Blockchain(testnet=True)
    wa = Wallet("net")
    for _ in range(40):
        assert bc_a.submit_block(mine_instant(bc_a, wa.address))[0]
    pa = _free_port()
    net_a = P2PNetwork("127.0.0.1", pa + 1000, chain_ref=[bc_a], testnet=True)
    net_a.start_server()

    # node B: empty database, mining switched on from the first second, peer = A
    pb = _free_port()
    bc, w, m, state, app, p2p, syncer, sync_fn, loop = _node({f"127.0.0.1:{pa}"}, port=pb)
    mined_at = []
    real_mine = m.mine

    def spy(cand, *a, **k):
        mined_at.append(cand.index)
        return real_mine(cand, *a, **k)
    m.mine = spy
    p2p.start_server()
    state["_start"]()
    sync_fn()
    try:
        assert _wait_until(lambda: bc.height >= 41, timeout=20.0), f"B stuck at {bc.height}"
        assert [b.hash for b in bc.chain[:41]] == [b.hash for b in bc_a.chain[:41]], "B forked off A's chain"
        assert mined_at and min(mined_at) >= 41, f"B mined before it was synced (candidates at {sorted(set(mined_at))[:5]})"
    finally:
        state["active"] = False
        t = state.get("_thread")
        if t:
            t.join(timeout=3)
        syncer.stop()
        for n in (net_a, p2p):
            try:
                n._server.close()
            except Exception:
                pass


def test_a_stall_first_asks_for_a_deep_fork_search_then_mines():
    """Testnet block 219: two miners found a block in the same second; the peers' heavier branch never connected and
    the node mined on its own fork after every stall. A stall now first asks the peers for their branch from far below
    the tip and waits FORK_SEARCH_SECS more before it mines on its own chain."""
    class SearchNet(FakeNet):
        calls = 0

        def request_fork_search(self):
            SearchNet.calls += 1
            return "block #226: Orphan block"
    c, net = FakeChain(226), SearchNet(best=336, n=1)
    g = MiningGate([c], net, solo=False)
    g._last_progress -= MiningGate.STALL_SECS + 1
    ready, why = g.check()
    assert not ready and "fork" in why and SearchNet.calls == 1
    assert not g.check()[0]                                        # still within the search window
    g._last_progress -= MiningGate.FORK_SEARCH_SECS + 1
    assert g.check() == (True, "") and SearchNet.calls == 1        # one search per stall, then mine
    c.height = 336                                                 # the branch arrived: a new stall searches again
    net.best = 400
    assert not g.check()[0]                                        # progress: the stall clock starts again
    g._last_progress -= MiningGate.STALL_SECS + 1
    assert not g.check()[0] and SearchNet.calls == 2
