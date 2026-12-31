"""Native assets: tokens, NFT collections, marketplace, auctions, order book and AMM pools (docs/21-assets.md).

Every scenario runs on a regtest chain with real signed transactions. After EVERY block the harness checks
  * the ledger invariants (core/assets.check_invariants: token supply == holders + pools, custody records are
    consistent, custody_art == auction bids + buy-order locks + pool reserves, ...), and
  * the ART supply invariant: the change of (UTXO supply + custody ART) over a block is exactly
    block reward - burned amounts (none for creation) - protocol fees (no validator is active in these tests, so fees are burned).
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.assets import check_invariants, custody_holder, fold, valid_name, valid_symbol, valid_uri
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.state_hash import state_hash
from artcoin.core.units import ARTOSHI
from artcoin.wallet.wallet import Wallet

CREATION = ("token_create", "collection_create", "item_mint")
URI = "ipfs://bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"


def _app_fee(tx) -> int:
    import json
    try:
        return int(json.loads(tx.memo).get("app_fee", {}).get("amount", 0))
    except (ValueError, AttributeError):
        return 0


class Env:
    def __init__(self):
        RegtestConfig.apply()
        self.bc = Blockchain(testnet=True)
        bc = self.bc
        orig = bc._new_tx_ctx

        bc._ctxs = []

        def spy(*a, **k):                   # the FIRST context made inside submit_block is the block's own (the node
            ctx = orig(*a, **k)             # makes more afterwards, e.g. to clean up its mempool)
            bc._ctxs.append(ctx)
            return ctx
        bc._new_tx_ctx = spy
        self.miner = Wallet("miner")
        self.alice, self.bob, self.carol = Wallet("alice"), Wallet("bob"), Wallet("carol")
        self.wallets = {w.address: w for w in (self.miner, self.alice, self.bob, self.carol)}
        for _ in range(60):
            assert bc.submit_block(mine_instant(bc, self.miner.address))[0]
        for w in (self.alice, self.bob, self.carol):
            assert bc.add_transaction(self.miner.create_tx(bc, w.address, 800.0, fee=0.001))[0]
        self.step([])

    # supply = UTXO + ART held by the asset modules
    def supply(self) -> int:
        return self.bc.utxo.total_supply() + self.bc.assets.custody_art()

    def add(self, tx):
        ok, msg = self.bc.add_transaction(tx)
        assert ok, msg
        return tx

    def step(self, txs, added=False):
        """Add `txs` (unless `added`), mine one block, check every invariant. Returns the block."""
        bc = self.bc
        for tx in ([] if added else txs):
            self.add(tx)
        before = self.supply()
        blk = mine_instant(bc, self.miner.address)
        mark = len(bc._ctxs)
        ok, msg = bc.submit_block(blk)
        assert ok, msg
        bc._last_ctx = bc._ctxs[mark]
        del bc._ctxs[:]
        included = {t.tx_hash() for t in blk.transactions}
        if not added:                      # (a randomly generated batch may lose a tx that an earlier one invalidated)
            for tx in txs:
                assert tx.tx_hash() in included, f"{tx.tx_type} was not mined"
        burned = sum(t.amount - _app_fee(t) for t in blk.transactions if t.tx_type in CREATION)   # an app fee is paid out
        burned += bc._last_ctx["undo"]["pool_fees"]               # no active validator: protocol fees are burned
        reward = blk.transactions[0].amount - sum(t.fee for t in blk.transactions[1:])   # coinbase = reward + fees
        assert self.supply() - before == reward - burned, "ART supply invariant violated"
        assert check_invariants(bc.assets) == []
        return blk

    def reject(self, tx) -> str:
        """The transaction must be refused by the mempool; returns the message."""
        ok, msg = self.bc.add_transaction(tx)
        assert not ok, "transaction was accepted but must be rejected"
        return msg

    def art(self, w) -> int:
        return self.bc.get_balance(w.address)

    def tok(self, asset, w) -> int:
        return self.bc.assets.bal(asset, w.address)

    def last_id(self, table) -> str:
        return list(self.bc.assets.t[table])[-1]

    def new_token(self, w, name="Gold", symbol="GLD", decimals=2, supply=1_000_000, **kw):
        tx = w.token_create_tx(self.bc, name, symbol, decimals, supply, **kw)
        self.step([tx])
        return tx.tx_hash()[:16]

    def new_collection(self, w, name="Gallery", symbol="GAL", **kw):
        tx = w.collection_create_tx(self.bc, name, symbol, **kw)
        self.step([tx])
        return tx.tx_hash()[:16]

    def mint_item(self, w, col, to=None, uri=URI):
        self.step([w.item_mint_tx(self.bc, col, (to or w).address, uri)])
        return self.bc.assets.t["collections"][col]["minted"]


@pytest.fixture
def env():
    e = Env()
    yield e
    RegtestConfig.apply()


# -- activation, names, validation helpers ---------------------------------------------------------------------

def test_actions_are_rejected_before_the_activation_height(env, monkeypatch):
    monkeypatch.setattr(C, "ASSETS_ACTIVATION_HEIGHT", env.bc.height + 50)
    msg = env.reject(env.alice.token_create_tx(env.bc, "Gold", "GLD", 2, 1000))
    assert "not active" in msg


def test_name_and_symbol_rules():
    assert valid_symbol("GLD") and valid_symbol("A1") and valid_symbol("ABCDEFGH")
    assert not valid_symbol("") and not valid_symbol("ABCDEFGHI") and not valid_symbol("gld") and not valid_symbol("G L")
    assert valid_name("Gold Coin") and valid_name("\u0417\u043e\u043b\u043e\u0442") and not valid_name(" x")
    assert not valid_name("x ") and not valid_name("a  b") and not valid_name("a\nb") and not valid_name("")
    assert not valid_name("x" * (C.NAME_MAX + 1)) and not valid_name("caf\u00e9")
    assert valid_uri("ipfs://bafy") and valid_uri("ar://x") and valid_uri("https://a.b/c.png")
    assert not valid_uri("ipfs://") and not valid_uri("http://x") and not valid_uri("ipfs://a b")
    assert not valid_uri("https://" + "a" * C.URI_MAX)
    assert fold("a r t") == "ART" and fold("\u0410RT") == "ART" and fold("\u0430\u0440\u0442") == "APT"


@pytest.mark.parametrize("name,symbol", [("Gold", "ART"), ("ArtCoin", "GLD"), ("A R T", "GLD"),
                                         ("\u0410rt", "GLD"), ("Gold", "USDT"), ("official", "GLD")])
def test_reserved_and_look_alike_names_are_refused(env, name, symbol):
    assert "reserved" in env.reject(env.alice.token_create_tx(env.bc, name, symbol, 2, 1000)).lower()


# -- fungible tokens ----------------------------------------------------------------------------------------------

def test_token_lifecycle(env):
    a, b = env.alice, env.bob
    gld = env.new_token(a, supply=1_000, mintable=True, max_supply=5_000)
    t = env.bc.assets.t["tokens"][gld]
    assert (t["creator"], t["supply"], t["max_supply"], t["decimals"]) == (a.address, 1_000, 5_000, 2)
    assert env.tok(gld, a) == 1_000

    env.step([a.token_transfer_tx(env.bc, gld, b.address, 400)])
    assert (env.tok(gld, a), env.tok(gld, b)) == (600, 400)

    env.step([a.token_mint_tx(env.bc, gld, b.address, 4_000)])                      # exactly max_supply
    assert env.bc.assets.t["tokens"][gld]["supply"] == 5_000 and env.tok(gld, b) == 4_400
    assert "max_supply" in env.reject(a.token_mint_tx(env.bc, gld, b.address, 1))
    assert "creator" in env.reject(b.token_mint_tx(env.bc, gld, b.address, 1))

    env.step([b.token_burn_tx(env.bc, gld, 400)])
    assert env.bc.assets.t["tokens"][gld]["supply"] == 4_600 and env.tok(gld, b) == 4_000
    assert "Insufficient" in env.reject(a.token_transfer_tx(env.bc, gld, b.address, 601))
    assert "recipient" in env.reject(a.token_transfer_tx(env.bc, gld, a.address, 1))


def test_token_creation_costs_only_the_normal_fee_and_checks_the_payload(env):
    a = env.alice
    before = env.art(a)
    gld = env.new_token(a)
    assert C.TOKEN_CREATE_FEE == 0 and before - env.art(a) < ARTOSHI // 100     # only the normal transaction fee
    for bad in ({"decimals": 19}, {"decimals": -1}, {"supply": C.MAX_TOKEN_SUPPLY + 1}, {"supply": -1},
                {"supply": 0}, {"decimals": True}):
        kw = {"name": "Gold2", "symbol": "GL2", "decimals": 2, "supply": 10, "mintable": False}
        kw.update(bad)
        tx = a.asset_tx(env.bc, "token_create", kw, C.TOKEN_CREATE_FEE)
        env.reject(tx)
    wrong_fee = a.asset_tx(env.bc, "token_create", {"name": "G", "symbol": "G", "decimals": 0, "supply": 1,
                                                    "mintable": False}, C.TOKEN_CREATE_FEE + 1)
    assert "must burn exactly" in env.reject(wrong_fee)
    extra = a.asset_tx(env.bc, "token_create", {"name": "G", "symbol": "G", "decimals": 0, "supply": 1,
                                                "mintable": False, "unexpected": 1}, C.TOKEN_CREATE_FEE)
    assert "Invalid token_create" in env.reject(extra)
    assert gld in env.bc.assets.t["tokens"]


def test_fixed_supply_token_cannot_be_minted_and_burn_keeps_it_fixed(env):
    a = env.alice
    gld = env.new_token(a, supply=100)
    assert "not mintable" in env.reject(a.token_mint_tx(env.bc, gld, a.address, 1))
    env.step([a.token_burn_tx(env.bc, gld, 30)])
    t = env.bc.assets.t["tokens"][gld]
    assert t["supply"] == t["max_supply"] == 70


def test_creator_token_limit(env):
    a = env.alice
    for i in range(C.MAX_TOKENS_PER_CREATOR):
        env.new_token(a, name=f"T{i}", symbol=f"T{i}", supply=1)
    assert "limit" in env.reject(a.token_create_tx(env.bc, "Extra", "EXT", 0, 1)).lower()
    env.step([env.bob.token_create_tx(env.bc, "Bob", "BOB", 0, 1)])           # another creator is unaffected


def test_token_transfer_to_unknown_token_or_bad_address(env):
    a = env.alice
    gld = env.new_token(a)
    assert "not found" in env.reject(a.token_transfer_tx(env.bc, "f" * 16, env.bob.address, 1))
    assert "recipient" in env.reject(a.token_transfer_tx(env.bc, gld, "ART1nothex", 1))
    assert "recipient" in env.reject(a.token_transfer_tx(env.bc, gld, custody_holder("abc"), 1))


# -- NFT collections and items ------------------------------------------------------------------------------------

def test_collection_and_item_lifecycle(env):
    a, b = env.alice, env.bob
    col = env.new_collection(a, max_supply=3, royalty_bps=500)
    assert env.bc.assets.t["collections"][col]["royalty_bps"] == 500
    assert env.mint_item(a, col) == 1
    assert env.mint_item(a, col, to=b) == 2
    assert env.bc.assets.t["items"][f"{col}:2"]["owner"] == b.address

    env.step([b.item_transfer_tx(env.bc, col, 2, a.address)])
    assert env.bc.assets.t["items"][f"{col}:2"]["owner"] == a.address
    assert "Not your item" in env.reject(b.item_transfer_tx(env.bc, col, 2, b.address))

    env.step([a.item_burn_tx(env.bc, col, 1)])
    assert f"{col}:1" not in env.bc.assets.t["items"]
    assert env.bc.assets.t["collections"][col]["minted"] == 2          # token ids are never reused
    assert env.mint_item(a, col) == 3
    assert "fully minted" in env.reject(a.item_mint_tx(env.bc, col, a.address, URI))
    assert "creator" in env.reject(b.item_mint_tx(env.bc, col, b.address, URI))


def test_item_mint_fee_and_payload_checks(env):
    a = env.alice
    col = env.new_collection(a)
    for bad in ("http://x.y/z", "ipfs://", "ipfs://has space", "x" * 200):
        env.reject(a.item_mint_tx(env.bc, col, a.address, bad))
    env.reject(a.item_mint_tx(env.bc, col, a.address, URI, sha256="ZZ"))
    env.reject(a.item_mint_tx(env.bc, col, "bad address", URI))
    env.reject(a.item_mint_tx(env.bc, "0" * 16, a.address, URI))
    ok = a.item_mint_tx(env.bc, col, a.address, URI, sha256="ab" * 32)
    env.step([ok])
    assert env.bc.assets.t["items"][f"{col}:1"]["sha256"] == "ab" * 32


def test_collection_limits(env):
    a = env.alice
    for bad in (dict(max_supply=0), dict(max_supply=C.MAX_COLLECTION_SUPPLY + 1),
                dict(royalty_bps=C.MAX_ROYALTY_BPS + 1), dict(base_uri="ftp://x")):
        env.reject(a.collection_create_tx(env.bc, "Gal", "GAL", **bad))
    for i in range(C.MAX_COLLECTIONS_PER_CREATOR):
        env.new_collection(a, name=f"C{i}", symbol=f"C{i}")
    assert "limit" in env.reject(a.collection_create_tx(env.bc, "More", "MORE")).lower()


def test_closed_collection_cannot_mint(env):
    a = env.alice
    col = env.new_collection(a, mintable=False)
    assert "closed" in env.reject(a.item_mint_tx(env.bc, col, a.address, URI))


# -- fixed-price marketplace ------------------------------------------------------------------------------------

def _listing(env, seller, col, token, price):
    tx = seller.listing_create_tx(env.bc, price, collection=col, token=token)
    env.step([tx])
    return tx.tx_hash()[:16]


def test_item_sale_pays_seller_creator_royalty_and_burns_the_protocol_fee(env):
    a, b, c = env.alice, env.bob, env.carol
    col = env.new_collection(a, max_supply=5, royalty_bps=500)
    env.mint_item(a, col, to=b)
    price = 100 * ARTOSHI
    lid = _listing(env, b, col, 1, price)
    assert env.bc.assets.t["items"][f"{col}:1"]["owner"] == custody_holder(lid)
    assert "Not your item" in env.reject(b.item_transfer_tx(env.bc, col, 1, c.address))      # locked while listed
    assert "Not your item" in env.reject(b.listing_create_tx(env.bc, price, collection=col, token=1))

    wrong = b.asset_tx(env.bc, "listing_buy", {"listing": lid}, price - 1)
    assert "must burn exactly" in env.reject(wrong)

    before = {w.address: env.art(w) for w in (a, b, c)}
    buy = c.listing_buy_tx(env.bc, lid, price)
    env.step([buy])
    fee, royalty = price * C.MARKET_FEE_BPS // 10_000, price * 500 // 10_000
    assert before[c.address] - env.art(c) == price + buy.fee
    assert env.art(b) - before[b.address] == price - fee - royalty
    assert env.art(a) - before[a.address] == royalty
    assert env.bc.assets.t["items"][f"{col}:1"]["owner"] == c.address
    assert lid not in env.bc.assets.t["listings"]
    assert env.bc.assets.custody_art() == 0


def test_listing_cancel_and_expiry(env):
    a, b = env.alice, env.bob
    col = env.new_collection(a)
    env.mint_item(a, col)
    h = env.bc.height
    tx = a.listing_create_tx(env.bc, 10 * ARTOSHI, collection=col, token=1, expires=h + 4)
    env.step([tx])
    lid = tx.tx_hash()[:16]
    assert "not your" in env.reject(b.listing_cancel_tx(env.bc, lid)).lower()
    while env.bc.height + 1 < h + 4:
        env.step([])
    assert "expired" in env.reject(b.listing_buy_tx(env.bc, lid, 10 * ARTOSHI))
    env.step([a.listing_cancel_tx(env.bc, lid)])                         # the seller can always take it back
    assert env.bc.assets.t["items"][f"{col}:1"]["owner"] == a.address
    for bad in (dict(price=C.MIN_FILL_QUOTE - 1), dict(price=C.MAX_SUPPLY + 1),
                dict(price=10 ** 9, expires=env.bc.height + C.MAX_LISTING_BLOCKS + 5)):
        env.reject(a.listing_create_tx(env.bc, collection=col, token=1, **bad))


def test_token_lot_listing_has_no_royalty(env):
    a, b = env.alice, env.bob
    gld = env.new_token(a, supply=1_000)
    tx = a.listing_create_tx(env.bc, 50 * ARTOSHI, asset=gld, qty=600)
    env.step([tx])
    lid = tx.tx_hash()[:16]
    assert env.tok(gld, a) == 400 and env.bc.assets.bal(gld, custody_holder(lid)) == 600
    env.reject(a.listing_create_tx(env.bc, 50 * ARTOSHI, asset=gld, qty=401))      # only 400 left
    before_a = env.art(a)
    env.step([b.listing_buy_tx(env.bc, lid, 50 * ARTOSHI)])
    assert env.tok(gld, b) == 600
    assert env.art(a) - before_a == 50 * ARTOSHI - 50 * ARTOSHI * C.MARKET_FEE_BPS // 10_000


def test_listing_count_limit(env, monkeypatch):
    monkeypatch.setattr(C, "MAX_LISTINGS_PER_ADDRESS", 2)
    a = env.alice
    col = env.new_collection(a)
    for _ in range(3):
        env.mint_item(a, col)
    _listing(env, a, col, 1, 10 ** 8)
    _listing(env, a, col, 2, 10 ** 8)
    assert "Too many" in env.reject(a.listing_create_tx(env.bc, 10 ** 8, collection=col, token=3))


# -- auctions ----------------------------------------------------------------------------------------------------

def _auction(env, seller, col, token, reserve, duration=10, inc=500):
    tx = seller.auction_create_tx(env.bc, col, token, reserve, duration, inc)
    env.step([tx])
    return tx.tx_hash()[:16]


def test_auction_full_flow_with_refund_royalty_and_fee(env):
    a, b, c = env.alice, env.bob, env.carol
    col = env.new_collection(a, royalty_bps=1000)
    env.mint_item(a, col, to=b)
    aid = _auction(env, b, col, 1, 10 * ARTOSHI)
    assert env.bc.assets.t["items"][f"{col}:1"]["owner"] == custody_holder(aid)

    assert "reserve" in env.reject(c.auction_bid_tx(env.bc, aid, 10 * ARTOSHI - 1))
    assert "seller" in env.reject(b.auction_bid_tx(env.bc, aid, 10 * ARTOSHI))
    bid1 = a.auction_bid_tx(env.bc, aid, 10 * ARTOSHI)
    env.step([bid1])
    assert env.bc.assets.custody_art() == 10 * ARTOSHI
    assert "increment" in env.reject(c.auction_bid_tx(env.bc, aid, 10 * ARTOSHI + 1))

    before_a = env.art(a)
    bid2 = c.auction_bid_tx(env.bc, aid, 12 * ARTOSHI)
    env.step([bid2])
    assert env.art(a) - before_a == 10 * ARTOSHI                      # the outbid bidder is refunded in the same block
    assert env.bc.assets.custody_art() == 12 * ARTOSHI
    assert "not ended" in env.reject(a.auction_settle_tx(env.bc, aid))
    assert "bids cannot" in env.reject(b.auction_cancel_tx(env.bc, aid))

    while env.bc.height + 1 < env.bc.assets.t["auctions"][aid]["end"]:
        env.step([])
    assert "ended" in env.reject(a.auction_bid_tx(env.bc, aid, 20 * ARTOSHI))
    b0, a0 = env.art(b), env.art(a)
    env.step([c.auction_settle_tx(env.bc, aid)])                        # anybody may settle
    price = 12 * ARTOSHI
    fee, royalty = price * C.MARKET_FEE_BPS // 10_000, price * 1000 // 10_000
    assert env.art(b) - b0 == price - fee - royalty
    assert env.art(a) - a0 == royalty
    assert env.bc.assets.t["items"][f"{col}:1"]["owner"] == c.address
    assert aid not in env.bc.assets.t["auctions"] and env.bc.assets.custody_art() == 0


def test_auction_anti_sniping_extends_the_end(env):
    a, b = env.alice, env.bob
    col = env.new_collection(a)
    env.mint_item(a, col)
    aid = _auction(env, a, col, 1, 10 ** 8, duration=C.MIN_AUCTION_BLOCKS + 10)
    end = env.bc.assets.t["auctions"][aid]["end"]
    while env.bc.height + 1 < end - 2:
        env.step([])
    env.step([b.auction_bid_tx(env.bc, aid, 10 ** 8)])
    assert env.bc.assets.t["auctions"][aid]["end"] == env.bc.height + C.AUCTION_EXTENSION_BLOCKS
    assert env.bc.assets.t["auctions"][aid]["end"] > end - 2


def test_auction_without_bids_returns_the_item_and_can_be_cancelled(env):
    a = env.alice
    col = env.new_collection(a)
    env.mint_item(a, col)
    env.mint_item(a, col)
    aid1 = _auction(env, a, col, 1, 10 ** 8, duration=C.MIN_AUCTION_BLOCKS)
    aid2 = _auction(env, a, col, 2, 10 ** 8)
    env.step([a.auction_cancel_tx(env.bc, aid2)])
    assert env.bc.assets.t["items"][f"{col}:2"]["owner"] == a.address
    while env.bc.height + 1 < env.bc.assets.t["auctions"][aid1]["end"]:
        env.step([])
    env.step([env.bob.auction_settle_tx(env.bc, aid1)])
    assert env.bc.assets.t["items"][f"{col}:1"]["owner"] == a.address
    for bad in (dict(reserve=1), dict(duration=1), dict(duration=C.MAX_AUCTION_BLOCKS + 1), dict(inc=10_001)):
        kw = dict(reserve=10 ** 8, duration=10, inc=500)
        kw.update(bad)
        env.reject(a.auction_create_tx(env.bc, col, 1, kw["reserve"], kw["duration"], kw["inc"]))


# -- order book --------------------------------------------------------------------------------------------------

P2 = 2 * ARTOSHI        # price: 2 ART per WHOLE token (decimals = 2, so 100 units)


def _book(env, gld):
    return sorted(((o["side"], o["price"], o["rem"]) for o in env.bc.assets.t["orders"].values()
                   if o["asset"] == gld))


def _setup_market(env, supply=100_000):
    gld = env.new_token(env.alice, supply=supply, decimals=2)
    # an action needs the sender's earlier transactions to be confirmed first: one action per sender per block
    env.step([env.alice.token_transfer_tx(env.bc, gld, env.bob.address, supply // 4)])
    env.step([env.alice.token_transfer_tx(env.bc, gld, env.carol.address, supply // 4)])
    return gld


def test_order_book_sell_rests_and_buyer_takes_part_of_it_at_the_maker_price(env):
    a, b = env.alice, env.bob
    gld = _setup_market(env)
    sell = a.order_place_tx(env.bc, gld, "sell", P2, 1_000)
    env.step([sell])
    oid = sell.tx_hash()[:16]
    assert env.bc.assets.bal(gld, custody_holder(oid)) == 1_000 and _book(env, gld) == [("sell", P2, 1_000)]

    a0, b0, t0 = env.art(a), env.art(b), env.tok(gld, b)
    buy = b.order_place_tx(env.bc, gld, "buy", int(2.5 * ARTOSHI), 400)            # willing to pay 2.5, pays 2.0
    env.step([buy])
    quote = -(-400 * P2 // 100)                                                    # 8 ART
    fee = quote * C.ORDERBOOK_FEE_BPS // 10_000
    assert env.tok(gld, b) - t0 == 400
    assert b0 - env.art(b) == quote + buy.fee                                      # the unused lock came back
    assert env.art(a) - a0 == quote - fee
    assert _book(env, gld) == [("sell", P2, 600)]
    assert env.bc.assets.custody_art() == 0


def test_order_book_price_time_priority_and_partial_fills(env):
    a, b, c = env.alice, env.bob, env.carol
    gld = _setup_market(env)
    s1 = a.order_place_tx(env.bc, gld, "sell", 3 * ARTOSHI, 500)
    s2 = b.order_place_tx(env.bc, gld, "sell", 2 * ARTOSHI, 500)
    s3 = c.order_place_tx(env.bc, gld, "sell", 2 * ARTOSHI, 500)                    # same price as s2, but newer
    env.step([s1])
    env.step([s2])
    env.step([s3])
    # carol would trade against her own s3 after s2: rejected (she has to cancel it first)
    assert "own order" in env.reject(c.order_place_tx(env.bc, gld, "buy", 3 * ARTOSHI, 700))
    # alice (limit 2 ART) takes all of s2 (bob, older) and 200 of s3 (carol); s1 at 3 ART is untouched
    d = env.alice
    buy = d.order_place_tx(env.bc, gld, "buy", 2 * ARTOSHI, 700)
    env.step([buy])
    book = _book(env, gld)
    assert ("sell", 3 * ARTOSHI, 500) in book and ("sell", 2 * ARTOSHI, 300) in book and len(book) == 2
    assert env.tok(gld, d) == 50_000 - 500 + 700


def test_order_book_taker_leftover_rests_and_ioc_and_post_only(env):
    a, b = env.alice, env.bob
    gld = _setup_market(env)
    env.step([a.order_place_tx(env.bc, gld, "sell", P2, 300)])
    env.step([b.order_place_tx(env.bc, gld, "buy", P2, 1_000)])                     # 300 filled, 700 rests
    assert _book(env, gld) == [("buy", P2, 700)]
    o = list(env.bc.assets.t["orders"].values())[0]
    assert o["locked_art"] == -(-700 * P2 // 100)
    env.reject(a.order_place_tx(env.bc, gld, "sell", P2, 100, tif="post_only"))     # would trade
    env.step([a.order_place_tx(env.bc, gld, "sell", 3 * ARTOSHI, 100, tif="post_only")])   # does not cross: rests
    before = env.tok(gld, a)
    env.step([a.order_place_tx(env.bc, gld, "sell", P2, 900, tif="ioc")])           # fills 700, the rest returns
    assert before - env.tok(gld, a) == 700
    assert _book(env, gld) == [("sell", 3 * ARTOSHI, 100)]


def test_order_book_taker_sell_hits_resting_buy_with_floor_rounding(env):
    a, b = env.alice, env.bob
    gld = _setup_market(env)
    env.step([b.order_place_tx(env.bc, gld, "buy", 3 * ARTOSHI + 1, 333)])
    a0 = env.art(a)
    sell = a.order_place_tx(env.bc, gld, "sell", 3 * ARTOSHI, 200)
    env.step([sell])
    quote = (200 * (3 * ARTOSHI + 1)) // 100                                         # the resting (maker) price, floored
    assert env.art(a) - a0 == quote - quote * C.ORDERBOOK_FEE_BPS // 10_000 - sell.fee
    assert _book(env, gld) == [("buy", 3 * ARTOSHI + 1, 133)]


def test_order_cancel_returns_escrow(env):
    a, b = env.alice, env.bob
    gld = _setup_market(env)
    s = a.order_place_tx(env.bc, gld, "sell", P2, 500)
    bb = b.order_place_tx(env.bc, gld, "buy", P2 // 2, 400)
    env.step([s, bb])
    t0, a0 = env.tok(gld, a), env.art(b)
    sid, bid = s.tx_hash()[:16], bb.tx_hash()[:16]
    assert "Not your" in env.reject(b.order_cancel_tx(env.bc, sid))
    env.step([a.order_cancel_tx(env.bc, sid), b.order_cancel_tx(env.bc, bid)])
    assert env.tok(gld, a) - t0 == 500 and env.bc.assets.t["orders"] == {}
    assert env.bc.assets.custody_art() == 0
    assert env.art(b) > a0


def test_order_book_dust_and_fill_limits_and_expiry(env, monkeypatch):
    a, b = env.alice, env.bob
    gld = _setup_market(env)
    env.step([a.order_place_tx(env.bc, gld, "sell", P2, 100_00)])
    # an order worth less than MIN_FILL_QUOTE is refused
    assert "below the minimum" in env.reject(b.order_place_tx(env.bc, gld, "buy", 1, 1))
    # expired resting orders are ignored by matching
    h = env.bc.height
    env.step([a.order_place_tx(env.bc, gld, "sell", P2 // 2, 400, expires=h + 3)])
    while env.bc.height + 1 < h + 3:
        env.step([])
    t0 = env.tok(gld, b)
    env.step([b.order_place_tx(env.bc, gld, "buy", P2, 400, tif="ioc")])             # matches the 2.0 ask, not the expired 1.0
    assert env.tok(gld, b) - t0 == 400
    # fill limit: a taker needing more than MAX_FILLS_PER_ORDER fills gets only that many, the rest is refunded
    monkeypatch.setattr(C, "MAX_FILLS_PER_ORDER", 2)
    gld2 = env.new_token(env.carol, name="Silver", symbol="SLV", supply=10_000, decimals=2)
    for i in range(3):
        env.step([env.carol.order_place_tx(env.bc, gld2, "sell", 2 * ARTOSHI + i, 100)])
    t0, a0 = env.tok(gld2, a), env.art(a)
    env.step([a.order_place_tx(env.bc, gld2, "buy", 3 * ARTOSHI, 300)])
    assert env.tok(gld2, a) - t0 == 200 and len(env.bc.assets.t["orders"]) >= 1
    assert not any(o["owner"] == a.address and o["asset"] == gld2 for o in env.bc.assets.t["orders"].values())


def test_order_limits_and_validation(env, monkeypatch):
    a = env.alice
    gld = _setup_market(env)
    assert "Insufficient" in env.reject(a.order_place_tx(env.bc, gld, "sell", P2, 10 ** 9))
    monkeypatch.setattr(C, "MAX_ORDERS_PER_ADDRESS", 2)
    for p in (3, 4):
        env.step([a.order_place_tx(env.bc, gld, "sell", p * ARTOSHI, 100)])
    assert "Too many" in env.reject(a.order_place_tx(env.bc, gld, "sell", 5 * ARTOSHI, 100))
    for bad in (dict(price=0), dict(price=C.MAX_PRICE + 1), dict(qty=0)):
        kw = dict(price=P2, qty=100)
        kw.update(bad)
        tx = a.asset_tx(env.bc, "order_place", {"asset": gld, "side": "sell", **kw})
        env.reject(tx)
    env.reject(a.asset_tx(env.bc, "order_place", {"asset": gld, "side": "hold", "price": P2, "qty": 100}))
    env.reject(a.asset_tx(env.bc, "order_place", {"asset": gld, "side": "sell", "price": P2, "qty": 100,
                                                  "tif": "fok"}))


# -- AMM pools ---------------------------------------------------------------------------------------------------

def _pool(env, tokens=10_000, art=100 * ARTOSHI):
    gld = _setup_market(env)
    env.step([env.alice.pool_create_tx(env.bc, gld, tokens, art)])
    return gld


def test_pool_creation_and_swaps_keep_k_and_conserve(env):
    a, b = env.alice, env.bob
    gld = _pool(env)
    p = env.bc.assets.t["pools"][gld]
    assert (p["token"], p["art"], p["lp_total"]) == (10_000, 100 * ARTOSHI, math.isqrt(10_000 * 100 * ARTOSHI))
    assert env.bc.assets.lp(gld, a.address) == p["lp_total"] - C.AMM_MINIMUM_LIQUIDITY
    assert env.bc.assets.custody_art() == 100 * ARTOSHI
    assert "already exists" in env.reject(b.pool_create_tx(env.bc, gld, 1_000, 10 * ARTOSHI))

    k0 = p["token"] * p["art"]
    t0 = env.tok(gld, b)
    amount_in = 10 * ARTOSHI
    eff = amount_in * (10_000 - C.AMM_FEE_BPS)
    expected = eff * p["token"] // (p["art"] * 10_000 + eff)
    env.step([b.pool_swap_tx(env.bc, gld, "buy", amount_in, min_out=expected)])
    assert env.tok(gld, b) - t0 == expected
    p = env.bc.assets.t["pools"][gld]
    assert p["token"] * p["art"] >= k0 and env.bc.assets.custody_art() == p["art"]

    k1, a0 = p["token"] * p["art"], env.art(b)
    sell = b.pool_swap_tx(env.bc, gld, "sell", 500)
    env.step([sell])
    p = env.bc.assets.t["pools"][gld]
    assert p["token"] * p["art"] >= k1 and env.art(b) > a0 - sell.fee


def test_pool_slippage_protection_and_bad_swaps(env):
    b = env.bob
    gld = _pool(env)
    p = env.bc.assets.t["pools"][gld]
    eff = 10 * ARTOSHI * (10_000 - C.AMM_FEE_BPS)
    exact = eff * p["token"] // (p["art"] * 10_000 + eff)
    assert "minimum" in env.reject(b.pool_swap_tx(env.bc, gld, "buy", 10 * ARTOSHI, min_out=exact + 1))
    assert "Insufficient" in env.reject(b.pool_swap_tx(env.bc, gld, "sell", env.tok(gld, b) + 1))
    env.reject(b.asset_tx(env.bc, "pool_swap", {"asset": gld, "dir": "sideways", "amount_in": 5, "min_out": 0}))
    assert "Pool not found" in env.reject(b.pool_swap_tx(env.bc, "0" * 16, "sell", 5))
    assert "too small" in env.reject(env.carol.pool_create_tx(env.bc, env.new_token(env.carol, name="Tiny", symbol="TNY",
                                                                                   supply=100), 10, 5))


def test_pool_add_and_remove_liquidity(env):
    a, b = env.alice, env.bob
    gld = _pool(env)
    p = env.bc.assets.t["pools"][gld]
    # bob adds liquidity offering more ART than needed: the excess is refunded, tokens beyond the ratio stay with him
    b0, t0 = env.art(b), env.tok(gld, b)
    add = b.pool_add_tx(env.bc, gld, 1_000, 30 * ARTOSHI)
    env.step([add])
    shares = env.bc.assets.lp(gld, b.address)
    assert shares == 1_000 * p["lp_total"] // p["token"]
    used_t = -(-shares * p["token"] // p["lp_total"])
    used_a = -(-shares * p["art"] // p["lp_total"])
    assert t0 - env.tok(gld, b) == used_t and b0 - env.art(b) == used_a + add.fee
    assert "below the minimum" in env.reject(b.pool_add_tx(env.bc, gld, 1_000, 30 * ARTOSHI, min_lp=10 ** 18))

    p = env.bc.assets.t["pools"][gld]
    rem = b.pool_remove_tx(env.bc, gld, shares)
    env.step([rem])
    p2 = env.bc.assets.t["pools"][gld]
    assert env.bc.assets.lp(gld, b.address) == 0
    assert p["token"] - p2["token"] == shares * p["token"] // p["lp_total"]
    assert "Insufficient LP" in env.reject(b.pool_remove_tx(env.bc, gld, 1))
    # the liquidity locked by the first deposit can never be withdrawn
    everything = env.bc.assets.lp(gld, a.address)
    env.step([a.pool_remove_tx(env.bc, gld, everything)])
    left = env.bc.assets.t["pools"][gld]
    assert left["lp_total"] == C.AMM_MINIMUM_LIQUIDITY and left["token"] > 0 and left["art"] > 0


# -- state machine properties -------------------------------------------------------------------------------------

def test_failed_block_leaves_no_trace_and_replay_is_deterministic(env):
    from artcoin.core.models import merkle_root
    a, b = env.alice, env.bob
    gld = env.new_token(a, supply=1_000)
    ok = a.token_transfer_tx(env.bc, gld, b.address, 10)
    env.add(ok)
    blk = mine_instant(env.bc, env.miner.address)
    bad = b.token_transfer_tx(env.bc, gld, a.address, 999_999)                      # b does not own that much
    blk.transactions.append(bad)
    blk.merkle_root = merkle_root([t.tx_hash() for t in blk.transactions])
    blk.hash = blk.compute_hash()
    h0 = state_hash(env.bc)
    ok_, msg = env.bc.submit_block(blk)
    assert not ok_ and "Insufficient token balance" in msg
    assert state_hash(env.bc) == h0 and check_invariants(env.bc.assets) == []
    # the pending valid transaction still lands in a good block
    env.step([])
    assert env.tok(gld, b) == 10

    # replaying the whole chain on a fresh node gives exactly the same state
    fresh = Blockchain(testnet=True)
    for blk in env.bc.chain[1:]:
        assert fresh.submit_block(blk)[0]
    assert state_hash(fresh) == state_hash(env.bc)
    assert fresh.assets.view() == env.bc.assets.view()


def test_assets_survive_snapshot_restore_and_tail_replay(env, tmp_path):
    RegtestConfig.apply()
    path = str(tmp_path / "chain.db")
    bc = Blockchain(testnet=True, db_path=path)
    m, a, b = Wallet("miner"), Wallet("alice"), Wallet("bob")
    for _ in range(30):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    for w in (a, b):
        assert bc.add_transaction(m.create_tx(bc, w.address, 200.0, fee=0.001))[0]
    assert bc.submit_block(mine_instant(bc, m.address))[0]
    tx = a.token_create_tx(bc, "Gold", "GLD", 2, 5_000)
    assert bc.add_transaction(tx)[0]
    assert bc.submit_block(mine_instant(bc, m.address))[0]
    col = a.collection_create_tx(bc, "Gal", "GAL", royalty_bps=300)
    assert bc.add_transaction(col)[0]
    assert bc.submit_block(mine_instant(bc, m.address))[0]
    gld = tx.tx_hash()[:16]
    bc.flush_state()                                                                # snapshot WITH assets
    for t in (a.order_place_tx(bc, gld, "sell", P2, 700),):                         # one action per sender per block
        assert bc.add_transaction(t)[0], t.tx_type
    assert bc.submit_block(mine_instant(bc, m.address))[0]                          # in the TAIL after the snapshot
    t = a.item_mint_tx(bc, col.tx_hash()[:16], b.address, URI)
    assert bc.add_transaction(t)[0]
    assert bc.submit_block(mine_instant(bc, m.address))[0]
    expect, view = state_hash(bc), bc.assets.view()
    assert check_invariants(bc.assets) == []
    bc.store.close()

    again = Blockchain.open_db(path, testnet=True)
    assert again.assets.view() == view and state_hash(again) == expect
    assert check_invariants(again.assets) == []


def test_random_hostile_payloads_never_crash_and_never_change_state(env):
    import json
    import random
    rng = random.Random(2026)
    a, b = env.alice, env.bob
    gld = _pool(env)
    col = env.new_collection(a)
    env.mint_item(a, col)
    junk = [None, True, False, 0, 1, -1, 10 ** 40, 2 ** 64, 1.5, "", "x", "0" * 16, gld, col, a.address, b.address,
            [], {}, [1], {"a": 1}, "ipfs://x", custody_holder("a"), "A" * 300]
    from artcoin.core.models import ASSET_ACTION_TYPES
    keys = ["asset", "to", "amount", "name", "symbol", "decimals", "supply", "mintable", "max_supply", "uri",
            "collection", "token", "price", "qty", "side", "tif", "expires", "listing", "auction", "order",
            "reserve", "duration", "min_increment_bps", "bid", "kind", "dir", "amount_in", "min_out",
            "token_amount", "art", "min_lp", "lp", "min_token", "min_art", "royalty_bps", "base_uri", "sha256"]
    h0 = state_hash(env.bc)
    rejected = 0
    for i in range(500):
        t = rng.choice(ASSET_ACTION_TYPES)
        payload = {rng.choice(keys): rng.choice(junk) for _ in range(rng.randint(0, 7))}
        if rng.random() < 0.5 and t in ("order_place", "pool_swap", "listing_create", "pool_add", "token_transfer"):
            payload.update(asset=rng.choice([gld, col, "0" * 16]), side=rng.choice(["buy", "sell"]),
                           dir=rng.choice(["buy", "sell"]), amount_in=rng.choice([0, 1, 10 ** 9]))
        amount = rng.choice([0, 0, 1, C.TOKEN_CREATE_FEE, 10 ** 9])
        w = rng.choice([a, b])
        tx = w.asset_tx(env.bc, t, payload, amount)
        try:
            ok, msg = env.bc.add_transaction(tx)
        except Exception as e:                                                       # must never raise
            pytest.fail(f"{t} {json.dumps(payload, default=str)[:200]} raised {e!r}")
        if not ok:
            rejected += 1
            assert state_hash(env.bc) == h0, f"a rejected {t} changed the state: {payload}"
        else:
            env.bc.pending_tx.clear()                                                # accepted by chance: do not mine it
            assert state_hash(env.bc) == h0
    assert rejected > 400


# -- randomised stateful walk: every invariant must hold after every block ------------------------------------------

def _random_tx(env, rng, w, gld, col):
    bc, st = env.bc, env.bc.assets.t
    mine = [k for k, v in st["items"].items() if v["owner"] == w.address]
    kind = rng.choice(["transfer", "buy", "sell", "cancel_order", "swap_buy", "swap_sell", "pool_add", "pool_remove",
                       "list", "buy_listing", "cancel_listing", "auction", "bid", "settle", "cancel_auction", "mint"])
    price = rng.choice([1, 2, 2, 3]) * ARTOSHI + rng.choice([0, 0, 7])
    qty = rng.choice([100, 250, 1_000, 3_333])
    if kind == "transfer":
        return w.token_transfer_tx(bc, gld, rng.choice([x for x in (env.alice, env.bob, env.carol) if x is not w]).address,
                                   rng.choice([1, 50, 500]))
    if kind in ("buy", "sell"):
        return w.order_place_tx(bc, gld, kind, price, qty, tif=rng.choice(["gtc", "gtc", "ioc", "post_only"]),
                                expires=rng.choice([0, 0, bc.height + rng.randint(2, 9)]))
    if kind == "cancel_order":
        own = [k for k, o in st["orders"].items() if o["owner"] == w.address]
        return w.order_cancel_tx(bc, rng.choice(own)) if own else None
    if kind == "swap_buy":
        return w.pool_swap_tx(bc, gld, "buy", rng.choice([10 ** 6, 10 ** 8, 3 * 10 ** 8]))
    if kind == "swap_sell":
        return w.pool_swap_tx(bc, gld, "sell", rng.choice([5, 100, 400]))
    if kind == "pool_add":
        return w.pool_add_tx(bc, gld, rng.choice([100, 500]), rng.choice([10 ** 8, 5 * 10 ** 8]))
    if kind == "pool_remove":
        have = bc.assets.lp(gld, w.address)
        return w.pool_remove_tx(bc, gld, rng.randint(1, have)) if have else None
    if kind == "list" and mine:
        return w.listing_create_tx(bc, rng.choice([10 ** 7, 10 ** 8]), collection=col, token=int(rng.choice(mine).split(":")[1]),
                                   expires=rng.choice([0, bc.height + 6]))
    if kind == "buy_listing" and st["listings"]:
        lid = rng.choice(list(st["listings"]))
        return w.listing_buy_tx(bc, lid, st["listings"][lid]["price"])
    if kind == "cancel_listing":
        own = [k for k, v in st["listings"].items() if v["seller"] == w.address]
        return w.listing_cancel_tx(bc, rng.choice(own)) if own else None
    if kind == "auction" and mine:
        return w.auction_create_tx(bc, col, int(rng.choice(mine).split(":")[1]), rng.choice([10 ** 7, 10 ** 8]),
                                   rng.randint(C.MIN_AUCTION_BLOCKS, C.MIN_AUCTION_BLOCKS + 8), rng.choice([0, 500]))
    if kind == "bid" and st["auctions"]:
        aid = rng.choice(list(st["auctions"]))
        au = st["auctions"][aid]
        return w.auction_bid_tx(bc, aid, max(au["reserve"], au["bid"] + rng.choice([1, au["bid"] // 20 + 1, 10 ** 7])))
    if kind == "settle" and st["auctions"]:
        return w.auction_settle_tx(bc, rng.choice(list(st["auctions"])))
    if kind == "cancel_auction":
        own = [k for k, v in st["auctions"].items() if v["seller"] == w.address]
        return w.auction_cancel_tx(bc, rng.choice(own)) if own else None
    if kind == "mint":
        return w.item_mint_tx(bc, col, w.address, URI) if w is env.alice else None
    return None


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 6])
def test_random_walk_keeps_every_invariant(env, seed):
    import random
    rng = random.Random(seed)
    gld = _pool(env)
    col = env.new_collection(env.alice, royalty_bps=rng.choice([0, 250, 1000]))
    for _ in range(4):
        env.mint_item(env.alice, col, to=rng.choice([env.alice, env.bob, env.carol]))
    done = {}
    for _ in range(220):
        added = []
        for w in rng.sample([env.alice, env.bob, env.carol], rng.randint(1, 3)):
            tx = _random_tx(env, rng, w, gld, col)
            if tx is not None and env.bc.add_transaction(tx)[0]:
                added.append(tx)
        blk = env.step(added, added=True)
        for tx in blk.transactions[1:]:
            done[tx.tx_type] = done.get(tx.tx_type, 0) + 1
    assert sum(done.values()) > 100, done
    for must in ("order_place", "pool_swap"):
        assert done.get(must, 0) > 5, done
    # every token unit and every ART is still accounted for after all that activity
    assert check_invariants(env.bc.assets) == []


def test_a_failing_action_never_leaves_a_partial_state(env):
    """Candidate building keeps going after a refused transaction, without rolling back first: every handler must
    therefore check everything BEFORE it changes anything. Direct check on a persistent context."""
    import random
    from artcoin.core.models import ASSET_ACTION_TYPES
    rng = random.Random(99)
    a, b, c = env.alice, env.bob, env.carol
    gld = _pool(env)
    col = env.new_collection(a, royalty_bps=300)
    env.mint_item(a, col, to=b)
    env.step([b.listing_create_tx(env.bc, 5 * ARTOSHI, collection=col, token=1)])
    env.step([a.order_place_tx(env.bc, gld, "sell", P2, 500)])
    bc = env.bc
    ctx = bc._new_tx_ctx()
    idx = bc.height + 1
    junk = [0, 1, -1, 7, 10 ** 6, 10 ** 12, 10 ** 31, "", "x", gld, col, a.address, b.address, True, None, [], {}]
    keys = ["asset", "to", "amount", "collection", "token", "price", "qty", "side", "tif", "expires", "listing",
            "auction", "order", "reserve", "duration", "min_increment_bps", "kind", "dir", "amount_in", "min_out",
            "token_amount", "art", "min_lp", "lp", "min_token", "min_art", "name", "symbol", "decimals", "supply",
            "mintable", "uri"]
    refused = 0
    for _ in range(1500):
        t = rng.choice(ASSET_ACTION_TYPES)
        payload = {rng.choice(keys): rng.choice(junk) for _ in range(rng.randint(1, 7))}
        if rng.random() < 0.5:
            payload.update(asset=gld, collection=col, token=1, side=rng.choice(["buy", "sell"]),
                           dir=rng.choice(["buy", "sell"]), amount_in=rng.choice([1, 10 ** 8]), price=P2, qty=100)
        w = rng.choice([a, b, c])
        tx = w.asset_tx(bc, t, payload, rng.choice([0, 0, 1, C.TOKEN_CREATE_FEE, 10 ** 8]))
        before, undo_before = bc.assets.view(), (list(ctx["undo"]["payouts"]), ctx["undo"]["pool_fees"])
        err = bc._tx_problem(tx, ctx, idx)
        if err:
            refused += 1
            assert bc.assets.view() == before, f"{t} left a partial state after the error {err!r}: {payload}"
            assert (ctx["undo"]["payouts"], ctx["undo"]["pool_fees"]) == undo_before
        else:
            bc.assets.rollback(ctx["undo"]["assets"])           # accepted by chance: undo it, keep the context clean
            ctx["undo"]["payouts"].clear()
            ctx["undo"]["pool_fees"] = 0
    assert refused > 1000
