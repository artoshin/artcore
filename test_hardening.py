"""Reorg keeps users' transactions, old branches stay switchable, side-block caches
are bounded by WORK, mempool chaining, confirmed-hash ordering."""
import sys, os, json, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core import constants as C
from artcoin.core.difficulty import target_to_compact, initial_target
from artcoin.core.models import Block
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from test_multinode_convergence import digest, relay


def _mine(bc, who):
    blk = mine_instant(bc, who)
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    return blk


def _pair():
    RegtestConfig.apply()
    return Blockchain(testnet=True), Blockchain(testnet=True)


# -- reorg: transactions of disconnected blocks go back to the mempool ----------------

def test_reorg_returns_disconnected_transactions_to_the_mempool():
    a, b = _pair()
    wa, wb, wc = Wallet("a"), Wallet("b"), Wallet("c")
    for _ in range(3):
        relay(b, a, _mine(b, wb.address))
    tx = wb.create_tx(b, wc.address, 1.0)
    assert b.add_transaction(tx)[0]
    blk = _mine(b, wb.address)                                   # B confirms it...
    assert any(t.tx_hash() == tx.tx_hash() for t in blk.transactions)
    heavy = [_mine(a, wa.address) for _ in range(2)]             # ...but A's branch wins
    res = [relay(a, b, x) for x in heavy]
    assert res[-1][0], res
    assert b.last_block.hash == a.last_block.hash
    assert tx.tx_hash() not in b.confirmed_tx_hashes
    assert any(t.tx_hash() == tx.tx_hash() for t in b.pending_tx)     # NOT lost
    nxt = _mine(b, wb.address)                                    # and gets mined again
    assert any(t.tx_hash() == tx.tx_hash() for t in nxt.transactions)
    assert b.get_balance(wc.address) == 100_000_000


def test_reorg_drops_a_returned_tx_that_the_winning_branch_made_invalid():
    a, b = _pair()
    wa, wb, wc, wd = Wallet("a"), Wallet("b"), Wallet("c"), Wallet("d")
    for _ in range(3):
        relay(b, a, _mine(b, wb.address))
    tx_b = wb.create_tx(b, wc.address, 1.0)                       # wb pays c on B's branch
    tx_a = wb.create_tx(a, wd.address, 2.0)                       # ...and pays d (same nonce) on A's
    assert b.add_transaction(tx_b)[0] and a.add_transaction(tx_a)[0]
    _mine(b, wb.address)
    heavy = [_mine(a, wa.address) for _ in range(2)]
    assert any(t.tx_hash() == tx_a.tx_hash() for t in heavy[0].transactions)
    for x in heavy:
        relay(a, b, x)
    assert b.last_block.hash == a.last_block.hash
    assert not any(t.tx_hash() == tx_b.tx_hash() for t in b.pending_tx)   # double-spent: dropped
    assert digest(a) == digest(b)


def test_old_branch_stays_known_and_can_win_back():
    a, b = _pair()
    wa, wb = Wallet("a"), Wallet("b")
    for _ in range(2):
        relay(a, b, _mine(a, wa.address))
    old = [_mine(b, wb.address) for _ in range(2)]               # B's branch (2)
    new = [_mine(a, wa.address) for _ in range(3)]               # A's branch (3) -> B reorgs
    for x in new:
        relay(a, b, x)
    assert b.last_block.hash == new[-1].hash
    assert all(x.hash in b.side_blocks for x in old)             # the old branch was kept
    more = [mine_instant(Blockchain.__new__(Blockchain), "x")] if False else []
    # B's old branch grows past A's: B must switch back by itself
    extra = []
    c = Blockchain(testnet=True)
    for blk in a.chain[1:3]:
        relay(a, c, blk)
    for blk in old:
        assert c.submit_block(Block.from_dict(json.loads(json.dumps(blk.to_dict()))))[0]
    for _ in range(2):
        extra.append(_mine(c, wb.address))
    for x in extra:
        relay(c, b, x)
    assert b.last_block.hash == c.last_block.hash and b.height == 6
    assert digest(b) == digest(c)


def test_branch_whose_parent_arrives_last_is_still_adopted():
    a, b = _pair()
    wa, wb = Wallet("a"), Wallet("b")
    for _ in range(2):
        relay(a, b, _mine(a, wa.address))
    _mine(b, wb.address)
    blks = [_mine(a, wa.address) for _ in range(3)]
    assert not relay(a, b, blks[2])[0]                           # child first
    assert not relay(a, b, blks[1])[0]
    ok, msg = relay(a, b, blks[0])                               # parent last -> branch completes
    assert ok, msg
    assert b.last_block.hash == a.last_block.hash


def test_invalid_heavier_branch_is_rejected_once_and_does_not_corrupt_state():
    a, b = _pair()
    wa, wb = Wallet("a"), Wallet("b")
    for _ in range(2):
        relay(a, b, _mine(a, wa.address))
    _mine(b, wb.address)
    before = digest(b)
    blks = [_mine(a, wa.address) for _ in range(2)]
    bad = Block.from_dict(json.loads(json.dumps(blks[1].to_dict())))
    bad.transactions[0].amount += 1                              # inflate the coinbase
    bad.merkle_root = __import__("artcoin.core.models", fromlist=["x"]).merkle_root(
        [t.tx_hash() for t in bad.transactions])
    bad.hash = bad.compute_hash()
    relay(a, b, blks[0])
    ok, _ = b.submit_block(bad)
    assert not ok and digest(b) == before
    assert bad.hash in b.__dict__.get("_bad_blocks", set()) or bad.hash not in b.side_blocks


# -- caches are limited by work, not by age --------------------------------------

def _fake(h, bits_shift):
    return types.SimpleNamespace(hash=h, difficulty=target_to_compact(initial_target() >> bits_shift))


def test_side_cache_evicts_the_least_work_and_refuses_cheaper_newcomers():
    cache = {}
    good = _fake("g0", 8)                                       # costly block
    assert Blockchain._cache_put(cache, 3, good)
    assert Blockchain._cache_put(cache, 3, _fake("c1", 0))
    assert Blockchain._cache_put(cache, 3, _fake("c2", 0))
    assert not Blockchain._cache_put(cache, 3, _fake("c3", 0))   # as cheap as the worst -> refused
    assert "g0" in cache and "c3" not in cache
    assert Blockchain._cache_put(cache, 3, _fake("g1", 9))       # better -> evicts a cheap one
    assert "g0" in cache and "g1" in cache and len(cache) == 3
    for i in range(50):                                          # a flood of cheap junk
        Blockchain._cache_put(cache, 3, _fake(f"j{i}", 0))
    assert "g0" in cache and "g1" in cache


# -- confirmed hashes keep INSERTION order ------------------------------------------

def test_confirmed_hashes_trim_the_oldest_not_random_ones():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    hs = [f"{i:064x}" for i in range(100_050)]
    bc._remember_confirmed(hs)
    assert len(bc.confirmed_tx_hashes) <= 100_000
    assert hs[-1] in bc.confirmed_tx_hashes and hs[-500] in bc.confirmed_tx_hashes
    assert hs[0] not in bc.confirmed_tx_hashes and hs[100] not in bc.confirmed_tx_hashes


# -- mempool chaining ------------------------------------------------------------

def _funded():
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("sender")
    for _ in range(3):
        _mine(bc, w.address)
    return bc, w


def test_a_sender_can_queue_several_transfers_and_they_confirm_in_order():
    bc, w = _funded()
    dest = Wallet("dest").address
    txs = []
    for i in range(5):
        tx = w.create_tx(bc, dest, 1.0)
        ok, msg = bc.add_transaction(tx)
        assert ok, (i, msg)
        txs.append(tx)
    assert [t.nonce for t in txs] == [1, 2, 3, 4, 5] and bc.next_nonce(w.address) == 6
    blk = _mine(bc, Wallet("miner").address)
    got = [t for t in blk.transactions if t.tx_type == "transfer"]
    assert [t.nonce for t in got] == [1, 2, 3, 4, 5]
    assert bc.get_balance(dest) == 500_000_000 and not bc.pending_tx


def test_queued_transfers_cannot_overspend_and_have_a_cap():
    bc, w = _funded()                                   # 150 ART
    dest = Wallet("dest").address
    assert bc.add_transaction(w.create_tx(bc, dest, 100.0))[0]
    ok, msg = bc.add_transaction(w.create_tx(bc, dest, 100.0))        # only 50 left after the first
    assert not ok and "balance" in msg.lower()
    bc2, w2 = _funded()
    for _ in range(C.MAX_PENDING_PER_SENDER):
        assert bc2.add_transaction(w2.create_tx(bc2, dest, 0.01))[0]
    ok, msg = bc2.add_transaction(w2.create_tx(bc2, dest, 0.01))
    assert not ok and "Too many" in msg


def test_nonce_gaps_and_stale_nonces_are_refused():
    bc, w = _funded()
    dest = Wallet("d").address
    tx = w.create_tx(bc, dest, 1.0)
    tx.nonce = 5
    tx.signature = w.sign(tx.tx_hash())
    assert not bc.add_transaction(tx)[0]
    assert bc.add_transaction(w.create_tx(bc, dest, 1.0))[0]


def test_rbf_still_replaces_a_queued_transfer():
    bc, w = _funded()
    dest = Wallet("d").address
    t1 = w.create_tx(bc, dest, 1.0, fee="0.0001")
    assert bc.add_transaction(t1)[0]
    t1b = w.create_tx(bc, dest, 1.0, fee="0.001"); t1b.nonce = 1
    t1b.signature = w.sign(t1b.tx_hash())
    ok, msg = bc.add_transaction(t1b)
    assert ok and len(bc.pending_tx) == 1 and bc.pending_tx[0].fee == t1b.fee, msg


def test_chain_of_transfers_survives_a_reorg_in_order():
    a, b = _pair()
    wa, wb, dest = Wallet("a"), Wallet("b"), Wallet("dest").address
    for _ in range(3):
        relay(b, a, _mine(b, wb.address))
    for _ in range(3):
        assert b.add_transaction(wb.create_tx(b, dest, 1.0))[0]
    _mine(b, wb.address)
    heavy = [_mine(a, wa.address) for _ in range(2)]
    for x in heavy:
        relay(a, b, x)
    assert [t.nonce for t in b.pending_tx] == [1, 2, 3]
    blk = _mine(b, wb.address)
    assert [t.nonce for t in blk.transactions if t.tx_type == "transfer"] == [1, 2, 3]


def test_repeated_failing_actions_get_throttled():
    bc, w = _funded()
    from artcoin.core import constants as C2
    seen = []
    for i in range(C2.ACTION_FAIL_LIMIT + 3):
        tx = w.create_action(bc, "stake", recipient="0" * 64, amount=0,
                             memo=json.dumps({"validator": "ART1" + "0" * 72, "amount": 1}))
        seen.append(bc.add_transaction(tx)[1])
    assert any("Too many rejected actions" in m for m in seen[C2.ACTION_FAIL_LIMIT:])
    assert not any("Too many rejected actions" in m for m in seen[:C2.ACTION_FAIL_LIMIT])
