"""ArtCoin -- Real 2-node P2P integration test (Step 5/6, Bitcoin-Core-style
functional test): two P2PNetwork instances on real localhost TCP sockets,
performing an actual handshake and block propagation -- not mocked.

This is exactly the kind of test that catches asymmetric protocol bugs a
unit test on a single side can't see (see test_handshake_completes_both_directions).
"""
import sys, os, socket, time, contextlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from artcoin.network.p2p import P2PNetwork


def _free_port() -> int:
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_until(predicate, timeout=3.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@pytest.fixture
def two_connected_nodes():
    RegtestConfig.apply()
    bc_a, bc_b = Blockchain(testnet=True), Blockchain(testnet=True)
    port_a, port_b = _free_port(), _free_port()
    net_a = P2PNetwork("127.0.0.1", port_a, chain_ref=[bc_a], testnet=True)
    net_b = P2PNetwork("127.0.0.1", port_b, chain_ref=[bc_b], testnet=True)
    net_a.start_server()
    net_b.start_server()
    time.sleep(0.1)
    net_a.connect("127.0.0.1", port_b)   # A dial hiisen tal, B accept hiisen tal
    _wait_until(lambda: net_a.peer_count() > 0 and net_b.peer_count() > 0)
    # Handshake (version/verack) bureh duustal huuleh -- es tegvel
    # broadcast() handshake haraahan duusaagui peer-d yu ch ilgeehgui ongorj,
    # dooröh testuud (mine hiigeed shuud broadcast hiideg) race condition-d
    # orj intermittent-eer unadag baisan.
    _wait_until(lambda: (net_a.get_peer_info() and net_a.get_peer_info()[0]["handshaked"])
                       and (net_b.get_peer_info() and net_b.get_peer_info()[0]["handshaked"]),
               timeout=3.0)
    yield net_a, net_b, bc_a, bc_b
    for net in (net_a, net_b):
        try:
            net._server.close()
        except Exception:
            pass


def test_handshake_completes_both_directions(two_connected_nodes):
    """
    regression test: omno connect hiisen tal (A) bish alganiin
    toogooor amjilttai handshaked boldog baisan -- accept hiisen
    tal (B) hezee ch handshaked boldoggui baih yostoi.
    """
    net_a, net_b, bc_a, bc_b = two_connected_nodes
    _wait_until(lambda: all(p["handshaked"] for p in net_a.get_peer_info())
                        and all(p["handshaked"] for p in net_b.get_peer_info()))
    a_info = net_a.get_peer_info()
    b_info = net_b.get_peer_info()
    assert len(a_info) == 1 and a_info[0]["handshaked"] is True
    assert len(b_info) == 1 and b_info[0]["handshaked"] is True


def test_block_propagates_from_initiator_to_acceptor(two_connected_nodes):
    """A block mined by A (the connecting side) must reach B (the accepting side)."""
    net_a, net_b, bc_a, bc_b = two_connected_nodes
    w = Wallet("miner")
    blk = mine_instant(bc_a, w.address)
    ok, msg = bc_a.submit_block(blk)
    assert ok, msg
    net_a.broadcast_block(blk)

    assert _wait_until(lambda: bc_b.height == bc_a.height, timeout=3.0)
    assert bc_b.chain[-1].hash == bc_a.chain[-1].hash


def test_block_propagates_from_acceptor_to_initiator(two_connected_nodes):
    """
    regression test: a block mined by B (the purely accepting side)
    must ALSO reach A (the connecting side) -- before the handshake fix,
    this direction didn't work at all (B's broadcast() sent nothing).
    """
    net_a, net_b, bc_a, bc_b = two_connected_nodes
    w = Wallet("miner2")
    blk = mine_instant(bc_b, w.address)
    ok, msg = bc_b.submit_block(blk)
    assert ok, msg
    net_b.broadcast_block(blk)

    assert _wait_until(lambda: bc_a.height == bc_b.height, timeout=3.0)
    assert bc_a.chain[-1].hash == bc_b.chain[-1].hash


def test_tx_propagates_between_nodes(two_connected_nodes):
    net_a, net_b, bc_a, bc_b = two_connected_nodes
    w = Wallet("sender")
    # A deer tuunii ogohiin tuld hoor tald adil balance baiguulahad hereg
    blk = mine_instant(bc_a, w.address)
    bc_a.submit_block(blk)
    net_a.broadcast_block(blk)
    _wait_until(lambda: bc_b.height == bc_a.height)

    w2 = Wallet("recipient")
    tx = w.create_tx(bc_a, w2.address, 1.0, fee=0.001)
    ok, msg = bc_a.add_transaction(tx)
    assert ok, msg
    net_a.broadcast_tx(tx)

    assert _wait_until(lambda: len(bc_b.pending_tx) == 1, timeout=3.0)
    assert bc_b.pending_tx[0].tx_hash() == tx.tx_hash()


def test_chainsync_catches_up_lagging_node():
    """
    Verifies over a real socket that ChainSync (headers-first sync) brings
    B up to A's height via the real getblocks->inv->getdata->block message
    chain.
    """
    from artcoin.network.sync import ChainSync
    RegtestConfig.apply()
    bc_a, bc_b = Blockchain(testnet=True), Blockchain(testnet=True)
    w = Wallet("miner")
    for _ in range(8):
        bc_a.submit_block(mine_instant(bc_a, w.address))
    assert bc_a.height == 8 and bc_b.height == 0

    port_a, port_b = _free_port(), _free_port()
    net_a = P2PNetwork("127.0.0.1", port_a, chain_ref=[bc_a], testnet=True)
    net_b = P2PNetwork("127.0.0.1", port_b, chain_ref=[bc_b], testnet=True)
    net_a.start_server(); net_b.start_server()
    time.sleep(0.1)
    net_b.connect("127.0.0.1", port_a)   # B (the lagging side) connects to A
    _wait_until(lambda: (net_b.get_peer_info() and net_b.get_peer_info()[0]["handshaked"]))

    sync_b = ChainSync([bc_b], net_b)
    sync_b.start_sync()
    try:
        assert _wait_until(lambda: bc_b.height == bc_a.height, timeout=5.0), \
            f"sync did not finish: B height={bc_b.height}, A height={bc_a.height}"
        assert bc_b.chain[-1].hash == bc_a.chain[-1].hash
        assert bc_b.is_valid()
    finally:
        sync_b.stop()
        for net in (net_a, net_b):
            try: net._server.close()
            except Exception: pass


def test_peer_disconnect_removes_from_peer_list(two_connected_nodes):
    net_a, net_b, bc_a, bc_b = two_connected_nodes
    assert net_a.peer_count() == 1
    peer = list(net_a.peers.values())[0]
    peer.force_close()
    assert _wait_until(lambda: net_a.peer_count() == 0, timeout=3.0)
