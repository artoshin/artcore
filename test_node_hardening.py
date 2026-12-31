"""Node hardening before the mainnet: a stalled request body, an invented height at the launch, a lone surrogate in a repeated key,
what a public node tells strangers about a private one."""
import json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from types import SimpleNamespace as NS

from artcoin.core import constants as C
from artcoin.core.actions import _json
from artcoin.core.blockchain import Blockchain
from artcoin.network import p2p as P
from artcoin.network import sync as S


def test_the_body_is_read_before_the_chain_lock():
    """A client that sends half a body and stops must not hold the chain lock."""
    from artcoin.explorer.server import create_explorer
    bc = Blockchain(testnet=True)
    app = create_explorer([bc])
    held = []

    class Body:
        done = False

        def read(self, n=-1):
            import threading
            free = []
            t = threading.Thread(target=lambda: free.append(bc._lock.acquire(timeout=0.2) and (bc._lock.release() or True)))
            t.start(); t.join()
            held.append(not free[0])
            if self.done:
                return b""
            self.done = True
            return b"{}"

        readline = read

    @app.route("/x", methods=["POST"])
    def x():
        from flask import request, jsonify
        return jsonify(request.json)
    from werkzeug.test import EnvironBuilder
    env = EnvironBuilder("/x", method="POST", data=b"{}", content_type="application/json").get_environ()
    env["wsgi.input"] = Body()
    status = []
    assert json.loads(b"".join(app(env, lambda st, h, e=None: status.append(st)))) == {}
    assert status == ["200 OK"] and held and not any(held)


def test_an_invented_height_does_not_stop_the_launch(monkeypatch):
    C.LAUNCH_TIMESTAMP, C.LAUNCH_WINDOW, C.BLOCK_TIME = 1_799_159_880, 6 * 3600, 600
    now = [C.LAUNCH_TIMESTAMP - 60.0]
    monkeypatch.setattr(S, "time", NS(time=lambda: now[0], sleep=lambda s: None))
    bc = Blockchain(testnet=False)
    net = P.P2PNetwork("127.0.0.1", 0, [bc])
    liar = NS(connected=True, handshaked=True, best_height=900_000, addr=("8.8.8.8", 1), send=lambda *a: None)
    net.peers["liar"] = liar
    g = S.MiningGate([bc], net, solo=False)
    while not g.check()[0]:
        now[0] += 5
        assert now[0] < C.LAUNCH_TIMESTAMP + 600, "mining is still blocked ten minutes after the launch"
    g.chain_ref = [NS(height=1, chain=[None, NS(timestamp=now[0])])]
    assert g.check()[0], "the same peer must not stop mining again after every block"


def test_lone_surrogate_in_a_repeated_key_is_refused_like_in_rust():
    assert _json(NS(memo='{"name":"x","name":"ok","years":1}')) == {"name": "ok", "years": 1}
    for memo in (r'{"name":"\ud800","name":"ok"}', r'{"a":["\udc00"],"a":1}', r'{"b":{"c":"\ud800","c":1}}', r'{"b":{"c":["\ud800"]},"b":1}'):
        assert _json(NS(memo=memo)) is None
        try:
            import artcoin_core
        except ImportError:
            continue
        assert artcoin_core.pyjson_signature(memo) is None


def test_address_lists_are_cheap_and_limited():
    net = P.P2PNetwork("0.0.0.0", 0, [Blockchain(testnet=False)])
    peer = NS(addr=("8.8.8.8", 1))
    for i in range(net.PEERS_PER_MIN + 5):
        net._on_peers(peer, {"peers": [f"{20 + i}.{j}.1.1:6000" for j in range(100)]})
    assert len(net.known_peers) == 100 * net.PEERS_PER_MIN


def test_a_private_node_is_not_told_to_strangers(monkeypatch):
    bc = Blockchain(testnet=False)
    hub, sent = P.P2PNetwork("127.0.0.1", 0, [bc]), []
    monkeypatch.setenv("ARTCOIN_PRIVATE_NODE", "1")
    me = P.P2PNetwork("0.0.0.0", 6000, [bc])
    fake = NS(send=lambda c, d: sent.append(d), my_nonce=None)
    monkeypatch.setattr(me, "_add_peer", lambda *a, **k: fake)
    monkeypatch.setattr(P.socket, "socket", lambda *a: NS(settimeout=lambda s: None, connect=lambda a: None, setsockopt=lambda *a: None))
    assert me._try_connect("node1.example", 6000) and not sent[0]["addr"]
    inbound = NS(addr=("203.0.113.7", 5), node_id="ab", outbound=False, listen_addr=None)
    assert hub._identify(inbound, sent[0]["addr"]) and not hub.known_peers


def test_a_get_with_a_body_is_read_before_the_lock_too():
    """The lock was taken first for every method; a GET can carry a body as well."""
    from artcoin.explorer.server import create_explorer
    bc = Blockchain(testnet=True)
    app, seen = create_explorer([bc]), []

    class Body:
        def read(self, n=-1):
            seen.append(bc._lock._is_owned() if hasattr(bc._lock, "_is_owned") else False)
            return b""
        readline = read
    from werkzeug.test import EnvironBuilder
    env = EnvironBuilder("/stats", method="GET").get_environ()
    env["wsgi.input"], env["CONTENT_LENGTH"] = Body(), "5"
    b"".join(app(env, lambda *a: None))
    assert seen and not any(seen)


def test_memos_mean_the_same_in_python_and_rust():
    """Random memos with repeated keys, surrogates and odd numbers: both cores accept the same ones."""
    import random
    import pytest
    core = pytest.importorskip("artcoin_core")
    rnd = random.Random(86)
    keys = ['"a"', '"b"', r'"\udc00"']
    atoms = ['1', '-0', '1.5', '1e999', 'NaN', 'true', 'null', '"x"', r'"\ud800"', r'"\ud83d\ude00"', r'"\ude00\ud83d"', '"\u00e9"', '1E2', '01', r'"\q"', '""']

    def val(d):
        r = rnd.random()
        if d > 3 or r < .6: return rnd.choice(atoms)
        if r < .8: return "[" + ",".join(val(d + 1) for _ in range(rnd.randrange(3))) + "]"
        return obj(d + 1)

    def obj(d=0):
        return "{" + ",".join(rnd.choice(keys) + ":" + val(d) for _ in range(rnd.randrange(4))) + "}"
    differ = [m for m in (obj() for _ in range(20000)) if (_json(NS(memo=m)) is None) != (core.pyjson_signature(m) is None)]
    assert not differ, differ[:5]


def test_waiting_requests_cannot_take_every_thread(monkeypatch):
    import threading
    from artcoin.network.node import _build_rest
    from artcoin.core.regtest import RegtestConfig
    from artcoin.wallet.wallet import Wallet
    from artcoin.miner.miner import ArtMiner
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("n")
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), {"active": False}, testnet=True)
    addr = Wallet("v").address
    monkeypatch.setattr(bc, "ilock_weights", lambda *a: {addr: 1})
    monkeypatch.setattr(bc, "ilock_todo", lambda a: [])
    out = []

    def ask(ip):
        t0 = time.time()
        r = app.test_client().get(f"/ilock/todo/{addr}?wait=2", environ_base={"REMOTE_ADDR": ip}).get_json()
        out.append((r["busy"], time.time() - t0))
    ths = [threading.Thread(target=ask, args=("203.0.113.9",)) for _ in range(9)]
    for t in ths: t.start()
    for t in ths: t.join()
    assert sum(b for b, _ in out) == 4 and all(dt < 1 for b, dt in out if b) and all(dt > 1.5 for b, dt in out if not b)
    out.clear()
    ask("203.0.113.9")                                  # the places are free again
    assert out[0][0] is False


def test_a_peer_that_does_not_read_the_blocks_it_asked_for_is_dropped(monkeypatch):
    import socket, threading
    a, b = socket.socketpair()
    monkeypatch.setattr(P, "SERVE_WAIT", 1); monkeypatch.setattr(P, "SERVE_AHEAD", 100_000)
    gone = []
    pc = P.PeerConnection(a, ("8.8.8.8", 1), lambda *x: None, lambda p: gone.append(1))
    pc._out_bytes, pc.connected = 200_000, True
    t0 = time.time()
    assert pc.wait_for_room() is False and time.time() - t0 < 5 and not pc.connected
    b.close()
