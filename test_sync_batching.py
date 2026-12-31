"""ArtCoin -- initial-sync behaviour: whole-batch getdata, no rate-limit
disconnects for solicited blocks, no penalties for duplicate blocks, no
re-flooding of blocks fetched during sync."""
import sys, os, socket, time, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from artcoin.network.p2p import P2PNetwork, PeerConnection, encode_msg


class FakePeer:
    def __init__(self):
        self.addr = ("10.0.0.1", 5000)
        self.sent = []
        self.misbehavior_score = 0
        self.expected_blocks = 0
        self.sync_until = None
    def send(self, cmd, payload):
        self.sent.append((cmd, payload)); return True
    def force_close(self): pass


def _chain(n):
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("miner")
    for _ in range(n):
        ok, msg = bc.submit_block(mine_instant(bc, w.address)); assert ok, msg
    return bc


def _net(bc):
    return P2PNetwork("127.0.0.1", 0, chain_ref=[bc])


def _inv(heights):
    return {"items": [{"type": "block", "hash": f"h{h}", "height": h} for h in heights]}


def test_inv_requests_whole_batch_in_chunks_of_50():
    net, peer = _net(_chain(0)), FakePeer()
    net._on_inv(peer, _inv(range(1, 501)))
    getdata = [p for c, p in peer.sent if c == "getdata"]
    assert len(getdata) == 10 and all(len(p["items"]) <= 50 for p in getdata)
    assert sorted(i["height"] for p in getdata for i in p["items"]) == list(range(1, 501))
    assert peer.expected_blocks == 500 and peer.sync_until == 500


def test_inv_skips_blocks_we_already_have():
    bc = _chain(10)
    net, peer = _net(bc), FakePeer()              # we have heights 0..10
    inv = _inv(range(5, 31))
    for it in inv["items"]:                       # blocks we really have carry their real hash
        if it["height"] <= 10:
            it["hash"] = bc.chain[it["height"]].hash
    net._on_inv(peer, inv)
    asked = sorted(i["height"] for c, p in peer.sent for i in p["items"])
    assert asked == list(range(11, 31))


def test_solicited_blocks_sync_then_request_next_batch_without_reflooding():
    src = _chain(30)
    dst = Blockchain(testnet=True)
    net, peer = _net(dst), FakePeer()
    flooded = []
    net.broadcast_except = lambda *a, **k: flooded.append(a)
    peer.sync_until = 30                           # a batch up to height 30 in flight
    for b in src.chain[1:]:
        net._on_block(peer, {"block": b.to_dict()})
    assert dst.height == 30 and dst.last_block.hash == src.last_block.hash
    assert peer.sync_until is None
    assert peer.sent[-1] == ("getblocks", {"from_height": 30, "limit": 500})
    assert flooded == []                           # synced blocks are not re-broadcast


def test_unsolicited_new_block_is_still_relayed():
    src = _chain(1)
    dst = Blockchain(testnet=True)
    net, peer = _net(dst), FakePeer()
    relayed = []
    net.broadcast_except = lambda *a, **k: relayed.append(a)
    net._on_block(peer, {"block": src.chain[1].to_dict()})
    assert dst.height == 1 and len(relayed) == 1


def test_duplicate_block_is_ignored_not_penalized():
    src = _chain(5)
    dst = Blockchain(testnet=True)
    net, peer = _net(dst), FakePeer()
    for b in src.chain[1:]:
        net._on_block(peer, {"block": b.to_dict()})
    for _ in range(20):                            # overlapping batches re-deliver
        net._on_block(peer, {"block": src.chain[2].to_dict()})
    assert peer.misbehavior_score == 0 and dst.height == 5


def _pump(n_msgs, expected):
    """Send n 'block' messages through a real PeerConnection; return (delivered, still_connected)."""
    a, b = socket.socketpair()
    got = []
    conn = PeerConnection(a, ("127.0.0.1", 1), lambda p, c, d: got.append(c), lambda p: None)
    conn.expected_blocks = expected
    payload = encode_msg("block", {"block": {}})
    b.sendall(payload * n_msgs)
    deadline = time.time() + 5
    while time.time() < deadline and len(got) < n_msgs and conn.connected:
        time.sleep(0.05)
    alive = conn.connected
    conn.connected = False
    for s in (a, b):
        try: s.close()
        except Exception: pass
    return len(got), alive


def test_solicited_blocks_are_exempt_from_flood_limit():
    delivered, alive = _pump(1500, expected=1500)
    assert delivered == 1500 and alive


def test_unsolicited_flood_still_disconnects_peer():
    delivered, alive = _pump(1500, expected=0)
    assert delivered <= 1000 and not alive
