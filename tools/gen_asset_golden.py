"""Writes docs/golden_chain_assets.json: a PoW-mined chain that exercises EVERY native asset action (tokens,
collections, items, listings, auctions, order book, pools) with real signed transactions, plus INVALID blocks
that the Python node rejects. `state_hash` is recorded after every accepted block (it covers the whole asset
ledger). The Rust core must accept every block, reject every invalid one, leave its state untouched by a rejected
block, and reproduce every state hash.

Usage: python3 tools/gen_asset_golden.py
"""
import copy
import hashlib
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from artcoin.core import constants as C
from artcoin.core.assets import check_invariants
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction
from artcoin.core.state_hash import state_hash, state_view
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import mine, params as base_params

ZERO = "0" * 64
ART = 10 ** 8
URI = "ipfs://bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"
FEE = 300_000


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"asset-golden-" + name.encode()).digest()[:16])


def build():
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.LAUNCH_TIMESTAMP = 0
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # golden vectors use fixed old timestamps
    C.ASSETS_ACTIVATION_HEIGHT = 6
    C.ARTNAMES_ACTIVATION_HEIGHT = 5      # rules v10: own activation heights (mainnet 3,282 / 6,562)
    C.ARTNFT_TRANSFER_HEIGHT = 5
    C.MIN_AUCTION_BLOCKS = 6
    bc = Blockchain(testnet=True)
    alice, bob, carol, dave = (wallet(n) for n in ("alice", "bob", "carol", "dave"))
    C.GRANTS_ADDRESS = dave.address        # rules v10: ArtName payments give 12 % to the grants address
    wallets = {w.address: w for w in (alice, bob, carol, dave)}
    nonce = {w.address: 0 for w in wallets.values()}
    out = {"stage": "assets", "params": base_params() | {"ASSETS_ACTIVATION_HEIGHT": C.ASSETS_ACTIVATION_HEIGHT,
                                                          "ARTNAMES_ACTIVATION_HEIGHT": C.ARTNAMES_ACTIVATION_HEIGHT,
                                                          "ARTNFT_TRANSFER_HEIGHT": C.ARTNFT_TRANSFER_HEIGHT},
           "testnet": True, "chain_id": bc.chain_id, "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    clock = {"ts": 1_700_000_000}
    miners = [alice, bob, carol]

    def act(w, ttype, payload, amount=0, fee=FEE, n=None):
        """A signed action with an explicit timestamp (consensus tx time must not be after the block time)."""
        if n is None:
            n = max(nonce[w.address], bc.account_nonces[w.address]) + 1
            nonce[w.address] = n
        tx = Transaction(sender=w.address, recipient=ZERO, amount=amount, fee=fee, nonce=n, timestamp=clock["ts"] + 20,
                         tx_type=ttype, memo=json.dumps(payload, separators=(",", ":"), sort_keys=True),
                         public_key=w.public_key_hex, chain_id=bc.chain_id)
        tx.signature = w.sign(tx.tx_hash())
        return tx

    def candidate(txs, miner):
        clock["ts"] += 30
        bc.pending_tx = list(txs)
        cand = bc.create_candidate(miner.address)
        cand.timestamp = clock["ts"]
        cand.transactions[0].timestamp = cand.timestamp
        cand.difficulty = bc.required_difficulty(cand.timestamp)
        return cand

    def sync_nonces():
        for a in nonce:
            nonce[a] = bc.account_nonces[a]

    def bad_block(name, txs, bad, miner, why=None):
        """A block with the valid `txs` plus the invalid `bad` transaction: the Python node must refuse it, for the
        reason `why` (a substring of the error) so each variant tests the rule it is named after."""
        cand = candidate(txs, miner)
        cand.transactions.append(bad)
        cand = mine(cand)
        before = state_hash(bc)
        ok, msg = bc.submit_block(copy.deepcopy(cand))
        assert not ok, f"python accepted invalid variant {name}"
        assert why is None or why in msg, f"{name}: expected {why!r} in {msg!r}"
        assert state_hash(bc) == before and check_invariants(bc.assets) == []
        out["rejects"].append({"before_block": len(out["blocks"]) + 1, "name": name, "now": cand.timestamp,
                               "block": cand.to_dict(), "py_error": msg})
        clock["ts"] -= 30                          # the rejected attempt did not advance the chain
        sync_nonces()
        return msg

    def good_block(txs, miner=None):
        miner = miner or miners[len(out["blocks"]) % 3]
        cand = candidate(txs, miner)
        got = {t.tx_hash() for t in cand.transactions}
        for t in txs:
            assert t.tx_hash() in got, f"{t.tx_type} was dropped from the candidate"
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, msg
        assert check_invariants(bc.assets) == [], check_invariants(bc.assets)
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
        sync_nonces()

    def tokens():
        return list(bc.assets.t["tokens"])

    # ---- blocks 1-5: coinbase only (assets are not active yet); the rewards fund the wallets
    for _ in range(3):
        good_block([])
    bad_block("assets_before_activation", [], act(alice, "token_create", {
        "name": "Gold", "symbol": "GLD", "decimals": 2, "supply": 1000, "mintable": False}, C.TOKEN_CREATE_FEE), alice)
    bad_block("artname_before_activation", [], act(alice, "name_register", {"name": "early", "years": 1},
                                                   C.ARTNAME_PRICE_5), alice, "not active before")
    first_nft = next(n.nft_id for n in bc.nfts.values() if n.owner == alice.address)
    early = Transaction(sender=alice.address, recipient=bob.address, amount=0, fee=FEE, nonce=1, timestamp=clock["ts"] + 20,
                        tx_type="nft_transfer", memo=first_nft, public_key=alice.public_key_hex, chain_id=bc.chain_id)
    early.signature = alice.sign(early.tx_hash())
    bad_block("artnft_transfer_before_height", [], early, alice, "cannot be transferred")
    bad_block("artnft_listing_before_height", [], act(alice, "listing_create", {"kind": "artnft", "nft": first_nft,
                                                                               "price": ART}), alice, "not active before")
    good_block([])
    good_block([])
    # bob and carol need ART to trade: transfers from the miners
    t1 = Transaction(sender=alice.address, recipient=dave.address, amount=60 * ART, fee=FEE, nonce=1,
                     timestamp=clock["ts"] + 20, tx_type="transfer", memo="", public_key=alice.public_key_hex,
                     chain_id=bc.chain_id)
    t1.signature = alice.sign(t1.tx_hash())
    nonce[alice.address] = 1
    good_block([t1])

    # ---- tokens, collection, items
    good_block([act(alice, "token_create", {"name": "Gold", "symbol": "GLD", "decimals": 2, "supply": 100_000,
                                            "mintable": True, "max_supply": 500_000, "uri": URI}, C.TOKEN_CREATE_FEE),
                act(bob, "collection_create", {"name": "Gallery", "symbol": "GAL", "royalty_bps": 500,
                                               "max_supply": 20}, C.COLLECTION_CREATE_FEE)])
    gld = tokens()[0]
    gal = list(bc.assets.t["collections"])[0]
    good_block([act(alice, "token_transfer", {"asset": gld, "to": bob.address, "amount": 30_000}),
                act(bob, "item_mint", {"collection": gal, "to": bob.address, "uri": URI}, C.ITEM_MINT_FEE)])
    good_block([act(alice, "token_transfer", {"asset": gld, "to": carol.address, "amount": 30_000}),
                act(bob, "item_mint", {"collection": gal, "to": carol.address, "uri": URI + "2",
                                       "sha256": "ab" * 32}, C.ITEM_MINT_FEE)])
    good_block([act(bob, "item_mint", {"collection": gal, "to": dave.address, "uri": "https://example.org/3.png"},
                    C.ITEM_MINT_FEE),
                act(alice, "token_mint", {"asset": gld, "to": alice.address, "amount": 5_000})])
    good_block([act(bob, "item_mint", {"collection": gal, "to": bob.address, "uri": "ar://x4"}, C.ITEM_MINT_FEE),
                act(alice, "token_burn", {"asset": gld, "amount": 1_000})])
    good_block([act(carol, "item_transfer", {"collection": gal, "token": 2, "to": bob.address})])

    # ---- invalid asset blocks (each must be refused by both implementations)
    bad_block("token_create_wrong_fee", [], act(dave, "token_create", {
        "name": "Dust", "symbol": "DST", "decimals": 0, "supply": 5, "mintable": False}, C.TOKEN_CREATE_FEE + 1), alice)
    bad_block("token_create_reserved_symbol", [], act(dave, "token_create", {
        "name": "Dust", "symbol": "ART", "decimals": 0, "supply": 5, "mintable": False}, C.TOKEN_CREATE_FEE), alice)
    bad_block("token_create_cyrillic_lookalike", [], act(dave, "token_create", {
        "name": "\u0410rt", "symbol": "DST", "decimals": 0, "supply": 5, "mintable": False}, C.TOKEN_CREATE_FEE), alice)
    bad_block("token_create_extra_field", [], act(dave, "token_create", {
        "name": "Dust", "symbol": "DST", "decimals": 0, "supply": 5, "mintable": False, "x": 1}, C.TOKEN_CREATE_FEE), alice)
    bad_block("token_create_decimals_19", [], act(dave, "token_create", {
        "name": "Dust", "symbol": "DST", "decimals": 19, "supply": 5, "mintable": False}, C.TOKEN_CREATE_FEE), alice)
    bad_block("token_transfer_insufficient", [], act(dave, "token_transfer", {"asset": gld, "to": bob.address, "amount": 1}), alice)
    bad_block("token_transfer_to_self", [], act(bob, "token_transfer", {"asset": gld, "to": bob.address, "amount": 1}), alice)
    bad_block("token_mint_not_creator", [], act(bob, "token_mint", {"asset": gld, "to": bob.address, "amount": 1}), alice)
    bad_block("token_mint_above_max", [], act(alice, "token_mint", {"asset": gld, "to": alice.address, "amount": 10 ** 9}), bob)
    bad_block("token_mint_overflow", [], act(alice, "token_mint", {"asset": gld, "to": alice.address, "amount": (1 << 127) - 1}), bob)
    bad_block("item_mint_not_creator", [], act(alice, "item_mint", {"collection": gal, "to": alice.address, "uri": URI}, C.ITEM_MINT_FEE), bob)
    bad_block("item_mint_bad_uri", [], act(bob, "item_mint", {"collection": gal, "to": bob.address, "uri": "http://x.y"}, C.ITEM_MINT_FEE), alice)
    bad_block("item_transfer_not_owner", [], act(alice, "item_transfer", {"collection": gal, "token": 1, "to": alice.address}), carol)
    raw = Transaction(sender=dave.address, recipient=ZERO, amount=0, fee=FEE, nonce=bc.account_nonces[dave.address] + 1,
                      timestamp=clock["ts"] + 20, tx_type="token_transfer", memo="{not json",
                      public_key=dave.public_key_hex, chain_id=bc.chain_id)
    raw.signature = dave.sign(raw.tx_hash())
    bad_block("memo_not_json", [], raw, alice)

    # ---- marketplace: bob lists item 1 (royalty 5% to bob himself = creator), dave lists item 3 as a token lot sale too
    good_block([act(bob, "listing_create", {"kind": "item", "collection": gal, "token": 1, "price": 8 * ART}),
                act(alice, "listing_create", {"kind": "token", "asset": gld, "qty": 2_000, "price": 3 * ART,
                                              "expires": len(out["blocks"]) + 60}),
                act(dave, "auction_create", {"collection": gal, "token": 3, "reserve": 2 * ART, "duration": 8,
                                             "min_increment_bps": 500})])
    lst_item, lst_lot = list(bc.assets.t["listings"])[:2]
    auc = list(bc.assets.t["auctions"])[0]
    bad_block("listing_buy_wrong_amount", [], act(carol, "listing_buy", {"listing": lst_item}, 8 * ART - 1), alice)
    bad_block("listing_create_item_not_owned", [], act(alice, "listing_create", {
        "kind": "item", "collection": gal, "token": 4, "price": 5 * ART}), bob)
    bad_block("auction_bid_below_reserve", [], act(carol, "auction_bid", {"auction": auc, "amount": ART}, ART), alice)
    bad_block("auction_seller_bids", [], act(dave, "auction_bid", {"auction": auc, "amount": 3 * ART}, 3 * ART), alice)
    bad_block("auction_settle_too_early", [], act(carol, "auction_settle", {"auction": auc}), alice)
    good_block([act(carol, "listing_buy", {"listing": lst_item}, 8 * ART),
                act(bob, "auction_bid", {"auction": auc, "amount": 2 * ART}, 2 * ART)])
    good_block([act(carol, "auction_bid", {"auction": auc, "amount": 3 * ART}, 3 * ART),
                act(bob, "listing_buy", {"listing": lst_lot}, 3 * ART)])
    bad_block("auction_bid_below_increment", [], act(bob, "auction_bid", {"auction": auc, "amount": 3 * ART + 10}, 3 * ART + 10), alice)
    bad_block("auction_cancel_with_bids", [], act(dave, "auction_cancel", {"auction": auc}), alice)

    # ---- order book (GLD / ART, 2 decimals): rest, partial fill, priority, ioc, cancel
    p2 = 2 * ART
    good_block([act(alice, "order_place", {"asset": gld, "side": "sell", "price": p2, "qty": 1_000}),
                act(bob, "order_place", {"asset": gld, "side": "sell", "price": p2 - 5, "qty": 700})])
    # alice would first take bob's cheaper sell order and then run into her own resting order
    bad_block("order_self_trade", [], act(alice, "order_place", {
        "asset": gld, "side": "buy", "price": 3 * ART, "qty": 1_200}, -(-1_200 * 3 * ART // 100) + C.MAX_FILLS_PER_ORDER),
        carol, "own order")
    good_block([act(carol, "order_place", {"asset": gld, "side": "buy", "price": 3 * ART, "qty": 1_200},
                    -(-1_200 * 3 * ART // 100) + C.MAX_FILLS_PER_ORDER)])
    good_block([act(dave, "order_place", {"asset": gld, "side": "buy", "price": p2 - 10, "qty": 500},
                    -(-500 * (p2 - 10) // 100) + C.MAX_FILLS_PER_ORDER),
                act(alice, "order_place", {"asset": gld, "side": "sell", "price": 4 * ART, "qty": 300})])
    book = sorted(bc.assets.t["orders"].items(), key=lambda kv: kv[1]["seq"])
    bad_block("order_place_wrong_lock", [], act(bob, "order_place", {
        "asset": gld, "side": "buy", "price": p2, "qty": 100}, 1), carol)
    bad_block("order_place_below_min_value", [], act(bob, "order_place", {
        "asset": gld, "side": "sell", "price": 1, "qty": 1}), carol)
    bad_block("order_cancel_not_owner", [], act(bob, "order_cancel", {"order": book[-1][0]}), carol)
    good_block([act(bob, "order_place", {"asset": gld, "side": "sell", "price": p2 - 10, "qty": 900, "tif": "ioc"}),
                act(alice, "order_cancel", {"order": [k for k, o in book if o["owner"] == alice.address][-1]})])

    # ---- AMM pool
    good_block([act(alice, "pool_create", {"asset": gld, "token_amount": 10_000, "art": 20 * ART}, 20 * ART)])
    good_block([act(bob, "pool_swap", {"asset": gld, "dir": "buy", "amount_in": 2 * ART, "min_out": 1}, 2 * ART),
                act(carol, "pool_swap", {"asset": gld, "dir": "sell", "amount_in": 300, "min_out": 1})])
    bad_block("pool_swap_slippage", [], act(dave, "pool_swap", {"asset": gld, "dir": "buy", "amount_in": ART,
                                                                "min_out": 10 ** 9}, ART), alice)
    bad_block("pool_create_duplicate", [], act(dave, "pool_create", {"asset": gld, "token_amount": 10, "art": ART}, ART), alice)
    good_block([act(alice, "pool_add", {"asset": gld, "token_amount": 1_000, "art": 5 * ART, "min_lp": 0}, 5 * ART),
                act(carol, "pool_swap", {"asset": gld, "dir": "buy", "amount_in": ART, "min_out": 1}, ART)])
    lp_alice = bc.assets.lp(gld, alice.address)
    good_block([act(alice, "pool_remove", {"asset": gld, "lp": lp_alice // 2, "min_token": 0, "min_art": 0})])
    bad_block("pool_remove_more_than_owned", [], act(dave, "pool_remove", {"asset": gld, "lp": 1, "min_token": 0,
                                                                          "min_art": 0}), alice)

    # ---- settle the auction (it may have been extended by the last bid), cancel, burn
    while bc.height + 1 < bc.assets.t["auctions"][auc]["end"]:
        good_block([])
    good_block([act(dave, "auction_settle", {"auction": auc})])
    good_block([act(carol, "item_burn", {"collection": gal, "token": 1}),
                act(bob, "item_transfer", {"collection": gal, "token": 4, "to": alice.address})])

    # ---- rules v6: public mint, batch mint, batch item transfer, token multisend, several actions of one sender per block
    PROV = "cd" * 32
    good_block([act(bob, "collection_create", {"name": "Drops", "symbol": "DRP", "max_supply": 12,
                                               "base_uri": "ipfs://bafydrops/", "provenance": PROV}, C.COLLECTION_CREATE_FEE),
                act(alice, "collection_create", {"name": "Big", "symbol": "BIG", "max_supply": 200}, C.COLLECTION_CREATE_FEE)])
    drp = [k for k, c in bc.assets.t["collections"].items() if c["symbol"] == "DRP"][0]
    big = [k for k, c in bc.assets.t["collections"].items() if c["symbol"] == "BIG"][0]
    sale = {"collection": drp, "open": True, "price": ART, "start": 0, "end": 0, "per_address": 3, "per_tx": 2}
    bad_block("sale_not_creator", [], act(alice, "collection_sale", sale), carol, "Only the creator")
    bad_block("sale_without_base_uri", [], act(bob, "collection_sale", dict(sale, collection=gal)), carol, "base_uri")
    bad_block("sale_per_tx_too_big", [], act(bob, "collection_sale", dict(sale, per_tx=C.MAX_MINT_PER_TX + 1)), carol, "per_tx")
    bad_block("public_mint_without_sale", [], act(carol, "public_mint", {"collection": drp, "qty": 1}, ART), alice)
    h = bc.height
    good_block([act(bob, "collection_sale", dict(sale, start=h + 10))])
    bad_block("public_mint_not_started", [], act(carol, "public_mint", {"collection": drp, "qty": 1}, ART), alice, "not started")
    h = bc.height
    good_block([act(bob, "collection_sale", dict(sale, end=h + 4))])
    good_block([act(carol, "public_mint", {"collection": drp, "qty": 2}, 2 * ART),
                act(dave, "public_mint", {"collection": drp, "qty": 1}, ART)])
    bad_block("public_mint_over_address_limit", [], act(carol, "public_mint", {"collection": drp, "qty": 2}, 2 * ART), alice, "limit")
    bad_block("public_mint_wrong_amount", [], act(dave, "public_mint", {"collection": drp, "qty": 1}, ART - 1), alice)
    bad_block("public_mint_qty_above_per_tx", [], act(dave, "public_mint", {"collection": drp, "qty": 3}, 3 * ART), alice, "qty")
    while bc.height + 1 < bc.assets.t["collections"][drp]["sale"]["end"]:
        good_block([])
    bad_block("public_mint_ended", [], act(dave, "public_mint", {"collection": drp, "qty": 1}, ART), alice, "ended")
    good_block([act(bob, "collection_sale", {"collection": drp, "open": False})])
    bad_block("sale_close_twice", [], act(bob, "collection_sale", {"collection": drp, "open": False}), alice, "no public mint")
    # batch mint (one action, a memo longer than the 4,096 characters of other actions) and its limits
    many = [{"to": w.address, "uri": URI + "/" + str(i) + "/" + "m" * 40} for i, w in
            enumerate([alice, bob, carol, dave] * 10)]
    assert len(json.dumps(many)) > 4096
    good_block([act(alice, "item_mint_batch", {"collection": big, "items": many}, C.ITEM_MINT_FEE),
                act(bob, "item_mint_batch", {"collection": drp, "items": [
                    {"to": alice.address, "uri": URI + "/a"}, {"to": dave.address, "uri": URI + "/d", "sha256": "ef" * 32}]},
                    C.ITEM_MINT_FEE)])
    bad_block("item_mint_batch_not_creator", [], act(carol, "item_mint_batch", {"collection": big, "items": many[:2]}), alice)
    bad_block("item_mint_batch_over_supply", [], act(bob, "item_mint_batch", {"collection": drp, "items": [
        {"to": bob.address, "uri": URI}] * 8}), alice, "left")
    bad_block("item_mint_batch_empty", [], act(alice, "item_mint_batch", {"collection": big, "items": []}), bob)
    bad_block("item_mint_batch_bad_entry", [], act(alice, "item_mint_batch", {"collection": big, "items": [
        {"to": bob.address, "uri": URI}, {"to": bob.address, "uri": "http://x"}]}), bob)
    # mass transfer: carol owns DRP items 1 and 2 (public mint) and some BIG items
    mine_big = sorted(int(k.split(":")[1]) for k, it in bc.assets.t["items"].items()
                      if k.startswith(big + ":") and it["owner"] == carol.address)[:3]
    mine_drp = sorted(int(k.split(":")[1]) for k, it in bc.assets.t["items"].items()
                      if k.startswith(drp + ":") and it["owner"] == carol.address)[:2]
    assert len(mine_drp) == 2, mine_drp
    good_block([act(carol, "item_transfer_batch", {"items": [
        {"collection": drp, "token": mine_drp[0], "to": dave.address},
        {"collection": drp, "token": mine_drp[1], "to": alice.address}] + [
        {"collection": big, "token": n, "to": bob.address} for n in mine_big]})])
    bad_block("item_transfer_batch_twice", [], act(dave, "item_transfer_batch", {"items": [
        {"collection": drp, "token": mine_drp[0], "to": bob.address},
        {"collection": drp, "token": mine_drp[0], "to": carol.address}]}), alice, "twice")
    bad_block("item_transfer_batch_not_owner", [], act(dave, "item_transfer_batch", {"items": [
        {"collection": drp, "token": mine_drp[0], "to": bob.address},
        {"collection": drp, "token": mine_drp[1], "to": bob.address}]}), alice, "Not your")
    # token multisend, and two actions of one sender in one block
    good_block([act(alice, "token_multisend", {"asset": gld, "outputs": [
        {"to": bob.address, "amount": 10}, {"to": carol.address, "amount": 20}, {"to": dave.address, "amount": 30},
        {"to": dave.address, "amount": 5}]}),
                act(alice, "token_transfer", {"asset": gld, "to": bob.address, "amount": 7})])
    bad_block("token_multisend_insufficient", [], act(dave, "token_multisend", {"asset": gld, "outputs": [
        {"to": bob.address, "amount": 10 ** 9}, {"to": carol.address, "amount": 30}]}), alice, "Insufficient")
    bad_block("token_multisend_to_self", [], act(dave, "token_multisend", {"asset": gld, "outputs": [
        {"to": dave.address, "amount": 1}]}), alice)

    # ---- rules v7: ArtNFTs (from mining) in fixed-price listings and auctions
    def nfts_of(w):
        return sorted(n.nft_id for n in bc.nfts.values() if n.owner == w.address and not n.staked_to)
    seller = max(miners, key=lambda w: len(nfts_of(w)))
    buyer = next(w for w in (alice, bob, carol, dave) if w.address != seller.address)
    n1, n2, n3 = nfts_of(seller)[:3]
    l1 = act(seller, "listing_create", {"kind": "artnft", "nft": n1, "price": 3 * ART})
    good_block([l1])
    lid1 = l1.tx_hash()[:16]
    assert bc.nfts.get(n1).owner == "custody:" + lid1
    bad_block("artnft_relist_in_custody", [], act(seller, "listing_create", {"kind": "artnft", "nft": n1, "price": ART}),
              alice, "Not your NFT")
    tr = act(seller, "nft_transfer", {})
    tr.recipient, tr.memo = bob.address if seller is not bob else carol.address, n1
    tr.signature = seller.sign(tr.tx_hash())
    bad_block("artnft_transfer_in_custody", [], tr, alice, "Not your NFT")
    bad_block("artnft_list_not_owner", [], act(buyer, "listing_create", {"kind": "artnft", "nft": n2, "price": ART}),
              alice, "Not your NFT")
    bad_block("artnft_list_unknown", [], act(seller, "listing_create", {"kind": "artnft", "nft": "00" * 32, "price": ART}),
              alice, "NFT not found")
    bad_block("artnft_list_extra_key", [], act(seller, "listing_create", {"kind": "artnft", "nft": n2, "price": ART,
                                                                          "collection": gal}), alice)
    good_block([act(buyer, "listing_buy", {"listing": lid1}, 3 * ART)])
    assert bc.nfts.get(n1).owner == buyer.address
    l2 = act(seller, "listing_create", {"kind": "artnft", "nft": n2, "price": ART, "expires": bc.height + 50})
    a3 = act(seller, "auction_create", {"nft": n3, "reserve": ART, "duration": C.MIN_AUCTION_BLOCKS, "min_increment_bps": 500})
    good_block([l2, a3])
    good_block([act(seller, "listing_cancel", {"listing": l2.tx_hash()[:16]}),
                act(buyer, "auction_bid", {"auction": a3.tx_hash()[:16], "amount": 2 * ART}, 2 * ART)])
    assert bc.nfts.get(n2).owner == seller.address
    bad_block("artnft_auction_cancel_with_bid", [], act(seller, "auction_cancel", {"auction": a3.tx_hash()[:16]}), alice,
              "bids")
    while bc.height + 1 < bc.assets.t["auctions"][a3.tx_hash()[:16]]["end"]:
        good_block([])
    good_block([act(alice, "auction_settle", {"auction": a3.tx_hash()[:16]})])
    assert bc.nfts.get(n3).owner == buyer.address
    # an unsold ArtNFT auction returns the NFT to the seller
    a4 = act(seller, "auction_create", {"nft": n2, "reserve": ART, "duration": C.MIN_AUCTION_BLOCKS, "min_increment_bps": 0})
    good_block([a4])
    good_block([act(seller, "auction_cancel", {"auction": a4.tx_hash()[:16]})])
    assert bc.nfts.get(n2).owner == seller.address

    # ---- rules v8: ArtNames
    Y = C.ARTNAME_YEAR_BLOCKS
    good_block([act(alice, "name_register", {"name": "alice", "years": 2}, 2 * C.ARTNAME_PRICE_5),
                act(bob, "name_register", {"name": "bobs", "years": 1}, C.ARTNAME_PRICE_4),
                act(carol, "name_register", {"name": "art-gallery-01", "years": 1}, C.ARTNAME_PRICE_6)])
    assert bc.assets.t["names"]["alice"]["owner"] == alice.address
    bad_block("name_register_taken", [], act(bob, "name_register", {"name": "alice", "years": 1}, C.ARTNAME_PRICE_5), alice,
              "taken")
    bad_block("name_register_too_short", [], act(bob, "name_register", {"name": "ab", "years": 1}, C.ARTNAME_PRICE_5), alice)
    bad_block("name_register_uppercase", [], act(bob, "name_register", {"name": "Alice2", "years": 1}, C.ARTNAME_PRICE_5),
              alice)
    bad_block("name_register_hyphen_end", [], act(bob, "name_register", {"name": "alice-", "years": 1}, C.ARTNAME_PRICE_5),
              alice)
    bad_block("name_register_wrong_price", [], act(bob, "name_register", {"name": "bob", "years": 1}, C.ARTNAME_PRICE_5),
              alice)
    bad_block("name_register_too_many_years", [], act(bob, "name_register", {"name": "bobby", "years": 11},
                                                      11 * C.ARTNAME_PRICE_5), alice)
    bad_block("name_renew_too_far", [], act(carol, "name_renew", {"name": "alice", "years": 9}, 9 * C.ARTNAME_PRICE_5),
              alice, "years ahead")
    good_block([act(carol, "name_renew", {"name": "alice", "years": 1}, C.ARTNAME_PRICE_5),
                act(alice, "name_set_primary", {"name": "alice"})])
    assert bc.assets.t["names"]["alice"]["expires"] - bc.assets.t["names"]["alice"]["created"] == 3 * Y
    bad_block("name_set_primary_not_owner", [], act(bob, "name_set_primary", {"name": "alice"}), alice, "Not your name")
    bad_block("name_transfer_not_owner", [], act(bob, "name_transfer", {"name": "alice", "to": bob.address}), alice,
              "Not your name")
    bad_block("name_transfer_to_self", [], act(alice, "name_transfer", {"name": "alice", "to": alice.address}), alice,
              "recipient")
    good_block([act(bob, "name_transfer", {"name": "bobs", "to": dave.address})])
    # sale: a listing must end before the name expires, the name is held by the listing
    bad_block("name_list_no_expiry", [], act(alice, "listing_create", {"kind": "name", "name": "alice", "price": ART}),
              alice)
    bad_block("name_list_after_expiry", [], act(carol, "listing_create", {"kind": "name", "name": "art-gallery-01",
                                                                          "price": ART, "expires": bc.height + 60_000}),
              alice)
    ln = act(alice, "listing_create", {"kind": "name", "name": "alice", "price": 4 * ART, "expires": bc.height + 100})
    good_block([ln])
    lidn = ln.tx_hash()[:16]
    bad_block("name_transfer_in_custody", [], act(alice, "name_transfer", {"name": "alice", "to": bob.address}), alice,
              "Not your name")
    bad_block("name_register_in_custody", [], act(bob, "name_register", {"name": "alice", "years": 1}, C.ARTNAME_PRICE_5),
              alice, "taken")
    good_block([act(bob, "listing_buy", {"listing": lidn}, 4 * ART)])
    assert bc.assets.t["names"]["alice"]["owner"] == bob.address
    an = act(dave, "auction_create", {"name": "bobs", "reserve": ART, "duration": C.MIN_AUCTION_BLOCKS, "min_increment_bps": 0})
    good_block([an])
    good_block([act(carol, "auction_bid", {"auction": an.tx_hash()[:16], "amount": ART}, ART)])
    while bc.height + 1 < bc.assets.t["auctions"][an.tx_hash()[:16]]["end"]:
        good_block([])
    good_block([act(alice, "auction_settle", {"auction": an.tx_hash()[:16]}),
                act(alice, "name_set_primary", {"name": ""})])
    assert bc.assets.t["names"]["bobs"]["owner"] == carol.address and alice.address not in bc.assets.t["primary"]
    bad_block("name_clear_primary_unset", [], act(alice, "name_set_primary", {"name": ""}), alice, "No primary")

    # ---- rules v9: vaults (multisig, locks / vesting, HTLC) and ART multisend
    import hashlib as _hl
    ms = act(alice, "msig_create", {"owners": [alice.address, bob.address, carol.address], "threshold": 2})
    good_block([ms])
    mid = ms.tx_hash()[:16]
    bad_block("msig_create_dup_owner", [], act(bob, "msig_create", {"owners": [bob.address, bob.address], "threshold": 1}),
              alice, "owners")
    bad_block("msig_create_threshold", [], act(bob, "msig_create", {"owners": [bob.address, carol.address], "threshold": 3}),
              alice, "threshold")
    good_block([act(dave, "msig_deposit", {"msig": mid, "amount": 3 * ART}, 3 * ART),
                act(alice, "msig_deposit", {"msig": mid, "asset": gld, "amount": 50}),
                act(dave, "art_multisend", {"outputs": [{"to": alice.address, "amount": ART},
                                                        {"to": bob.address, "amount": 2 * ART}]}, 3 * ART)])
    bad_block("art_multisend_to_self", [], act(dave, "art_multisend", {"outputs": [{"to": dave.address, "amount": ART}]}, ART),
              alice)
    bad_block("art_multisend_wrong_amount", [], act(dave, "art_multisend", {"outputs": [{"to": bob.address, "amount": ART}]},
                                                    2 * ART), alice)
    p1 = act(bob, "msig_propose", {"msig": mid, "to": dave.address, "amount": 2 * ART})
    p2 = act(carol, "msig_propose", {"msig": mid, "to": dave.address, "asset": gld, "amount": 20})
    good_block([p1, p2])
    bad_block("msig_propose_not_owner", [], act(dave, "msig_propose", {"msig": mid, "to": dave.address, "amount": ART}),
              alice, "owner")
    bad_block("msig_approve_twice", [], act(bob, "msig_approve", {"proposal": p1.tx_hash()[:16]}), alice, "Already")
    good_block([act(alice, "msig_approve", {"proposal": p1.tx_hash()[:16]}),
                act(carol, "msig_cancel", {"proposal": p2.tx_hash()[:16]})])
    p3 = act(alice, "msig_propose", {"msig": mid, "to": dave.address, "amount": 2 * ART})
    bad_block("msig_overdraw", [p3], act(bob, "msig_approve", {"proposal": p3.tx_hash()[:16]}), alice, "too low")
    h0 = bc.height
    lk = act(alice, "lock_create", {"to": bob.address, "amount": 10 * ART, "start": h0 + 1, "end": h0 + 11,
                                    "cliff": h0 + 3}, 10 * ART)
    lt = act(carol, "lock_create", {"to": dave.address, "asset": gld, "amount": 30, "start": h0 + 4, "end": h0 + 4})
    secret = b"artcoin swap secret"
    ht = act(bob, "htlc_create", {"to": carol.address, "amount": 2 * ART, "hash": _hl.sha256(secret).hexdigest(),
                                  "timeout": h0 + 30}, 2 * ART)
    ht2 = act(dave, "htlc_create", {"to": alice.address, "amount": ART, "hash": "ab" * 32, "timeout": h0 + 6}, ART)
    good_block([lk, lt, ht, ht2])
    bad_block("lock_bad_schedule", [], act(alice, "lock_create", {"to": bob.address, "amount": ART, "start": h0 + 9,
                                                                  "end": h0 + 5}, ART), alice, "schedule")
    bad_block("lock_claim_too_early", [], act(bob, "lock_claim", {"lock": lk.tx_hash()[:16]}), alice, "Nothing")
    bad_block("htlc_wrong_preimage", [], act(alice, "htlc_claim", {"htlc": ht.tx_hash()[:16], "preimage": "00"}), alice,
              "preimage")
    bad_block("htlc_refund_early", [], act(bob, "htlc_refund", {"htlc": ht.tx_hash()[:16]}), alice, "not timed out")
    bad_block("htlc_bad_hash", [], act(bob, "htlc_create", {"to": carol.address, "amount": ART, "hash": "AB" * 32,
                                                           "timeout": h0 + 30}, ART), alice, "hash")
    while bc.height + 1 < h0 + 6:
        good_block([])
    good_block([act(bob, "lock_claim", {"lock": lk.tx_hash()[:16]}), act(dave, "lock_claim", {"lock": lt.tx_hash()[:16]}),
                act(alice, "htlc_claim", {"htlc": ht.tx_hash()[:16], "preimage": secret.hex()}),
                act(carol, "htlc_refund", {"htlc": ht2.tx_hash()[:16]})])
    assert bc.assets.t["locks"][lk.tx_hash()[:16]]["claimed"] == 5 * ART

    # ---- rules v10: allowlist mint; ArtName payments split over recent miners / grants / validators
    from artcoin.assets_cli import allowlist_tree
    wl = act(carol, "collection_create", {"name": "Allow", "symbol": "ALW", "max_supply": 10, "base_uri": "ipfs://alw/"},
             C.COLLECTION_CREATE_FEE)
    good_block([wl])
    wid = wl.tx_hash()[:16]
    root, proofs = allowlist_tree([alice.address, bob.address, dave.address])
    sale = {"collection": wid, "open": True, "price": ART, "start": 0, "end": 0, "per_address": 0, "per_tx": 2}
    bad_block("sale_bad_allowlist", [], act(carol, "collection_sale", dict(sale, allowlist="AB" * 32)), alice, "allowlist")
    good_block([act(carol, "collection_sale", dict(sale, allowlist=root))])
    bad_block("allowlist_mint_no_proof", [], act(carol, "public_mint", {"collection": wid, "qty": 1}, ART), alice,
              "allowlist")
    bad_block("allowlist_mint_other_proof", [], act(carol, "public_mint", {"collection": wid, "qty": 1,
                                                                           "proof": proofs[bob.address]}, ART), alice,
              "allowlist")
    g0 = bc.get_balance(dave.address)
    good_block([act(bob, "public_mint", {"collection": wid, "qty": 2, "proof": proofs[bob.address]}, 2 * ART),
                act(alice, "name_register", {"name": "abc", "years": 2}, 2 * C.ARTNAME_PRICE_3)], miner=carol)
    assert bc.assets.t["items"][f"{wid}:2"]["owner"] == bob.address
    assert bc.get_balance(dave.address) - g0 == 2 * C.ARTNAME_PRICE_3 * C.NAME_FEE_GRANTS_BPS // 10_000
    out["final_state_hash"] = state_hash(bc)
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    return out, bc


def main():
    out, bc = build()
    path = os.path.join(ROOT, "docs", "golden_chain_assets.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    dst = os.path.join(ROOT, "artcoin-rs", "vectors")
    os.makedirs(dst, exist_ok=True)
    shutil.copy(path, dst)
    counts = bc.assets.counts()
    print("wrote", path, os.path.getsize(path), "bytes;", len(out["blocks"]), "blocks,", len(out["rejects"]),
          "invalid variants; assets:", counts, "custody_art:", bc.assets.custody_art())


if __name__ == "__main__":
    main()
