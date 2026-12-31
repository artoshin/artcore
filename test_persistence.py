"""ArtCoin -- SQLite persistence: O(1) block writes, periodic snapshots,
crash recovery by replay, and one-time migration from the old chain.json.

Why this exists: the node used to rewrite the ENTIRE chain.json (chain + UTXO +
NFT store, indent=2) after every mined block -- ~10.8 MB per block at only
3,755 blocks, i.e. ~77 GB/day of writes, growing linearly with the chain.
"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core import constants as C
from artcoin.wallet.wallet import Wallet


def _mine(bc, w, n):
    for _ in range(n):
        ok, msg = bc.submit_block(mine_instant(bc, w.address))
        assert ok, msg


def _fingerprint(bc):
    return (bc.height, bc.last_block.hash, bc.utxo.total_supply(),
            len(bc.nfts), bc.difficulty)


@pytest.fixture
def env(tmp_path):
    RegtestConfig.apply()
    C.SNAPSHOT_INTERVAL = 10
    return str(tmp_path / "chain.db"), Wallet("miner")


def test_blocks_appended_every_block_snapshot_only_every_interval(env):
    db, w = env
    bc = Blockchain(testnet=True, db_path=db)
    calls = []
    real = bc.store.save_state_snapshot
    bc.store.save_state_snapshot = lambda h, s: (calls.append(h), real(h, s))[1]
    _mine(bc, w, 25)
    assert calls == [10, 20]                 # NOT one per block
    assert bc.store.block_count() == 26      # genesis + 25: every block persisted


def test_crash_recovery_replays_blocks_after_last_snapshot(env):
    db, w = env
    bc = Blockchain(testnet=True, db_path=db)
    _mine(bc, w, 25)
    before = _fingerprint(bc)
    assert bc.store.load_state_snapshot()[0] == 20    # snapshot is 5 blocks behind
    bc.store.conn.close()                             # "crash": no flush_state()

    reopened = Blockchain.open_db(db, testnet=True)
    assert _fingerprint(reopened) == before
    _mine(reopened, w, 3)                             # keeps working afterwards
    assert reopened.height == 28


def test_clean_shutdown_flush_leaves_nothing_to_replay(env):
    db, w = env
    bc = Blockchain(testnet=True, db_path=db)
    _mine(bc, w, 25)
    bc.flush_state()
    assert bc.store.load_state_snapshot()[0] == 25
    before = _fingerprint(bc)
    bc.close()
    assert _fingerprint(Blockchain.open_db(db, testnet=True)) == before


def test_corrupt_tail_block_is_truncated_not_fatal(env):
    db, w = env
    bc = Blockchain(testnet=True, db_path=db)
    _mine(bc, w, 25)
    conn = bc.store.conn
    row = conn.execute("SELECT data FROM blocks WHERE height=23").fetchone()
    d = json.loads(row[0]); d["nonce"] += 1               # hash no longer matches
    conn.execute("UPDATE blocks SET data=? WHERE height=23", (json.dumps(d),))
    conn.close()

    reopened = Blockchain.open_db(db, testnet=True)
    assert reopened.height == 22                          # stopped before bad block
    assert reopened.store.block_count() == 23             # bad tail removed from DB
    _mine(reopened, w, 2)                                 # chain continues


def test_migration_from_old_chain_json(env, tmp_path):
    db, w = env
    legacy = Blockchain(testnet=True)                     # old style: no store
    _mine(legacy, w, 25)
    json_path = str(tmp_path / "chain.json")
    legacy.save(json_path)
    before = _fingerprint(legacy)

    loaded = Blockchain.load(json_path, testnet=True)
    loaded.attach_store(db)
    assert loaded.store.block_count() == 26
    loaded.close()
    assert _fingerprint(Blockchain.open_db(db, testnet=True)) == before

    again = Blockchain.load(json_path, testnet=True)
    with pytest.raises(ValueError):
        again.attach_store(db)                            # refuses to overwrite a chain


# -- Threading: the node mines in one thread, serves HTTP/P2P in others -----------

def test_store_is_usable_from_other_threads(env):
    """Regression: sqlite3 connections default to check_same_thread=True, so a
    store opened in the main thread crashed the mining thread right after the
    first block ('SQLite objects created in a thread can only be used in that
    same thread') and the node silently stopped at height 1."""
    import threading
    db, w = env
    bc = Blockchain(testnet=True, db_path=db)          # opened in the main thread
    errors = []

    def worker():
        try:
            _mine(bc, w, 12)                           # submit_block -> store.append_block
            bc.flush_state()
        except Exception as e:                         # noqa
            errors.append(repr(e))

    def reader():
        try:
            for _ in range(50):
                bc.store.tip_height(); bc.store.block_count()
        except Exception as e:                         # noqa
            errors.append(repr(e))

    ts = [threading.Thread(target=worker), threading.Thread(target=reader)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert errors == []
    assert bc.store.block_count() == 13
