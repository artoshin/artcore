"""A busy peer is not a hostile one (testnet 3, 19 December): one hard limit of 1,000 messages a minute dropped the seed's
link during a spam test -- silently, for minutes -- and the network mined in two halves. Now a peer past its handshake has
its relay messages ignored past RELAY_SOFT_LIMIT (blocks still pass) and is dropped only past FLOOD_LIMIT; every lost link
is logged with its reason; the ilocks survive a restart (ilocks.json) and a mined pair keeps its ilocks for the proofs."""
import json

from artcoin.network import p2p as P


class _Sock:
    closed = False

    def shutdown(self, *a): pass

    def close(self): self.closed = True


def _peer(handshaked):
    got, gone = [], []
    pc = P.PeerConnection(_Sock(), ("1.2.3.4", 1), lambda p, c, d: got.append(c), lambda p: gone.append(p.close_reason),
                          autostart=False)
    pc.handshaked = handshaked
    return pc, got, gone


def _feed(pc, cmd, n):
    frame = P.encode_msg(cmd, {"n": 1})
    for _ in range(n // 500):
        pc._buf += frame * 500
        pc._process_buf()


def test_a_busy_peer_keeps_its_link_and_only_its_relays_are_skipped(monkeypatch, capsys):
    monkeypatch.setattr(P, "RELAY_SOFT_LIMIT", 3000)
    monkeypatch.setattr(P, "FLOOD_LIMIT", 20000)
    pc, got, gone = _peer(True)
    _feed(pc, "tx", 5000)                           # 5x the old limit
    assert pc.connected and not gone
    assert got.count("tx") == 3000 and pc._relay_dropped == 2000
    _feed(pc, "block", 500)                         # blocks still pass
    assert got.count("block") == 500
    pc._msg_window -= 61                            # next minute: the count starts again, the skipped ones are logged
    _feed(pc, "ilock", 500)
    assert got.count("ilock") == 500
    assert "ignored 2000 relay messages" in capsys.readouterr().out
    pc._msg_window -= 61
    _feed(pc, "tx", 21000)                          # a real flood
    assert not pc.connected and gone and "flood" in gone[0]


def test_before_its_handshake_a_peer_still_has_the_small_limit():
    pc, got, gone = _peer(False)
    _feed(pc, "tx", 1500)
    assert not pc.connected and "before its handshake" in gone[0]


def test_a_lost_link_is_logged_with_its_reason(capsys):
    net = P.P2PNetwork("127.0.0.1", 0, chain_ref=[None])
    pc, _, _ = _peer(True)
    pc.listen_addr, pc.outbound = "149.28.21.138:6001", True
    pc.close_reason = "nothing received for 190 s (dead link)"
    net._on_disconnect(pc)
    out = capsys.readouterr().out
    assert "[P2P] disconnected from 149.28.21.138:6001 (outbound): nothing received for 190 s" in out
    assert net._wake.is_set()                       # the seed is redialled now
