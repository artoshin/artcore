"""The chainstate must not grow with every output ever created, and reorg anchors must not keep full state copies in memory.

Testnet, block 59,634: the chainstate snapshot was 99 MB, 57 MB of it spent outputs that were never deleted (only marked
spent), and three reorg anchors of 94 MB each stayed in memory for good. A 1 GB seed ran out of memory and stopped
answering; a peer that waited for it forked."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.state_hash import state_hash
from artcoin.core.utxo import UTXOSet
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


def _busy_chain(db=None, blocks=60):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    bc = Blockchain(testnet=True, db_path=db) if db else Blockchain(testnet=True)
    m, u, v = Wallet("ss-m"), Wallet("ss-u"), Wallet("ss-v")
    for i in range(blocks):
        txs = []
        if i > 2:
            txs.append(m.create_tx(bc, u.address, 0.5, fee=0.001))
        if i > 5 and bc.get_balance(u.address) > 10 ** 8:
            txs.append(u.create_tx(bc, v.address, 0.2, fee=0.001))
        _mine(bc, m.address, txs)
    return bc, (m, u, v)


def test_spent_outputs_are_deleted_and_never_written():
    bc, _ = _busy_chain()
    assert all(not x.spent for x in bc.utxo._utxos.values())
    snap = bc.utxo.to_dict()
    assert "utxos" not in snap and len(snap["rows"]) == len(bc.utxo._utxos)      # rows of unspent outputs only
    total = sum(x.amount for x in bc.utxo._utxos.values())
    assert total == bc.utxo.total_supply() == sum(max(0, b) for b in bc.utxo._balances.values())


def test_a_snapshot_round_trip_and_an_old_snapshot_with_spent_outputs_give_the_same_state():
    bc, _ = _busy_chain()
    want = state_hash(bc)
    data = bc._state_snapshot_dict()
    assert state_hash(Blockchain._from_snapshot(data, list(bc.chain), True)) == want
    # a snapshot written before release63 still lists spent outputs: they are skipped on load
    old = dict(data)
    utx = {f"{r[0]}:{r[1]}": {"tx_hash": r[0], "out_idx": r[1], "owner": r[2], "amount": r[3], "block_idx": r[4],
                              "spent": False, "mint": r[5]} for r in data["utxo"]["rows"]}       # the pre-release64 form
    some_owner = next(iter(utx.values()))["owner"]
    for i in range(50):
        utx[f"{'ab' * 32}:{i}"] = {"tx_hash": "ab" * 32, "out_idx": i, "owner": some_owner, "amount": 10 ** 8,
                                   "block_idx": 3, "spent": True, "mint": 0}
    old["utxo"] = {"utxos": utx, "balances": data["utxo"]["balances"]}
    old["nfts"] = {k: n.to_dict() for k, n in bc.nfts.items()}                    # and the pre-release64 NFT form
    clone = Blockchain._from_snapshot(old, list(bc.chain), True)
    assert state_hash(clone) == want
    assert len(clone.utxo._utxos) == len(bc.utxo._utxos)
    assert list(clone.utxo._utxos) == list(bc.utxo._utxos)                        # creation (FIFO) order kept
    assert {k: n.to_dict() for k, n in clone.nfts.items()} == {k: n.to_dict() for k, n in bc.nfts.items()}


def test_spending_keeps_the_fifo_order_and_change_keys_of_a_set_that_kept_spent_outputs():
    """The same spends on a set that still holds spent outputs (as before) and on one that deletes them must leave the
    same unspent outputs, in the same order, with the same keys: other nodes may still run the old code."""
    a, b = UTXOSet(), UTXOSet()
    for s in (a, b):
        for i in range(6):
            s.add(f"{i:064x}", 0, "alice", 100 + i, 1)
    for i in range(20):                                   # padding that changes the set's size on one side only
        b.add(f"{i + 100:064x}", 0, "pad", 1, 1)
        b._deduct("pad", 1, 2, ref=f"pad{i}")
    for n, amt in enumerate((150, 7, 230, 1)):
        a._deduct("alice", amt, 3 + n, ref=f"t{n}")
        b._deduct("alice", amt, 3 + n, ref=f"t{n}")
    la = [(k, u.amount) for k, u in a._utxos.items() if u.owner == "alice"]
    lb = [(k, u.amount) for k, u in b._utxos.items() if u.owner == "alice"]
    assert la == lb and a.get_balance("alice") == b.get_balance("alice")


def test_stored_anchors_keep_no_state_in_memory_and_a_live_reorg_reads_them_from_disk(tmp_path):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    a = Blockchain(testnet=True, db_path=str(tmp_path / "chain.db"))
    b = Blockchain(testnet=True)
    ma, mb = Wallet("an-a"), Wallet("an-b")
    for _ in range(170):
        relay(a, b, _mine(a, ma.address))
    anchors = a.__dict__["_anchors"]
    assert anchors and all(d is None for _h, _x, d in anchors)              # only (height, hash) in memory
    assert all(a.store.load_anchor(h, x) for h, x, _d in anchors)            # the state is on disk
    _mine(a, ma.address)
    branch = [_mine(b, mb.address) for _ in range(3)]
    res = [relay(b, a, blk) for blk in branch]
    assert res[-1][0], res
    assert a.__dict__["last_replay"] < Blockchain.ANCHOR_STEP + 5           # replayed from a disk anchor
    assert state_hash(a) == state_hash(b)
    assert all(d is None for _h, _x, d in a.__dict__["_anchors"])


def test_an_anchor_whose_row_is_gone_falls_back_to_an_older_one_or_genesis(tmp_path):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    a = Blockchain(testnet=True, db_path=str(tmp_path / "chain.db"))
    b = Blockchain(testnet=True)
    ma, mb = Wallet("gn-a"), Wallet("gn-b")
    for _ in range(170):
        relay(a, b, _mine(a, ma.address))
    with a.store.conn:
        a.store.conn.execute("DELETE FROM anchors")
    _mine(a, ma.address)
    branch = [_mine(b, mb.address) for _ in range(3)]
    res = [relay(b, a, blk) for blk in branch]
    assert res[-1][0], res
    assert state_hash(a) == state_hash(b)


def test_the_compact_snapshot_is_smaller_and_restores_the_same_state():
    import json
    bc, _ = _busy_chain()
    new = bc._state_snapshot_dict()
    old = dict(new)
    old["utxo"] = {"utxos": {k: u.to_dict() for k, u in bc.utxo._utxos.items()}, "balances": new["utxo"]["balances"]}
    old["nfts"] = {k: n.to_dict() for k, n in bc.nfts.items()}
    assert len(json.dumps(new)) < 0.75 * len(json.dumps(old))
    a = Blockchain._from_snapshot(json.loads(json.dumps(new)), list(bc.chain), True)
    b = Blockchain._from_snapshot(json.loads(json.dumps(old)), list(bc.chain), True)
    assert state_hash(a) == state_hash(b) == state_hash(bc)
    assert list(a.utxo._utxos) == list(b.utxo._utxos) == list(bc.utxo._utxos)


def test_a_restart_reads_only_the_anchor_heads_and_checks_a_state_when_it_is_used(tmp_path):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    db = str(tmp_path / "chain.db")
    a, b = Blockchain(testnet=True, db_path=db), Blockchain(testnet=True)
    ma, mb = Wallet("hd-a"), Wallet("hd-b")
    for _ in range(170):
        relay(a, b, _mine(a, ma.address))
    a.flush_state()
    with a.store.conn:                       # the newest anchor is damaged on disk: it must be skipped when used
        top = max(h for h, _x, _d in a.__dict__["_anchors"])
        a.store.conn.execute("UPDATE anchors SET data = replace(data, '\"reward_pool\":', '\"reward_pool\": ') "
                             "WHERE height = ?", (top,))
    a.store.close()
    a2 = Blockchain.open_db(db, testnet=True)
    assert all(d is None for _h, _x, d in a2.__dict__["_anchors"])
    assert a2.store.load_anchor(top, a2.chain[top].hash) is None
    _mine(a2, ma.address)
    branch = [_mine(b, mb.address) for _ in range(3)]
    res = [relay(b, a2, blk) for blk in branch]
    assert res[-1][0], res
    assert state_hash(a2) == state_hash(b)

