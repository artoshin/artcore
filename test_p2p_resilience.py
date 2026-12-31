"""Nodes keep the network alive without any single node: gossip, redial, persistence, self/duplicate links.
Real P2PNetwork instances on real localhost TCP sockets (not mocked)."""
import sys, os, socket, time, contextlib, json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.network import p2p as P
from artcoin.network.p2p import P2PNetwork
from artcoin.wallet.wallet import Wallet


def _free_port():
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def _wait(pred, timeout=15.0, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if pred(): return True
        time.sleep(step)
    return pred()


@pytest.fixture(autouse=True)
def fast_maintenance(monkeypatch):
    monkeypatch.setattr(P, "MAINTAIN_SECS", 0.3)          # peer-maintenance tick (5 s in production)
    RegtestConfig.apply()


class Net:
    def __init__(self, port=None):
        self.bc = Blockchain(testnet=True)
        self.port = port or _free_port()
        self.net = P2PNetwork("127.0.0.1", self.port, chain_ref=[self.bc], testnet=True)
        self.w = Wallet("n")
    def up(self):
        self.net.start_server(); return self
    def down(self):
        self.net.stop_server()
    def live_listen(self):
        return {i["listen_addr"] for i in self.net.get_peer_info() if i["connected"] and i["listen_addr"]}
    def mine(self):
        b = mine_instant(self.bc, self.w.address); assert self.bc.submit_block(b)[0]; self.net.broadcast("block", {"block": b.to_dict()}) if hasattr(self.net, "broadcast") else None


def _addr(n): return f"127.0.0.1:{n.port}"


def test_peer_addresses_are_listening_addresses_not_ephemeral_ports():
    a, b = Net().up(), Net().up()
    b.net.connect("127.0.0.1", a.port)
    assert _wait(lambda: _addr(b) in a.live_listen() and _addr(a) in b.live_listen())
    assert _addr(b) in a.net.known_peers and _addr(a) in b.net.known_peers
    assert all(parse_ok for parse_ok in (P.parse_addr(x) for x in a.net.known_peers))
    ports = {P.parse_addr(x)[1] for x in a.net.known_peers | b.net.known_peers}
    assert ports <= {a.port, b.port}                      # never the socket's random source port
    for n in (a, b): n.down()


def test_star_topology_heals_into_a_mesh_and_survives_the_hub_dying():
    hub, b, c = Net().up(), Net().up(), Net().up()
    b.net.add_seed("127.0.0.1", hub.port); c.net.add_seed("127.0.0.1", hub.port)   # B and C only know the hub
    assert _wait(lambda: _addr(c) in b.live_listen() and _addr(b) in c.live_listen()), "B and C never found each other"
    hub.down()                                                                      # the hub crashes
    assert _wait(lambda: _addr(hub) not in b.live_listen())
    assert _addr(c) in b.live_listen() and _addr(b) in c.live_listen()              # B <-> C still connected
    # B and C may have dialled each other both ways: wait until the duplicate link is gone and the one left has finished
    # its handshake on both ends, or the block below goes down the link that is being closed (a race in the TEST)
    def one_link():
        bl = [p for p in list(b.net.peers.values()) if p.connected and getattr(p, "listen_addr", None) == _addr(c)]
        cl = [p for p in list(c.net.peers.values()) if p.connected and getattr(p, "listen_addr", None) == _addr(b)]
        return len(bl) == 1 == len(cl) and bl[0].handshaked and cl[0].handshaked
    assert _wait(one_link), "B and C never settled on one link"
    # blocks keep flowing between the survivors
    blk = mine_instant(b.bc, b.w.address); assert b.bc.submit_block(blk)[0]
    b.net.broadcast("block", {"block": blk.to_dict()})
    assert _wait(lambda: c.bc.height == 1 and c.bc.last_block.hash == blk.hash)
    for n in (b, c): n.down()


def test_seed_that_crashes_and_comes_back_is_redialled_by_itself():
    hub = Net().up(); port = hub.port
    b = Net().up(); b.net.add_seed("127.0.0.1", port)
    assert _wait(lambda: _addr(hub) in b.live_listen())
    hub.down()
    assert _wait(lambda: _addr(hub) not in b.live_listen())
    hub2 = Net(port=port).up()                            # the same node address returns (fresh process)
    assert _wait(lambda: _addr(hub2) in b.live_listen(), timeout=25), "seed was never redialled"
    # nothing is relayed to a peer before the version/verack exchange has finished: wait for it, or the block below is
    # broadcast to a link that is still anonymous and hub2 never sees it (a race in the TEST, not a node bug)
    assert _wait(lambda: any(p.handshaked and p.addr[1] == hub2.port or p.handshaked and getattr(p, "listen_addr", None) == _addr(hub2)
                             for p in list(b.net.peers.values()))), "handshake with the returned seed never completed"
    # ...and a node that missed blocks while it was down catches up over the new link
    for _ in range(3):
        blk = mine_instant(b.bc, b.w.address); assert b.bc.submit_block(blk)[0]
    b.net.broadcast("block", {"block": blk.to_dict()})
    assert _wait(lambda: hub2.bc.height == 3 and hub2.bc.last_block.hash == b.bc.last_block.hash)
    for n in (hub2, b): n.down()


def test_known_peers_survive_a_restart_through_peers_json(tmp_path):
    a, b = Net().up(), Net().up()
    path = str(tmp_path / "peers.json")
    b.net.peers_file = path
    b.net.add_seed("127.0.0.1", a.port)
    assert _wait(lambda: _addr(a) in b.live_listen())
    b.net.save_peers()
    assert _addr(a) in json.load(open(path))["peers"]
    b.down()
    b2 = Net().up(); b2.net.peers_file = path              # restarted node: NO seeds configured at all
    assert b2.net.load_peers() >= 1
    b2.net._wake.set()
    assert _wait(lambda: _addr(a) in b2.live_listen(), timeout=20), "restarted node did not rejoin from peers.json"
    for n in (a, b2): n.down()


def test_dialing_ourselves_is_detected_and_dropped():
    a = Net().up()
    a.net.add_seed("127.0.0.1", a.port)                   # misconfigured: our own address as a seed
    assert _wait(lambda: _addr(a) in a.net._self_addrs, timeout=10)
    time.sleep(1.0)
    assert a.net.peer_count() == 0 and _addr(a) not in a.net.seeds
    a.down()


def test_two_nodes_dialing_each_other_keep_exactly_one_link():
    a, b = Net().up(), Net().up()
    a.net.add_seed("127.0.0.1", b.port); b.net.add_seed("127.0.0.1", a.port)       # both dial at once
    assert _wait(lambda: a.net.peer_count() >= 1 and b.net.peer_count() >= 1)
    time.sleep(2.0)                                                                  # let duplicates resolve
    ca = [i for i in a.net.get_peer_info() if i["connected"]]
    cb = [i for i in b.net.get_peer_info() if i["connected"]]
    assert len(ca) == 1 and len(cb) == 1, (len(ca), len(cb))
    blk = mine_instant(a.bc, a.w.address); assert a.bc.submit_block(blk)[0]
    a.net.broadcast("block", {"block": blk.to_dict()})
    assert _wait(lambda: b.bc.last_block.hash == blk.hash)
    for n in (a, b): n.down()


def test_malformed_peer_lists_are_ignored():
    a, b = Net().up(), Net().up()
    b.net.connect("127.0.0.1", a.port)
    assert _wait(lambda: a.net.peer_count() == 1)
    peer = next(iter(a.net.peers.values()))
    before = set(a.net.known_peers)
    a.net._on_peers(peer, {"peers": ["", "x", "a:b", "h:99999999", "h:0", "bad host:80", 5, None, "1.2.3.4:5:6", "ok.example:6101"]})
    assert a.net.known_peers - before == {"ok.example:6101"}
    for n in (a, b): n.down()


# -- REST-submitted blocks / attestations must reach the OTHER nodes (external miners + validators) ------------

def _rest_node(chain=None):
    """A node as cli.py builds it (REST app + real P2P server), over a real localhost socket."""
    from artcoin.network.node import create_node
    from artcoin.miner.miner import ArtMiner
    bc = chain or Blockchain(testnet=True)
    w = Wallet("rest-node")
    state = {"active": False}
    port = _free_port()
    app, net, _sync, _sf, _loop = create_node([bc], set(), w, ArtMiner(w.address, verbose=False), state, testnet=True, port=port - 1000 if port > 1000 else 0)
    # create_node derives its P2P port from `port`: rebuild the P2P server on a free port ourselves
    net.stop_server() if getattr(net, "_server", None) else None
    net.port = _free_port()
    net.start_server()
    app.config["TESTING"] = True
    return bc, net, app.test_client(), app


def _mine(bc, who):
    b = mine_instant(bc, who); assert bc.submit_block(b)[0]; return b


def test_block_posted_to_one_nodes_rest_api_reaches_every_peer():
    a_bc, a_net, a_cli, _ = _rest_node()
    b = Net().up(); c = Net().up()
    b.net.connect("127.0.0.1", a_net.port); c.net.connect("127.0.0.1", a_net.port)
    # (the accepting side is handshaked once the dialer's `auth` has verified, a moment after the TCP link is up)
    assert _wait(lambda: sum(1 for p in a_net.peers.values() if p.handshaked) == 2)
    ext = Blockchain(testnet=True)                                  # the external miner's view
    ext_w = Wallet("external")
    blk = _mine(ext, ext_w.address)
    r = a_cli.post("/blocks/receive", json=blk.to_dict())          # what standalone.py does
    assert r.get_json()["ok"]
    assert _wait(lambda: b.bc.height == 1 and c.bc.height == 1), "peers never got the REST-submitted block"
    assert b.bc.last_block.hash == blk.hash == c.bc.last_block.hash
    for n in (b, c): n.down()
    a_net.stop_server()


def test_rejected_rest_block_is_not_relayed():
    a_bc, a_net, a_cli, _ = _rest_node()
    b = Net().up(); b.net.connect("127.0.0.1", a_net.port)
    assert _wait(lambda: a_net.peer_count() == 1)
    blk = _mine(Blockchain(testnet=True), Wallet("x").address).to_dict()
    blk["merkle_root"] = "00" * 32                                  # tampered
    assert not a_cli.post("/blocks/receive", json=blk).get_json()["ok"]
    time.sleep(1.0)
    assert b.bc.height == 0
    b.down(); a_net.stop_server()


def _validator_chains():
    """Two chains with a registered validator, in sync (blocks relayed): what two nodes of a network hold."""
    import json as _j
    from artcoin.core.models import Block
    from artcoin.core.regtest import mine_attested
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    v, m = Wallet("validator"), Wallet("miner")
    def both(blk):
        assert a.submit_block(blk)[0]
        assert b.submit_block(Block.from_dict(_j.loads(_j.dumps(blk.to_dict()))))[0]
    for _ in range(22):
        both(mine_instant(a, v.address))
    owned = [i for i, n in a.nfts.items() if n.owner == v.address]
    tx = v.validator_register_tx(a, owned[:10], owned[10:20], name="Alpha")
    assert a.add_transaction(tx)[0] and b.add_transaction(tx)[0]
    both(mine_instant(a, m.address))
    from artcoin.validator.registry import MIN_ACTIVE_BLOCKS
    for _ in range(MIN_ACTIVE_BLOCKS + 3):                          # a new validator becomes active after a delay
        both(mine_instant(a, m.address))
    return a, b, v


def test_attestation_posted_to_one_node_reaches_the_other_nodes_pool():
    a_bc, b_bc, v = _validator_chains()
    assert a_bc.registry.get_info(v.address) and b_bc.registry.get_info(v.address)
    _, a_net, a_cli, _ = _rest_node(a_bc)
    b = Net(); b.bc = b_bc; b.net = P2PNetwork("127.0.0.1", b.port, chain_ref=[b_bc], testnet=True); b.net.start_server()
    b.net.connect("127.0.0.1", a_net.port)
    assert _wait(lambda: a_net.peer_count() == 1)
    h = a_bc.height
    att = v.create_attestation(a_bc.chain_id, h, a_bc.last_block.hash)
    r = a_cli.post("/attest", json=att.to_dict())
    assert r.get_json()["ok"], r.get_json()
    assert (v.address, att.nonce) in a_bc.attestation_pool
    assert _wait(lambda: (v.address, att.nonce) in b_bc.attestation_pool), "attestation was not relayed to the peer"
    # posting the same attestation again is harmless and is NOT relayed again (no gossip loop)
    r2 = a_cli.post("/attest", json=att.to_dict())
    assert r2.get_json()["ok"] and r2.get_json()["msg"] == "Attestation already known"
    b.down(); a_net.stop_server()


def test_node_integrated_validator_relays_every_attestation_exactly_once():
    import threading
    from artcoin.network.node import run_attest_loop
    a_bc, b_bc, v = _validator_chains()
    sent, state = [], {"active": True}
    th = threading.Thread(target=run_attest_loop, args=([a_bc], [v], state, 0.05), kwargs={"relay": sent.append}, daemon=True)
    th.start(); time.sleep(0.8); state["active"] = False; th.join(3)
    assert sent, "nothing was relayed"
    keys = [(t.sender, t.nonce) for t in sent]
    assert len(keys) == len(set(keys))                       # one per height, never re-sent
    assert a_bc.attest_todo(v.address) == []                 # and every block in the window was attested


def test_attestations_of_a_validator_node_reach_a_peer_over_real_sockets():
    import threading
    from artcoin.network.node import run_attest_loop
    a_bc, b_bc, v = _validator_chains()
    _, a_net, _cli, _ = _rest_node(a_bc)
    b = Net(); b.bc = b_bc; b.net = P2PNetwork("127.0.0.1", b.port, chain_ref=[b_bc], testnet=True); b.net.start_server()
    b.net.connect("127.0.0.1", a_net.port)
    assert _wait(lambda: a_net.peer_count() == 1 and all(i["handshaked"] for i in a_net.get_peer_info()))
    state = {"active": True}
    th = threading.Thread(target=run_attest_loop, args=([a_bc], [v], state, 0.05),
                          kwargs={"relay": a_net.broadcast_attestation}, daemon=True)
    th.start()
    try:
        assert _wait(lambda: len([k for k in b_bc.attestation_pool if k[0] == v.address]) >= 3, timeout=10), \
            "the peer never received the validator node's attestations"
    finally:
        state["active"] = False; th.join(3)
    b.down(); a_net.stop_server()


def test_a_peer_that_connects_later_receives_the_attestations_already_pooled():
    a_bc, b_bc, v = _validator_chains()
    _, a_net, _cli, _ = _rest_node(a_bc)
    for h in range(a_bc.height - 2, a_bc.height + 1):                     # attested BEFORE anyone connects
        att = v.create_attestation(a_bc.chain_id, h, a_bc.chain[h].hash)
        assert a_bc.add_attestation(att)[0]
    assert len([k for k in a_bc.attestation_pool if k[0] == v.address]) == 3
    b = Net(); b.bc = b_bc; b.net = P2PNetwork("127.0.0.1", b.port, chain_ref=[b_bc], testnet=True); b.net.start_server()
    b.net.connect("127.0.0.1", a_net.port)                                 # node B (re)connects afterwards
    assert _wait(lambda: len([k for k in b_bc.attestation_pool if k[0] == v.address]) == 3, timeout=10), \
        "a freshly connected node did not get the current attestation pool"
    b.down(); a_net.stop_server()


@pytest.mark.parametrize("round_", range(8))
def test_no_dead_peer_entries_survive_a_connection_dropped_during_its_own_handshake(round_):
    """Regression: the reader thread used to start before the peer was registered, so a link that
    was dropped while handling `version` (self-connection) left a dead entry in `peers` forever."""
    a = Net().up()
    a.net.add_seed("127.0.0.1", a.port)
    assert _wait(lambda: _addr(a) in a.net._self_addrs, timeout=10)
    time.sleep(0.8)
    assert len(a.net.peers) == 0, [(k, v.connected) for k, v in a.net.peers.items()]
    a.down()
