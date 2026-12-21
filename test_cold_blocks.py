"""Blocks below the hot window keep only their header in memory and are read back from the database on use (release65).

Testnet, block 60,000: 199 MB of blocks took about 300 MB of a 1 GB seed, and the number grew with every block. The
answers must stay exactly the same; only where the bytes live changes. Request paths must not read cold blocks back
(a /stats or a prefix search used to walk the whole chain)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, ColdBlock
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.state_hash import state_hash
from artcoin.explorer.server import create_explorer
from artcoin.wallet.wallet import Wallet
from test_multinode_convergence import relay

HOT = 20


@pytest.fixture(autouse=True)
def _small_hot_window(monkeypatch):
    monkeypatch.setattr(Blockchain, "HOT_BLOCKS", HOT)


def _mine(bc, who, txs=()):
    for tx in txs:
        ok, msg = bc.add_transaction(tx)
        assert ok, msg
    blk = mine_instant(bc, who)
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    return blk


def _pair(tmp_path, n=120):
    """The same blocks on a chain with a database (cools down) and on one without (stays whole)."""
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    a = Blockchain(testnet=True, db_path=str(tmp_path / "chain.db"))
    b = Blockchain(testnet=True)
    ws = [Wallet(f"cold{i}") for i in range(3)]
    for i in range(n):
        txs = []
        if i > 3:
            s, r = ws[i % 3], ws[(i + 1) % 3]
            if a.get_balance(s.address) > 10 ** 8:
                txs.append(s.create_tx(a, r.address, 0.2, fee=0.001))
        relay(a, b, _mine(a, ws[i % 3].address, txs))
    return a, b, ws


def test_old_blocks_go_cold_and_answer_exactly_like_whole_ones(tmp_path):
    a, b, ws = _pair(tmp_path)
    kinds = [type(x) for x in a.chain]
    assert kinds[0] is Block and all(k is ColdBlock for k in kinds[1:len(a.chain) - HOT])
    assert all(k is Block for k in kinds[len(a.chain) - HOT:])
    assert all(type(x) is Block for x in b.chain)                 # no database: nothing to read back from
    for i in (1, 7, 50, len(a.chain) - HOT - 1):
        assert a.chain[i].to_dict() == b.chain[i].to_dict()
        assert a.chain[i] == b.chain[i] and a.chain[i].compute_hash() == a.chain[i].hash
    assert state_hash(a) == state_hash(b)
    sa, sb = a.stats(), b.stats()
    for k in ("total_tx", "user_tx", "avg_art", "best_art", "valid", "total_supply"):
        assert sa[k] == sb[k], k
    for w in ws:
        assert a.get_address_txs(w.address) == b.get_address_txs(w.address)


def test_request_paths_do_not_read_cold_blocks(tmp_path):
    a, b, ws = _pair(tmp_path)
    c = create_explorer([a]).test_client()
    old_tx = next(t for x in b.chain[5:40] for t in x.transactions if t.tx_type == "transfer")
    a.__dict__.pop("_cold_cache", None)
    a.__dict__["_cold_loads"] = 0
    a.__dict__.pop("_agg_cache", None)
    a.__dict__.pop("_utx_cache", None)
    for path in ("/stats", f"/search?q={'ab' * 8}", "/search?q=deadbeef00", "/chain?size=10",
                 f"/address/{ws[0].address}/txs?type=mining&limit=5"):            # the newest 5: all hot
        assert c.get(path).status_code in (200, 404), path
    assert a.__dict__["_cold_loads"] == 0
    # a page of an address' history reads at most the blocks of the rows it shows (counting and filtering read none)
    r = c.get(f"/address/{ws[0].address}/txs?type=art&offset=10&limit=5").get_json()
    assert len(r["txs"] if "txs" in r else r["items"]) == 5 and 0 < a.__dict__["_cold_loads"] <= 5
    a.__dict__["_cold_loads"] = 0
    # what does need an old block reads exactly that block
    r = c.get(f"/tx/{old_tx.tx_hash()}").get_json()
    assert r["block_idx"] < len(a.chain) - HOT and a.__dict__["_cold_loads"] == 1
    assert a.find_tx(old_tx.tx_hash()[:14])[1].tx_hash() == old_tx.tx_hash()


def test_counts_by_kind_come_from_the_index(tmp_path):
    a, b, ws = _pair(tmp_path)
    ca, cb = create_explorer([a]).test_client(), create_explorer([b]).test_client()
    for w in ws:
        for q in ("", "?type=art", "?type=mining", "?offset=30&limit=10"):
            ra = ca.get(f"/address/{w.address}/txs{q}").get_json()
            rb = cb.get(f"/address/{w.address}/txs{q}").get_json()
            assert ra == rb, (w.address, q)


def test_a_restart_and_a_reorg_keep_the_same_answers(tmp_path):
    a, b, ws = _pair(tmp_path)
    want_stats = {k: b.stats()[k] for k in ("total_tx", "user_tx", "avg_art", "best_art", "valid")}
    a.flush_state()
    a.store.close()
    a2 = Blockchain.open_db(str(tmp_path / "chain.db"), testnet=True)
    assert all(type(x) is ColdBlock for x in a2.chain[1:len(a2.chain) - HOT])
    assert {k: a2.stats()[k] for k in want_stats} == want_stats
    assert state_hash(a2) == state_hash(b)
    # a heavier branch from a few blocks back: adopted across the hot window, totals still right
    c = Blockchain(testnet=True)
    for blk in b.chain[1:]:
        assert c.submit_block(blk)[0]
    _mine(a2, ws[0].address)
    branch = [_mine(c, ws[1].address) for _ in range(3)]
    assert [relay(c, a2, x) for x in branch][-1][0]
    assert a2.last_block.hash == c.last_block.hash and state_hash(a2) == state_hash(c)
    got, full = a2.stats(), c.stats()
    for k in ("total_tx", "user_tx", "avg_art", "best_art", "valid"):
        assert got[k] == full[k], k
    for _ in range(HOT + 5):                         # and the window keeps moving
        relay(a2, c, _mine(a2, ws[2].address))
    assert all(type(x) is ColdBlock for x in a2.chain[1:len(a2.chain) - HOT])
    got, full = a2.stats(), c.stats()
    for k in ("total_tx", "user_tx", "avg_art", "best_art", "valid"):
        assert got[k] == full[k], k


def test_a_cold_block_is_read_only_and_a_replay_takes_its_body(tmp_path):
    a, b, ws = _pair(tmp_path, n=60)
    cold = a.chain[5]
    assert type(cold) is ColdBlock
    with pytest.raises(AttributeError):
        cold.nft = None
    fresh = Blockchain(testnet=True)
    for blk in a.chain[1:]:                          # cold ones too: submit_block reads their bodies
        ok, msg = fresh.submit_block(blk)
        assert ok, msg
    assert state_hash(fresh) == state_hash(a)
