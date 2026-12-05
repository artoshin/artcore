"""M1: the address table can no longer be poisoned for good by an early flood (eclipse risk)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.network import p2p as P
from artcoin.network.p2p import P2PNetwork


def _net():
    return P2PNetwork("127.0.0.1", 0, chain_ref=[None])


def test_netgroups():
    g = P2PNetwork.netgroup
    assert g("8.8.4.4:6000") == g("8.8.200.1:6001") == "8.8.0.0/16"
    assert g("8.9.4.4:6000") != g("8.8.4.4:6000")
    assert g("127.0.0.1:6001") != g("127.0.0.1:6002")            # local test setups are not grouped
    assert g("Seed1.Example.org:5000") == "seed1.example.org"


def test_one_netgroup_cannot_fill_the_table():
    net = _net()
    with net._lock:
        added = sum(net._learn(f"8.8.{i // 250}.{i % 250 + 1}:6000") for i in range(500))
    assert added == P2PNetwork.MAX_PER_NETGROUP
    assert net._learn("9.9.9.9:6000")


def test_a_full_table_still_takes_new_addresses_and_drops_failed_ones_first():
    net = _net()
    with net._lock:
        i = 0
        while len(net.known_peers) < P.MAX_KNOWN_PEERS:          # junk from many /16s
            net._learn(f"{20 + i // 30000}.{(i // 30) % 250}.{i % 30}.1:6000")
            i += 1
        junk = sorted(net.known_peers)[0]
        net._fails[junk] = (3, 0)
        assert net._learn("1.2.3.4:6000")                        # used to be refused for ever once full
    assert "1.2.3.4:6000" in net.known_peers and junk not in net.known_peers
    assert len(net.known_peers) == P.MAX_KNOWN_PEERS


def test_an_address_that_never_answers_is_forgotten(monkeypatch):
    net = _net()
    net.known_peers.add("10.255.255.1:1")
    monkeypatch.setattr(net, "_try_connect", lambda h, p: False)
    for _ in range(P2PNetwork.MAX_DIAL_FAILS):
        net._dial("10.255.255.1:1")
    assert "10.255.255.1:1" not in net.known_peers
