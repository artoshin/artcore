"""ArtCoin -- ChainStore (SQLite persistence) tests -- Step 5/6 coverage gap.

storage.py had 0% test coverage despite being the whole point of Step 3.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.core.storage import ChainStore
from artcoin.core.models import Block, Transaction, merkle_root


def _dummy_block(index, prev_hash="0"*64, miner="M"):
    tx = Transaction(sender="0"*64, recipient="ART1x", amount=100, fee=0,
                     nonce=0, timestamp=index, tx_type="coinbase")
    b = Block(index=index, transactions=[tx], previous_hash=prev_hash,
             timestamp=index, nonce=0, miner=miner, difficulty=0,
             merkle_root=merkle_root([tx.tx_hash()]))
    b.hash = b.compute_hash()
    return b


def test_append_and_get_block(tmp_path):
    store = ChainStore(str(tmp_path / "chain.db"))
    b0 = _dummy_block(0)
    store.append_block(b0)
    got = store.get_block(0)
    assert got.hash == b0.hash
    assert got.index == 0
    store.close()


def test_get_block_by_hash(tmp_path):
    store = ChainStore(str(tmp_path / "chain.db"))
    b0 = _dummy_block(0)
    store.append_block(b0)
    got = store.get_block_by_hash(b0.hash)
    assert got is not None and got.hash == b0.hash
    assert store.get_block_by_hash("nonexistent" * 8) is None
    store.close()


def test_tip_height_empty_and_after_inserts(tmp_path):
    store = ChainStore(str(tmp_path / "chain.db"))
    assert store.tip_height() == -1
    store.append_block(_dummy_block(0))
    store.append_block(_dummy_block(1, prev_hash="a"*64))
    assert store.tip_height() == 1
    store.close()


def test_iter_blocks_streams_in_order(tmp_path):
    store = ChainStore(str(tmp_path / "chain.db"))
    for i in range(10):
        store.append_block(_dummy_block(i, prev_hash=str(i).zfill(64)))
    heights = [b.index for b in store.iter_blocks(0)]
    assert heights == list(range(10))
    partial = [b.index for b in store.iter_blocks(5)]
    assert partial == list(range(5, 10))
    store.close()


def test_truncate_from_removes_tail(tmp_path):
    store = ChainStore(str(tmp_path / "chain.db"))
    for i in range(5):
        store.append_block(_dummy_block(i, prev_hash=str(i).zfill(64)))
    store.truncate_from(3)
    assert store.tip_height() == 2
    assert store.block_count() == 3
    store.close()


def test_append_block_replace_same_height(tmp_path):
    """INSERT OR REPLACE: if a different block arrives at the same height, replace it (reorg support)."""
    store = ChainStore(str(tmp_path / "chain.db"))
    b0a = _dummy_block(0, miner="A")
    b0b = _dummy_block(0, miner="B")
    store.append_block(b0a)
    store.append_block(b0b)
    assert store.block_count() == 1
    assert store.get_block(0).miner == "B"
    store.close()


def test_state_snapshot_roundtrip(tmp_path):
    store = ChainStore(str(tmp_path / "chain.db"))
    state = {"utxo": {"balances": {"ART1x": 500}}, "difficulty": 4}
    store.save_state_snapshot(7, state)
    result = store.load_state_snapshot()
    assert result is not None
    height, data = result
    assert height == 7
    assert data == state
    store.close()


def test_load_state_snapshot_empty_db_returns_none(tmp_path):
    store = ChainStore(str(tmp_path / "chain.db"))
    assert store.load_state_snapshot() is None
    store.close()


def test_snapshot_overwrite_not_append(tmp_path):
    """Every snapshot write REPLACES the old one -- doesn't accumulate (O(1) size)."""
    store = ChainStore(str(tmp_path / "chain.db"))
    for h in range(20):
        store.save_state_snapshot(h, {"height_marker": h})
    height, data = store.load_state_snapshot()
    assert height == 19
    assert data == {"height_marker": 19}
    # the meta table must only ever have one row (no duplicates)
    row = store.conn.execute("SELECT COUNT(*) FROM meta WHERE key='chainstate'").fetchone()
    assert row[0] == 1
    store.close()


def test_context_manager_closes(tmp_path):
    path = str(tmp_path / "chain.db")
    with ChainStore(path) as store:
        store.append_block(_dummy_block(0))
    # reopening it must show the previous data was preserved
    store2 = ChainStore(path)
    assert store2.tip_height() == 0
    store2.close()


def test_wal_mode_enabled(tmp_path):
    """Crash-safety: verify journal_mode is WAL."""
    store = ChainStore(str(tmp_path / "chain.db"))
    mode = store.conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"
    store.close()
