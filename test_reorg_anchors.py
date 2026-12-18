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


def _index_of(bc):
    return ({a: list(v) for a, v in bc._tx_index.items() if v}, dict(bc._txh_index))


def test_after_an_anchor_reorg_the_address_index_equals_a_full_rebuild():
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    ma, mb, u, v = Wallet("idx-a"), Wallet("idx-b"), Wallet("idx-u"), Wallet("idx-v")
    for i in range(160):
        txs = [ma.create_tx(a, u.address, 1.0, fee=0.001)] if i > 3 and i % 5 == 0 else []
        relay(a, b, _mine(a, ma.address, txs))
    _mine(a, ma.address, [ma.create_tx(a, v.address, 2.0, fee=0.001)])     # A's own block, with a payment in it
    branch = [_mine(b, mb.address, [ma.create_tx(b, u.address, 3.0, fee=0.001)] if k == 1 else []) for k in range(3)]
    res = [relay(b, a, blk) for blk in branch]
    assert res[-1][0], res
    assert a.__dict__["last_replay"] < Blockchain.ANCHOR_STEP + 5
    fresh = Blockchain(testnet=True)
    for blk in a.chain[1:]:
        ok, msg = fresh.submit_block(blk)
        assert ok, msg
    assert _index_of(a) == _index_of(fresh)
    assert a.confirmed_tx_hashes == fresh.confirmed_tx_hashes


def test_a_restarted_node_keeps_its_anchors_and_does_not_replay_from_genesis(tmp_path):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    db = str(tmp_path / "chain.db")
    a, b = Blockchain(testnet=True, db_path=db), Blockchain(testnet=True)
    ma, mb = Wallet("rs-a"), Wallet("rs-b")
    for _ in range(170):
        relay(a, b, _mine(a, ma.address))
    stored = [h for h, _, _ in a.__dict__["_anchors"]]
    assert stored
    a.flush_state()
    a.store.close()
    a2 = Blockchain.open_db(db, testnet=True)
    assert [h for h, _, _ in a2.__dict__["_anchors"]] == stored            # read back from disk
    _mine(a2, ma.address)
    branch = [_mine(b, mb.address) for _ in range(3)]
    res = [relay(b, a2, blk) for blk in branch]
    assert res[-1][0], res
    assert a2.__dict__["last_replay"] < Blockchain.ANCHOR_STEP + 5
    assert state_hash(a2) == state_hash(b)


def test_a_database_without_stored_anchors_starts_from_its_snapshot(tmp_path):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    db = str(tmp_path / "chain.db")
    a, b = Blockchain(testnet=True, db_path=db), Blockchain(testnet=True)
    ma, mb = Wallet("old-a"), Wallet("old-b")
    for _ in range(40):
        relay(a, b, _mine(a, ma.address))
    a.flush_state()
    a.store.save_anchors([])                                                # as written before anchors were stored
    a.store.close()
    a2 = Blockchain.open_db(db, testnet=True)
    assert [h for h, _, _ in a2.__dict__["_anchors"]] == [40]
    _mine(a2, ma.address)
    _mine(a2, ma.address)
    branch = [_mine(b, mb.address) for _ in range(4)]
    res = [relay(b, a2, blk) for blk in branch]
    assert res[-1][0], res
    assert a2.__dict__["last_replay"] <= 4
    assert state_hash(a2) == state_hash(b)


def test_an_edited_stored_anchor_is_not_trusted(tmp_path):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    db = str(tmp_path / "chain.db")
    a = Blockchain(testnet=True, db_path=db)
    ma = Wallet("ed-a")
    for _ in range(80):
        _mine(a, ma.address)
    a.flush_state()
    with a.store.conn:
        a.store.conn.execute("UPDATE anchors SET data = replace(data, '\"reward_pool\":', '\"reward_pool\": ')")
    assert a.store.load_anchors() == []
    a.store.close()
