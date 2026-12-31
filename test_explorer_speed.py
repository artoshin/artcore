"""Explorer endpoints that used to scan the whole chain on every call (testnet: /stats 3.8 s, /address 4.5 MB)."""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.explorer.server import create_explorer
from artcoin.wallet.wallet import Wallet


def _chain(n=40):
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    a, b = Wallet("speed-a"), Wallet("speed-b")
    for i in range(n):
        if i > 5 and i % 3 == 0:
            assert bc.add_transaction(a.create_tx(bc, b.address, 1.0))[0]
        assert bc.submit_block(mine_instant(bc, a.address))[0]
    return bc, a, b


def _full(bc):
    scores = [x.art_score.get("total", 0) for x in bc.chain[1:]]
    return {"total_tx": sum(len(x.transactions) for x in bc.chain), "valid": bc.is_valid(),
            "avg_art": round(sum(scores) / len(scores), 4), "best_art": round(max(scores), 4)}


def test_stats_aggregates_match_a_full_scan_and_extend_incrementally():
    bc, a, b = _chain()
    s = bc.stats()
    assert {k: s[k] for k in ("total_tx", "valid", "avg_art", "best_art")} == _full(bc)
    assert bc.submit_block(mine_instant(bc, b.address))[0]
    calls = []
    orig = type(bc.chain[-1]).compute_hash
    type(bc.chain[-1]).compute_hash = lambda self: (calls.append(1), orig(self))[1]
    try:
        s = bc.stats()
    finally:
        type(bc.chain[-1]).compute_hash = orig
    assert len(calls) == 1                                   # only the new block is re-hashed, not the chain
    assert {k: s[k] for k in ("total_tx", "valid", "avg_art", "best_art")} == _full(bc)


def test_stats_recompute_after_the_tip_changes_branch():
    bc, a, b = _chain(20)
    bc.stats()
    bc._agg_cache["hash"] = "f" * 64                          # as if the cached tip was reorganised away
    assert bc.stats()["total_tx"] == _full(bc)["total_tx"]


def test_tx_lookup_by_full_hash_and_prefix():
    bc, a, b = _chain(20)
    blk = next(x for x in bc.chain if len(x.transactions) > 1)
    tx = blk.transactions[-1]
    h = tx.tx_hash()
    assert bc.find_tx(h)[0].index == blk.index
    assert bc.find_tx(h[:12])[1].tx_hash() == h
    c = create_explorer([bc]).test_client()
    assert c.get(f"/tx/{h}").get_json()["block_idx"] == blk.index
    assert c.get(f"/search?q={h}").get_json()["data"]["block_idx"] == blk.index
    assert c.get("/tx/" + "0" * 64).status_code == 404


def test_address_nft_limit_keeps_the_count():
    bc, a, b = _chain(20)
    c = create_explorer([bc]).test_client()
    full = c.get(f"/address/{a.address}").get_json()
    lim = c.get(f"/address/{a.address}?nft_limit=2").get_json()
    assert full["nft_count"] == lim["nft_count"] == len(full["nfts"]) > 2 and len(lim["nfts"]) == 2
    s = c.get(f"/search?nft_limit=3&q={a.address}").get_json()["data"]
    assert len(s["nfts"]) == 3 and s["nft_count"] == full["nft_count"]


def test_holders_cached_per_tip():
    bc, a, b = _chain(20)
    c = create_explorer([bc]).test_client()
    first = c.get("/holders").get_json()
    assert c.get("/holders").get_json() == first
    assert bc.submit_block(mine_instant(bc, b.address))[0]
    after = {h["address"]: h for h in c.get("/holders").get_json()["holders"]}
    before = {h["address"]: h for h in first["holders"]}
    assert after[b.address]["nft_count"] == before.get(b.address, {"nft_count": 0})["nft_count"] + 1
