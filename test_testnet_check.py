"""tools/testnet_check.py: the post-restart health check. Real sockets: a Python node, a node on ANOTHER chain, the Rust node, a closed port."""
import json, os, socket, subprocess, sys, threading, time, contextlib
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
import pytest
import testnet_check as T
from artcoin.core.blockchain import Blockchain
from artcoin.network.p2p import P2PNetwork

BIN = os.path.join(ROOT, "artcoin-rs", "target", "release", "artcoin-rs-node")


def free_port():
    with contextlib.closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


@pytest.fixture
def nets():
    started = []
    def make(testnet):
        bc = Blockchain(testnet=testnet); port = free_port()
        n = P2PNetwork("127.0.0.1", port, chain_ref=[bc], testnet=testnet); n.start_server(); started.append(n)
        return f"127.0.0.1:{port}", bc
    yield make
    for n in started:
        n.stop_server()


def test_p2p_probe_tells_networks_apart(nets):
    hp_test, bc_test = nets(True)
    hp_main, _ = nets(False)
    expect = bc_test.chain_id
    ok = T.probe_p2p(hp_test, expect, True)
    assert ok["ok"] and ok["chain_id"] == expect and ok["height"] == 0
    bad = T.probe_p2p(hp_main, expect, True)                       # a mainnet node, asked as a testnet peer
    assert not bad["ok"] and "wrong chain" in bad["error"]
    closed = T.probe_p2p(f"127.0.0.1:{free_port()}", expect, True, timeout=1)
    assert not closed["ok"] and "cannot connect" in closed["error"]


def test_evaluate_flags_what_a_restart_can_get_wrong():
    good = {"ok": True, "height": 100, "chain_id": "X", "tip": "t", "state_hash": "s"}
    assert T.evaluate([("a", good), ("b", dict(good, height=95, tip="u"))], "X", 20) == []      # different heights: fine
    assert any("expected" in p for p in T.evaluate([("a", good), ("b", dict(good, chain_id="OLD"))], "X", 20))
    assert any("disagree" in p for p in T.evaluate([("a", good), ("b", dict(good, tip="other"))], "X", 20))
    assert any("spread" in p for p in T.evaluate([("a", good), ("b", dict(good, height=10, tip="v"))], "X", 20))
    assert any("down" in p for p in T.evaluate([("a", good), ("b", {"ok": False, "error": "down"})], "X", 20))


def test_rest_probe_against_the_real_node_app():
    from werkzeug.serving import make_server
    from artcoin.network.node import create_node
    from artcoin.wallet.wallet import Wallet
    bc = Blockchain(testnet=True)
    out = create_node([bc], set(), Wallet("chk"), None, {"active": False}, testnet=True, port=0)
    srv = make_server("127.0.0.1", 0, out[0] if isinstance(out, tuple) else out)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = T.probe_rest(f"http://127.0.0.1:{srv.server_port}")
        assert r["ok"] and r["chain_id"] == bc.chain_id and r["tip"] == bc.last_block.hash
        assert T.evaluate([("rest", r)], bc.chain_id, 20) == []
    finally:
        srv.shutdown()


@pytest.mark.skipif(not os.path.exists(BIN), reason="artcoin-rs-node is not built")
def test_p2p_probe_against_the_rust_node(tmp_path):
    import tempfile
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import gen_golden_chain as G
    params = tmp_path / "params.json"; from artcoin.core.consensus_params import export_dict
    params.write_text(json.dumps(export_dict()))        # (the exporter writes 64-bit-overflowing integers as strings)
    port = free_port()
    p = subprocess.Popen([BIN, "--db", str(tmp_path / "r.db"), "--params", str(params), "--testnet", "--listen", f"127.0.0.1:{port}",
                          "--timeout", "30"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().startswith("LISTENING")
        expect = Blockchain(testnet=True).chain_id
        r = T.probe_p2p(f"127.0.0.1:{port}", expect, True)
        assert r["ok"] and r["chain_id"] == expect, r                  # the Rust node agrees with Python on the network's identity
        bad = T.probe_p2p(f"127.0.0.1:{port}", "1ca3d6ff2f35test", True)   # an old-testnet peer is refused by the Rust node too
        assert not bad["ok"] and "wrong chain" in bad["error"]
    finally:
        p.kill()
