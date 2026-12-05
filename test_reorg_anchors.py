"""H5: a reorganisation rebuilds the state from the newest in-memory anchor below the fork point and replays only the
blocks after it. The result must be byte-for-byte the state a full replay from genesis gives."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.state_hash import state_hash
from artcoin.wallet.wallet import Wallet
from test_multinode_convergence import relay


def _mine(bc, who, txs=()):
    for tx in txs:
        ok, msg = bc.add_transaction(tx)
        assert ok, msg
    blk = mine_instant(bc, who)
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    return blk


def _race(no_anchors: bool):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    if no_anchors:
        a.__dict__["_no_anchors"] = True
    ma, mb, u = Wallet("anc-a"), Wallet("anc-b"), Wallet("anc-u")
    for i in range(170):
        txs = [ma.create_tx(a, u.address, 1.0, fee=0.001)] if i > 3 and i % 7 == 0 else []
        relay(a, b, _mine(a, ma.address, txs))
    _mine(a, ma.address)                                        # A: one block of its own
    branch = [_mine(b, mb.address) for _ in range(3)]           # B: a heavier branch from the common tip
    res = [relay(b, a, blk) for blk in branch]
    assert res[-1][0], res
    return a, b


def test_a_reorg_replays_only_from_the_anchor_and_ends_in_the_same_state():
    a, b = _race(no_anchors=False)
    assert a.__dict__["last_replay"] < Blockchain.ANCHOR_STEP + 5          # not the whole chain
    assert a.last_block.hash == b.last_block.hash and state_hash(a) == state_hash(b)
    fresh = Blockchain(testnet=True)                                        # the same chain replayed from genesis
    for blk in a.chain[1:]:
        ok, msg = fresh.submit_block(blk)
        assert ok, msg
    assert state_hash(fresh) == state_hash(a)
    full, fb = _race(no_anchors=True)
    assert full.__dict__["last_replay"] > 160                               # the old way: everything from genesis
    assert state_hash(full) == state_hash(fb)


def test_anchors_stay_within_the_finality_window():
    a, _ = _race(no_anchors=False)
    hs = [h for h, _, _ in a.__dict__["_anchors"]]
    assert hs and hs == sorted(hs) and all(h % Blockchain.ANCHOR_STEP == 0 for h in hs)
    assert len([h for h in hs if h <= a.height - C.MAX_REORG_DEPTH]) <= 1
