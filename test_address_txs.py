"""/address/<addr>/txs: an address' history a page at a time, by kind, with counts (the explorer's address page)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain, _payload_receivers
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.explorer.server import create_explorer, tx_kind
from artcoin.wallet.wallet import Wallet


def _chain():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    a, b = Wallet("hist-a"), Wallet("hist-b")
    for _ in range(12):
        assert bc.submit_block(mine_instant(bc, a.address))[0]
    for i in range(7):
        assert bc.add_transaction(a.create_tx(bc, b.address, 1.0 + i))[0]
        assert bc.submit_block(mine_instant(bc, a.address))[0]
    assert bc.add_transaction(a.create_tx(bc, a.address, 2.0))[0]          # to itself
    assert bc.submit_block(mine_instant(bc, a.address))[0]
    nid = bc.get_nfts(a.address)[0].nft_id
    assert bc.add_transaction(a.nft_transfer_tx(bc, b.address, nid))[0]
    assert bc.submit_block(mine_instant(bc, a.address))[0]
    return bc, a, b, nid


def test_kinds_counts_and_paging():
    bc, a, b, nid = _chain()
    c = create_explorer([bc]).test_client()
    r = c.get(f"/address/{a.address}/txs?limit=5").get_json()
    n = r["counts"]
    assert n["mining"] == bc.height and n["art"] == 8 and n["nft"] == 1
    assert n["all"] == n["mining"] + n["art"] + n["nft"] == r["total"]
    assert len(r["txs"]) == 5 and r["txs"][0]["block_idx"] == bc.height          # newest first
    second = c.get(f"/address/{a.address}/txs?limit=5&offset=5").get_json()["txs"]
    assert second[0]["block_idx"] <= r["txs"][-1]["block_idx"]
    art = c.get(f"/address/{a.address}/txs?type=art&limit=100").get_json()
    assert art["total"] == 8 and all(t["kind"] == "art" for t in art["txs"])
    assert sum(t["direction"] == "self" for t in art["txs"]) == 1                 # listed once, not twice
    assert sum(t["direction"] == "out" for t in art["txs"]) == 7
    got = c.get(f"/address/{b.address}/txs?type=nft").get_json()["txs"]
    assert got[0]["direction"] == "in" and got[0]["nft_id"] == nid
    assert c.get(f"/address/{b.address}/txs?type=art").get_json()["total"] == 7
    assert c.get(f"/address/{a.address}/txs?type=bogus").status_code == 400
    assert c.get(f"/address/{a.address}/txs?limit=500").get_json()["limit"] == 100


def test_payload_receivers_are_indexed():
    to1, to2 = "ART1" + "a" * 70, "ART1" + "b" * 70
    assert _payload_receivers('{"asset":"x","to":"%s","amount":5}' % to1) == [to1]
    assert sorted(_payload_receivers('{"outputs":[{"to":"%s","amount":1},{"to":"%s","amount":2}]}' % (to1, to2))) == [to1, to2]
    assert _payload_receivers("not json") == [] and _payload_receivers('{"to":"0000"}') == []


def test_kind_of_every_type():
    assert [tx_kind(t) for t in ("transfer", "coinbase", "token_transfer", "token_fair_mint", "pool_swap",
                                 "item_transfer", "listing_buy", "nft_merge", "name_register", "stake",
                                 "validator_register", "attestation", "msig_create", "shield_deposit")] == \
        ["art", "mining", "token", "token", "token", "nft", "nft", "nft", "names", "validator", "validator",
         "validator", "other", "other"]


def test_payment_reference_visible_before_and_after_the_block():
    bc, a, b, nid = _chain()
    c = create_explorer([bc]).test_client()
    assert bc.add_transaction(a.create_tx(bc, b.address, 2.5, memo="INV-7K2Q"))[0]
    p = c.get(f"/address/{b.address}/txs?type=art").get_json()["pending"]
    assert [(t["memo"], t["amount"], t["instant_locked"]) for t in p] == [("INV-7K2Q", 250000000, False)]
    assert bc.submit_block(mine_instant(bc, a.address))[0]
    t = c.get(f"/address/{b.address}/txs?type=art&limit=1").get_json()["txs"][0]
    assert t["memo"] == "INV-7K2Q" and t["direction"] == "in" and t["confirmations"] == 1
