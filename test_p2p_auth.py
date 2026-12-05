"""P2P peer authentication (protocol v3, network/auth.py): a peer must prove it holds the key behind its node id.
Real P2PNetwork instances on real localhost TCP sockets; hostile peers are raw PeerConnections that speak (and break) the protocol."""
import contextlib
import os
import socket
import stat
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig
from artcoin.network import auth
from artcoin.network import p2p as P
from artcoin.network.p2p import P2PNetwork, PeerConnection


def _free_port():
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(pred, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


@pytest.fixture(autouse=True)
def regtest():
    RegtestConfig.apply()


@pytest.fixture
def node():
    n = P2PNetwork("127.0.0.1", _free_port(), chain_ref=[Blockchain(testnet=True)], testnet=True)
    n.start_server()
    yield n
    n.stop_server()


class Raw:
    """A hand-driven peer: connects to `node`, records every message it receives."""
    def __init__(self, node):
        self.got = []
        self.closed = False
        sock = socket.create_connection(("127.0.0.1", node.port), timeout=5)
        sock.settimeout(None)
        self.p = PeerConnection(sock, ("127.0.0.1", node.port), lambda p, c, d: self.got.append((c, d)),
                                lambda p: setattr(self, "closed", True))
        self.ident = auth.NodeIdentity()
        self.node = node
        self.nonce = os.urandom(16).hex()

    def version(self, **over):
        msg = {"version": P.PROTOCOL_VERSION, "height": 0, "chain_id": self.node.chain_ref[0].chain_id,
               "params_hash": self.node._params_hash(), "addr": "127.0.0.1:1", "testnet": True, "services": ["full_node"],
               "node_id": self.ident.node_id, "nonce": self.nonce, "pubkey": self.ident.pubkey}
        msg.update(over)
        self.p.send("version", msg)

    def wait(self, cmd, timeout=5):
        _wait(lambda: any(c == cmd for c, _ in self.got), timeout)
        return next((d for c, d in self.got if c == cmd), None)

    def auth_sig(self, verack, role="init", **over):
        args = dict(chain_id=self.node.chain_ref[0].chain_id, params_hash=self.node._params_hash(), nonce_i=self.nonce,
                    nonce_r=verack["nonce"], pub_i=self.ident.pubkey, pub_r=verack["pubkey"])
        args.update(over)
        return self.ident.sign(auth.digest(role, **args))


def _peer_of(node):
    with node._lock:
        return list(node.peers.values())


def test_two_real_nodes_authenticate_each_other():
    a = P2PNetwork("127.0.0.1", _free_port(), chain_ref=[Blockchain(testnet=True)], testnet=True)
    b = P2PNetwork("127.0.0.1", _free_port(), chain_ref=[Blockchain(testnet=True)], testnet=True)
    a.start_server(); b.start_server()
    try:
        assert a._try_connect("127.0.0.1", b.port)
        assert _wait(lambda: any(p.handshaked for p in _peer_of(a)) and any(p.handshaked for p in _peer_of(b)))
        pa, pb = _peer_of(a)[0], _peer_of(b)[0]
        assert pa.authenticated and pb.authenticated
        assert pa.pubkey == b.identity.pubkey and pb.pubkey == a.identity.pubkey
        assert pa.node_id == b.node_id == auth.node_id_of(b.identity.pubkey)
    finally:
        a.stop_server(); b.stop_server()


def test_a_peer_that_never_sends_auth_is_never_handshaked(node):
    r = Raw(node)
    r.version()
    assert r.wait("verack")
    r.p.send("getpeers", {})                       # a normal message without having authenticated
    assert _wait(lambda: _peer_of(node) and _peer_of(node)[0].misbehavior_score > 0)
    assert not any(p.handshaked for p in _peer_of(node))
    assert not any(c == "peers" for c, _ in r.got)


def test_complete_handshake_by_hand_then_messages_flow(node):
    r = Raw(node)
    r.version()
    v = r.wait("verack")
    assert v and auth.verify(v["pubkey"], auth.digest("resp", node.chain_ref[0].chain_id, node._params_hash(), r.nonce, v["nonce"],
                                                      r.ident.pubkey, v["pubkey"]), v["sig"])
    r.p.send("auth", {"sig": r.auth_sig(v)})
    assert _wait(lambda: any(p.handshaked for p in _peer_of(node)))
    r.p.send("getpeers", {})
    assert r.wait("peers") is not None


@pytest.mark.parametrize("how", ["garbage", "wrong_role", "wrong_nonce", "other_chain", "other_key"])
def test_a_bad_auth_signature_drops_the_peer(node, how):
    r = Raw(node)
    r.version()
    v = r.wait("verack")
    sig = {"garbage": "00" * 70,
           "wrong_role": r.auth_sig(v, role="resp"),
           "wrong_nonce": r.auth_sig(v, nonce_i=os.urandom(16).hex()),
           "other_chain": r.auth_sig(v, chain_id="somewhere-else"),
           "other_key": auth.NodeIdentity().sign(auth.digest("init", node.chain_ref[0].chain_id, node._params_hash(), r.nonce,
                                                             v["nonce"], r.ident.pubkey, v["pubkey"]))}[how]
    r.p.send("auth", {"sig": sig})
    assert _wait(lambda: r.closed or not _peer_of(node))
    assert not any(p.handshaked for p in _peer_of(node))


def test_claiming_someone_elses_node_id_is_refused(node):
    victim = auth.NodeIdentity()
    r = Raw(node)
    r.version(node_id=victim.node_id)              # my own key, but the victim's id
    assert _wait(lambda: r.closed)
    assert any(c == "reject" and d.get("reason") == "bad identity" for c, d in r.got)


@pytest.mark.parametrize("field", ["nonce", "pubkey"])
def test_an_old_style_version_without_identity_is_refused(node, field):
    r = Raw(node)
    msg = {"version": P.PROTOCOL_VERSION, "height": 0, "chain_id": node.chain_ref[0].chain_id, "params_hash": node._params_hash(),
           "addr": "127.0.0.1:1", "testnet": True, "services": ["full_node"], "node_id": r.ident.node_id,
           "nonce": r.nonce, "pubkey": r.ident.pubkey}
    msg.pop(field)
    r.p.send("version", msg)
    assert _wait(lambda: r.closed)
    r2 = Raw(node)
    r2.p.send("version", {"version": 2, "chain_id": node.chain_ref[0].chain_id, "node_id": "00" * 8})
    assert r2.wait("reject")["reason"] == "version too old"


def test_a_responder_that_cannot_sign_is_refused_by_the_dialer():
    """A fake server answers our `version` with a verack whose signature is made with another key: the dialer must drop it."""
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
    n = P2PNetwork("127.0.0.1", _free_port(), chain_ref=[Blockchain(testnet=True)], testnet=True)
    got = []
    def fake():
        c, _ = srv.accept()
        pc = PeerConnection(c, ("127.0.0.1", 0), lambda p, cmd, d: got.append((cmd, d, p)), lambda p: None)
        _wait(lambda: any(g[0] == "version" for g in got))
        ver = next(g for g in got if g[0] == "version")[1]
        real, other = auth.NodeIdentity(), auth.NodeIdentity()
        nonce_r = os.urandom(16).hex()
        bad = other.sign(auth.digest("resp", ver["chain_id"], ver["params_hash"], ver["nonce"], nonce_r, ver["pubkey"], real.pubkey))
        pc.send("verack", {"version": P.PROTOCOL_VERSION, "height": 0, "chain_id": ver["chain_id"], "params_hash": ver["params_hash"],
                           "testnet": True, "node_id": real.node_id, "nonce": nonce_r, "pubkey": real.pubkey, "sig": bad})
    import threading
    threading.Thread(target=fake, daemon=True).start()
    n._try_connect("127.0.0.1", srv.getsockname()[1])
    time.sleep(1.5)
    assert not any(p.handshaked for p in _peer_of(n)) and not any(g[0] == "auth" for g in got)
    srv.close()


def test_signatures_are_bound_to_network_nonces_and_role():
    a, b = auth.NodeIdentity(), auth.NodeIdentity()
    ni, nr = os.urandom(16).hex(), os.urandom(16).hex()
    d = lambda **k: auth.digest(**{**dict(role="resp", chain_id="c", params_hash="p", nonce_i=ni, nonce_r=nr, pub_i=a.pubkey, pub_r=b.pubkey), **k})
    sig = b.sign(d())
    assert auth.verify(b.pubkey, d(), sig)
    for change in (dict(role="init"), dict(chain_id="c2"), dict(params_hash="p2"), dict(nonce_i=os.urandom(16).hex()),
                   dict(nonce_r=os.urandom(16).hex()), dict(pub_i=b.pubkey), dict(pub_r=a.pubkey)):
        assert not auth.verify(b.pubkey, d(**change), sig), change
    assert not auth.verify(a.pubkey, d(), sig) and not auth.verify(b.pubkey, d(), "zz") and not auth.verify("00", d(), sig)


def test_identity_is_persistent_and_private(tmp_path):
    path = str(tmp_path / "sub" / "node_key.json")
    first = auth.NodeIdentity.load_or_create(path)
    again = auth.NodeIdentity.load_or_create(path)
    assert first.node_id == again.node_id == auth.node_id_of(first.pubkey) and first.pubkey == again.pubkey
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert auth.NodeIdentity.load_or_create(None).node_id != first.node_id        # no path: an ephemeral identity
    n = P2PNetwork("127.0.0.1", _free_port(), chain_ref=[Blockchain(testnet=True)], testnet=True)
    n.load_identity(path)
    assert n.node_id == first.node_id
