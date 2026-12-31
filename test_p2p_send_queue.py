"""P2P sends never block the caller: a REST request that holds the chain lock relays an ilock or an attestation, and a slow
or stuck peer must not stall it (testnet 3: node1 stopped answering under a flood while it held the chain lock)."""
import os, socket, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import artcoin.network.p2p as P


def _peer(sock, **kw):
    return P.PeerConnection(sock, ("x", 1), on_message=lambda *a: None, on_disconnect=lambda p: None, **kw)


def test_send_to_a_peer_that_never_reads_returns_at_once():
    a, b = socket.socketpair()                       # nobody ever reads b
    p = _peer(a)
    t0, big = time.time(), {"blob": "x" * 200_000}
    for _ in range(100):                             # 20 MB: far more than the socket buffers hold
        p.send("tx", big)
    assert time.time() - t0 < 2.0                    # the old sendall() blocked here for ever
    p._disconnect(); b.close()


def test_messages_arrive_in_order(monkeypatch):
    a, b = socket.socketpair()
    p = _peer(a)
    for i in range(50):
        assert p.send("ping", {"nonce": i})
    buf, got, end = b"", [], time.time() + 5
    b.settimeout(0.5)
    while len(got) < 50 and time.time() < end:
        try:
            buf += b.recv(65536)
        except socket.timeout:
            continue
        while len(buf) >= 24:
            n = 24 + int.from_bytes(buf[16:20], "little")
            if len(buf) < n:
                break
            got.append(P.decode_msg(buf[:n])[1]["nonce"]); buf = buf[n:]
    assert got == list(range(50))
    p._disconnect(); b.close()


def test_a_peer_that_lets_too_much_pile_up_is_dropped(monkeypatch):
    monkeypatch.setattr(P, "OUTQ_MAX_BYTES", 2_000_000)
    a, b = socket.socketpair()
    gone = threading.Event()
    p = P.PeerConnection(a, ("x", 1), on_message=lambda *a: None, on_disconnect=lambda q: gone.set())
    ok = [p.send("tx", {"blob": "x" * 200_000}) for _ in range(60)]
    assert not all(ok) and gone.wait(2) and not p.connected
    b.close()
