"""A seed dialed by name and gossiped by IP address is one node: it is linked once and not dialed again and again."""
import time

from artcoin.core.blockchain import Blockchain
from artcoin.network.p2p import P2PNetwork


def _wait(cond, secs=15):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _node(port):
    n = P2PNetwork("127.0.0.1", port, [Blockchain(testnet=True)], testnet=True)
    n.start_server()
    return n


def test_a_seed_known_by_name_and_by_ip_is_not_redialed():
    a, b = _node(17611), _node(17612)
    try:
        name, ip = "localhost:17611", "127.0.0.1:17611"
        b.add_seed("localhost", 17611)
        b.connect("localhost", 17611)
        live = lambda: [p for p in b.peers.values() if p.connected and p.authenticated]
        assert _wait(lambda: len(live()) == 1)
        with b._lock:
            b.known_peers.add(ip)                              # what the other peers gossip
        assert ip not in b._connected_listen_addrs()
        b._dial(ip)                                            # the first dial finds out that it is the same node ...
        assert _wait(lambda: ip in b._addr_node)
        assert _wait(lambda: len(live()) == 1)
        assert {name, ip} <= b._connected_listen_addrs()       # ... and neither address is dialed again while linked
        dialed = []
        b._try_connect = lambda h, p: dialed.append((h, p)) or True
        for _ in range(3):
            b._maintain_once()
        assert dialed == []
        for p in live():                                       # the link goes down: both addresses may be dialed again
            p.connected = False
        assert not {name, ip} & b._connected_listen_addrs()
    finally:
        b.stop_server(); a.stop_server()
