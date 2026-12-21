"""The address index keeps one int per (address, transaction) and leaves attestations out: it grew with every block
(each validator signs each block) and was one of the largest parts of a node's memory."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import artcoin.core.blockchain as B
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_attested, mine_instant
from artcoin.explorer.server import create_explorer
from artcoin.wallet.wallet import Wallet
from test_validator_lifecycle import _chain_at_validator_phase, _register_validator


def _attested_chain():
    bc, w = _chain_at_validator_phase()
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    _register_validator(bc, w, "Mythic", 50)
    for _ in range(110):                                                   # past the 100 blocks before it is active
        assert bc.submit_block(mine_attested(bc, w.address, w))[0]
    return bc, w


def test_attestations_are_in_blocks_but_not_in_the_index(monkeypatch):
    bc, w = _attested_chain()
    att = [(b, t) for b in bc.chain for t in b.transactions if t.tx_type == B.ATTEST_TYPE]
    assert len(att) > 5
    refs = bc.address_tx_refs(w.address)
    assert all(isinstance(r, int) for r in refs)
    assert all(bc.tx_ref(r)[1].tx_type != B.ATTEST_TYPE for r in refs)
    assert all(t.tx_hash() not in bc._txh_index for _, t in att)
    b, t = att[-1]
    assert bc.find_tx(t.tx_hash()) == (b, t)                               # a recent one is still found by /tx
    monkeypatch.setattr(B, "TX_LOOKUP_RECENT", 2)
    old_b, old_t = att[0]
    assert bc.find_tx(old_t.tx_hash()) is None                             # an old unindexed hash: no full-chain scan
    assert bc.find_tx("ab" * 32) is None


def test_entries_and_api_match_the_blocks():
    bc, w = _attested_chain()
    c = create_explorer([bc]).test_client()
    d = c.get(f"/address/{w.address}").get_json()
    refs = bc.address_tx_refs(w.address)
    assert d["tx_count"] == len(refs) and len(d["txs"]) == 20
    for e in d["txs"]:
        blk = bc.chain[e["block_idx"]]
        tx = next(t for t in blk.transactions if t.tx_hash() == e["tx_hash"])
        assert (e["sender"], e["recipient"], e["amount"], e["fee"], e["tx_type"], e["timestamp"]) == \
            (tx.sender, tx.recipient, tx.amount, tx.fee, tx.tx_type, tx.timestamp)
    assert d["first_seen"]["block_idx"] == bc.tx_ref(refs[0])[0].index
    h = c.get(f"/address/{w.address}/txs?limit=100").get_json()
    assert h["counts"]["all"] == len(refs) and h["counts"]["validator"] == 1    # the registration; no attestations
    assert c.get(f"/search?q={w.address}").get_json()["data"]["tx_count"] == len(refs)


def test_index_is_the_same_after_a_restart(tmp_path):
    RegtestConfig.apply()
    db = str(tmp_path / "chain.db")
    bc = Blockchain.open_db(db)
    a, b = Wallet("slim-a"), Wallet("slim-b")
    for i in range(30):
        if i > 8:
            assert bc.add_transaction(a.create_tx(bc, b.address, 0.5))[0]
        assert bc.submit_block(mine_instant(bc, a.address))[0]
    before = {k: list(v) for k, v in bc._tx_index.items()}
    txs_b = bc.get_address_txs(b.address)          # before closing: old blocks are read back from the database (cold)
    bc.store.close()
    again = Blockchain.open_db(db)
    assert {k: list(v) for k, v in again._tx_index.items()} == before
    assert again.get_address_txs(b.address) == txs_b
