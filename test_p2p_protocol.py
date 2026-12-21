"""ArtCoin -- P2P wire protocol + peer scoring/banning tests (Step 4/5/6).
"""
import sys, os, socket, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.network.p2p import (
    encode_msg, decode_msg, msg_checksum, MAGIC, MAX_MSG_SIZE,
    PeerConnection, P2PNetwork,
)


# -- Wire format: encode/decode round-trip -----------------------------------

def test_encode_decode_roundtrip():
    raw = encode_msg("ping", {"nonce": 42})
    cmd, payload = decode_msg(raw)
    assert cmd == "ping"
    assert payload == {"nonce": 42}

def test_encode_decode_empty_payload():
    raw = encode_msg("verack", {})
    cmd, payload = decode_msg(raw)
    assert cmd == "verack" and payload == {}

def test_encode_decode_large_payload():
    big = {"blocks": list(range(10000))}
    raw = encode_msg("inv", big)
    cmd, payload = decode_msg(raw)
    assert payload == big

def test_decode_wrong_magic_rejected():
    raw = bytearray(encode_msg("ping", {}))
    raw[0:4] = b"XXXX"
    assert decode_msg(bytes(raw)) is None

def test_decode_tampered_checksum_rejected():
    raw = bytearray(encode_msg("ping", {"a": 1}))
    raw[-1] ^= 0xFF   # corrupt the payload's last byte
    assert decode_msg(bytes(raw)) is None

def test_decode_tampered_body_but_valid_length_rejected():
    """Even if the body is swapped but length stays the same -- checksum must catch it."""
    raw = bytearray(encode_msg("tx", {"amount": 100}))
    # swap the '1' character inside the payload for '2' (length unchanged)
    idx = raw.find(b"100")
    raw[idx:idx+3] = b"200"
    assert decode_msg(bytes(raw)) is None

def test_decode_short_data_rejected():
    assert decode_msg(b"") is None
    assert decode_msg(b"short") is None

def test_decode_oversized_length_rejected():
    cmd_bytes = b"block".ljust(12, b"\x00")
    fake_length = (MAX_MSG_SIZE + 1).to_bytes(4, "little")
    data = MAGIC + cmd_bytes + fake_length + b"\x00\x00\x00\x00"
    assert decode_msg(data) is None

def test_checksum_deterministic_and_sensitive():
    c1 = msg_checksum(b"payload-a")
    c2 = msg_checksum(b"payload-a")
    c3 = msg_checksum(b"payload-b")
    assert c1 == c2
    assert c1 != c3
    assert len(c1) == 4


# -- PeerConnection: real local socket send/receive --------------------------

def test_peer_connection_send_receive_roundtrip():
    a, b = socket.socketpair()
    received = []
    ev = threading.Event()

    def on_msg(peer, cmd, payload):
        received.append((cmd, payload))
        ev.set()

    peer_a = PeerConnection(a, ("127.0.0.1", 1), lambda p, c, d: None, lambda p: None)
    peer_b = PeerConnection(b, ("127.0.0.1", 2), on_msg, lambda p: None)

    peer_a.send("ping", {"nonce": 7})
    ev.wait(timeout=2)
    assert received == [("ping", {"nonce": 7})]

    peer_a.connected = False; peer_b.connected = False
    try: a.close()
    except Exception: pass
    try: b.close()
    except Exception: pass


# -- Peer misbehavior scoring / banning ---------------------------------------

class _FakePeer:
    def __init__(self, ip="1.2.3.4", port=9999):
        self.addr = (ip, port)
        self.misbehavior_score = 0
        self.connected = True
        class _FakeSock:
            def close(self_inner): pass
        self.sock = _FakeSock()

    def force_close(self):
        self.connected = False
        try: self.sock.close()
        except Exception: pass


def test_penalize_below_threshold_no_ban():
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[None])
    peer = _FakePeer()
    net._penalize(peer, 30, "minor issue")
    assert peer.misbehavior_score == 30
    assert not net._is_banned(peer.addr[0])

def test_penalize_crossing_threshold_bans_ip():
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[None])
    peer = _FakePeer(ip="9.9.9.9")
    net._penalize(peer, 60, "invalid block")
    net._penalize(peer, 60, "invalid block again")
    assert peer.misbehavior_score >= net.BAN_THRESHOLD
    assert net._is_banned("9.9.9.9")
    assert peer.connected is False

def test_banned_ip_expires_after_duration():
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[None])
    net.banned["5.5.5.5"] = time.time() - 1   # a ban that has already expired
    assert not net._is_banned("5.5.5.5")
    assert "5.5.5.5" not in net.banned   # must be lazily cleaned up

def test_add_peer_rejects_banned_ip():
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[None])
    net.banned["8.8.8.8"] = time.time() + 3600
    a, b = socket.socketpair()
    result = net._add_peer(a, ("8.8.8.8", 1234))
    assert result is None
    b.close()

def test_get_banned_excludes_expired():
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[None])
    net.banned["expired.ip"] = time.time() - 10
    net.banned["active.ip"]  = time.time() + 10000
    banned = net.get_banned()
    assert "active.ip" in banned
    assert "expired.ip" not in banned


# -- _on_block / _on_tx penalize integration (using a real Blockchain) --------

def test_on_block_malformed_data_penalizes_peer():
    from artcoin.core.blockchain import Blockchain
    bc = Blockchain(testnet=True)
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[bc])
    peer = _FakePeer()
    net._on_block(peer, {"block": {"not": "a valid block"}})
    assert peer.misbehavior_score > 0

def test_on_block_orphan_does_not_penalize():
    """An orphan (out-of-order) block is a NORMAL occurrence -- not penalized."""
    from artcoin.core.blockchain import Blockchain
    from artcoin.core.regtest import RegtestConfig, mine_instant
    RegtestConfig.apply()
    bc_src = Blockchain(testnet=True)
    from artcoin.wallet.wallet import Wallet
    w = Wallet("m")
    b1 = mine_instant(bc_src, w.address); bc_src.submit_block(b1)
    b2 = mine_instant(bc_src, w.address); bc_src.submit_block(b2)

    bc = Blockchain(testnet=True)
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[bc])
    peer = _FakePeer()
    net._on_block(peer, {"block": b2.to_dict()})   # b1 is missing, so b2 is an orphan
    assert peer.misbehavior_score == 0

def test_on_block_survives_sync_until_cleared_while_the_block_is_checked():
    """Seed under memory pressure (testnet, block 52671): another thread cleared peer.sync_until while submit_block()
    ran, and `block.index >= peer.sync_until` raised TypeError, dropping the block handler."""
    from artcoin.core.blockchain import Blockchain
    from artcoin.core.regtest import RegtestConfig, mine_instant
    from artcoin.wallet.wallet import Wallet
    RegtestConfig.apply()
    src = Blockchain(testnet=True)
    w = Wallet("m")
    b1 = mine_instant(src, w.address); src.submit_block(b1)
    b2 = mine_instant(src, w.address); src.submit_block(b2)
    bc = Blockchain(testnet=True)
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[bc])
    peer = _FakePeer()
    peer.sync_until = 5
    real = bc.submit_block

    def submit_and_clear(block):
        peer.sync_until = None                   # the other thread
        return real(block)
    bc.submit_block = submit_and_clear
    net._on_block(peer, {"block": b2.to_dict()})     # orphan path
    peer.sync_until = 5
    net._on_block(peer, {"block": b1.to_dict()})     # accepted path
    assert bc.height >= 1 and peer.misbehavior_score == 0

def test_on_tx_malformed_data_penalizes_peer():
    from artcoin.core.blockchain import Blockchain
    bc = Blockchain(testnet=True)
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[bc])
    peer = _FakePeer()
    net._on_tx(peer, {"tx": {"totally": "invalid"}})
    assert peer.misbehavior_score > 0


# ── wire-level hardening (reference for artcoin-rs/net) ─────────────────────────────────────────────────
def test_parse_addr_is_strict_ascii():
    from artcoin.network.p2p import parse_addr
    assert parse_addr("1.2.3.4:6001") == ("1.2.3.4", 6001)
    assert parse_addr("a:0080") == ("a", 80)
    for bad in ["a:\u00b2", "a:\u0663", "m\u00fcnchen:80", "h\u00a0:80", "h\x1f:80", "h\x7f:80", "ex ample:80",
                "a:0", "a:65536", ":80", "a:", "a:80:90", "x" * 100 + ":1"]:
        assert parse_addr(bad) is None, bad          # `a:\u00b2` used to raise ValueError


def test_resync_on_junk_is_linear():
    import time
    from artcoin.network import p2p as P

    class S:
        def shutdown(self, *a): pass
        def close(self): pass
    got = []
    pc = P.PeerConnection(S(), ("1.2.3.4", 1), lambda p, c, d: got.append(c), lambda p: None, autostart=False)
    t = time.time()
    pc._buf = b"a" * (4 * 1024 * 1024)               # was ~6 minutes (quadratic) before the fix
    pc._process_buf()
    assert time.time() - t < 2 and len(pc._buf) < 24
    # a frame behind junk, delivered in two pieces with half the magic at the end of the first one
    frame = P.encode_msg("ping", {"nonce": 5})
    pc._buf = b"zzzz" * 50 + frame[:2]
    pc._process_buf()
    pc._buf += frame[2:]
    pc._process_buf()
    assert got == ["ping"]


def test_a_public_peer_cannot_plant_private_addresses():
    """Each private address counted as its own netgroup: a public peer could fill the table with fake 10.x / 192.168.x
    hosts for the node to dial (release66). A peer on a local network still may share local addresses."""
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[None])
    public = _FakePeer(ip="203.0.113.7")
    net._on_peers(public, {"peers": ["10.0.0.5:6001", "192.168.1.9:6001", "127.0.0.1:6001", "[::1]:6001",
                                     "localhost:6001", "0.0.0.0:6001", "224.0.0.1:6001", "250.1.2.3:6001",
                                     "198.51.100.4:6001", "seed1.example.org:6001"]})
    assert net.known_peers == {"198.51.100.4:6001", "seed1.example.org:6001"}
    lan = _FakePeer(ip="192.168.1.2")
    net._on_peers(lan, {"peers": ["192.168.1.9:6001", "127.0.0.1:6002"]})
    assert {"192.168.1.9:6001", "127.0.0.1:6002"} <= net.known_peers


def test_legacy_ip_spellings_and_names_that_resolve_locally_are_not_dialed(monkeypatch):
    """127.1, 2130706433 and 0x7f.0.0.1 all dial loopback; a name can resolve to a private address (router.lan,
    127.0.0.1.nip.io). Learned addresses like these are refused; seeds stay the operator's choice."""
    net = P2PNetwork("0.0.0.0", 0, chain_ref=[None])             # a real node listens on every interface
    public = _FakePeer(ip="203.0.113.7")
    net._on_peers(public, {"peers": ["127.1:6001", "2130706433:6001", "0x7f.0.0.1:6001", "10.1:6001",
                                     "router.lan:6001", "8.8.8.8:6001"]})
    assert "127.1:6001" not in net.known_peers and "2130706433:6001" not in net.known_peers
    assert "0x7f.0.0.1:6001" not in net.known_peers and "10.1:6001" not in net.known_peers
    assert {"router.lan:6001", "8.8.8.8:6001"} <= net.known_peers       # names are checked when dialed
    import socket as _socket
    real = _socket.getaddrinfo
    monkeypatch.setattr(_socket, "getaddrinfo", lambda host, *a, **k: (
        [(2, 1, 6, "", ("192.168.1.1", 0))] if host == "router.lan" else real(host, *a, **k)))
    dialed = []
    monkeypatch.setattr(net, "_try_connect", lambda h, p: dialed.append(h) or False)
    net.seeds = {"149.28.21.138:6001"}
    net._dial("router.lan:6001")
    assert dialed == [] and "router.lan:6001" not in net.known_peers
    net.seeds.add("router.lan:6001")                                     # a seed the operator chose is dialed
    net._dial("router.lan:6001")
    assert dialed == ["router.lan"]
