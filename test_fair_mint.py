"""Fair mint (docs/21-assets.md section 2b) and app_fee: a token that anyone mints in fixed lots, and an optional payment
to the app that built an action. Every block is checked by test_assets.Env: the ledger invariants and the ART supply."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.assets import custody_holder
from test_assets import Env

ART = 10 ** 8


@pytest.fixture
def env():
    e = Env()
    yield e


def fair(**kw):
    p = {"name": "Ordi", "symbol": "ORDI", "decimals": 0, "per_mint": 1000, "mints": 10, "price": 0,
         "per_tx": 5, "per_block": 10, "per_address": 0, "start": 0, "end": 0}
    p.update(kw)
    return p


def create(e, w, **kw):
    tx = w.asset_tx(e.bc, "token_fair_create", fair(**kw), 0)
    e.step([tx])
    return tx.tx_hash()[:16]


def mint(e, w, tid, qty=1, **extra):
    f = e.bc.assets.t["fair"][tid]
    return w.asset_tx(e.bc, "token_fair_mint", {"asset": tid, "qty": qty, **extra}, f["price"] * qty + extra.get("app_fee", {}).get("amount", 0))


def test_free_fair_mint_to_sold_out(env):
    e = env
    tid = create(e, e.alice)
    tok = e.bc.assets.t["tokens"][tid]
    assert tok["supply"] == 0 and tok["max_supply"] == 10_000 and tok["mintable"] is False
    e.step([mint(e, e.bob, tid, 5)])
    e.step([mint(e, e.carol, tid, 5)])
    assert e.tok(tid, e.bob) == 5000 and e.tok(tid, e.carol) == 5000
    f = e.bc.assets.t["fair"][tid]
    assert f["done"] and f["minted"] == 10
    assert e.bc.assets.t["tokens"][tid]["supply"] == 10_000
    assert "over" in e.reject(mint(e, e.bob, tid, 1))
    # the creator cannot mint a fair token itself
    assert "not mintable" in e.reject(e.alice.asset_tx(e.bc, "token_mint", {"asset": tid, "to": e.alice.address, "amount": 1}, 0))


def test_paid_mint_pays_creator_and_validator_pool(env):
    e = env
    tid = create(e, e.alice, price=2 * ART)
    before = e.art(e.alice)
    e.step([mint(e, e.bob, tid, 3)])
    fee = 6 * ART * C.FAIR_FEE_BPS // 10_000
    assert e.art(e.alice) - before == 6 * ART - fee
    assert e.bc._last_ctx["undo"]["pool_fees"] == fee
    # the amount must be exact
    assert "must burn exactly" in e.reject(e.bob.asset_tx(e.bc, "token_fair_mint", {"asset": tid, "qty": 1}, ART))


def test_limits_per_tx_block_address_and_window(env):
    e = env
    h = e.bc.height
    tid = create(e, e.alice, per_tx=2, per_block=3, per_address=4, mints=20, start=h + 3, end=h + 12)
    assert "not started" in e.reject(mint(e, e.bob, tid, 1))
    while e.bc.height + 1 < h + 3:
        e.step([])
    assert "qty must be 1-2" in e.reject(mint(e, e.bob, tid, 3))
    # 2 + 1 fit in one block, a fourth lot must wait for the next block
    t1, t2 = mint(e, e.bob, tid, 2), None
    e.add(t1)
    t2 = e.carol.asset_tx(e.bc, "token_fair_mint", {"asset": tid, "qty": 1}, 0)
    e.add(t2)
    e.step([], added=True)
    assert e.bc.assets.t["fair"][tid]["minted"] == 3
    e.step([mint(e, e.bob, tid, 2)])
    assert "per address" in e.reject(mint(e, e.bob, tid, 1))
    while e.bc.height + 1 < h + 12:
        e.step([])
    assert "ended" in e.reject(mint(e, e.carol, tid, 1))


def test_per_block_overflow_waits_in_the_mempool(env):
    e = env
    tid = create(e, e.alice, per_tx=2, per_block=2, mints=6)
    a, b = mint(e, e.bob, tid, 2), e.carol.asset_tx(e.bc, "token_fair_mint", {"asset": tid, "qty": 2}, 0)
    e.add(a)
    e.add(b)                                      # accepted: the next block decides which one fits
    e.step([], added=True)
    assert e.bc.assets.t["fair"][tid]["minted"] == 2
    e.step([], added=True)                        # the other one goes into the following block
    assert e.bc.assets.t["fair"][tid]["minted"] == 4


def test_premine_lock_and_unlock(env):
    e = env
    h = e.bc.height
    tid = create(e, e.alice, mints=10, premine=3000, premine_unlock=h + 4)
    assert e.tok(tid, e.alice) == 0
    assert e.bc.assets.bal(tid, custody_holder(tid)) == 3000
    unlock = lambda: e.alice.asset_tx(e.bc, "token_fair_unlock", {"asset": tid}, 0)
    assert "locked until" in e.reject(unlock())
    assert "Only the creator" in e.reject(e.bob.asset_tx(e.bc, "token_fair_unlock", {"asset": tid}, 0))
    while e.bc.height + 1 < h + 4:
        e.step([])
    e.step([unlock()])
    assert e.tok(tid, e.alice) == 3000 and e.bc.assets.t["fair"][tid]["locked"] == 0
    # an unlocked premine is the creator's at once
    t2 = create(e, e.alice, symbol="FREE", name="Free", premine=500, mints=10)
    assert e.tok(t2, e.alice) == 500


def test_creator_share_is_capped(env):
    e = env
    bad = e.alice.asset_tx(e.bc, "token_fair_create", fair(mints=10, per_mint=1000, premine=6000, pool_tokens=5000,
                                                           pool_bps=5000, price=ART), 0)
    assert "at most 50 %" in e.reject(bad)
    ok = create(e, e.alice, mints=10, per_mint=1000, premine=6000, pool_tokens=4000, pool_bps=5000, price=ART)
    assert e.bc.assets.t["tokens"][ok]["max_supply"] == 20_000


@pytest.mark.parametrize("change,why", [
    ({"per_tx": 0}, "per_tx"), ({"per_tx": 21}, "per_tx"), ({"per_block": 0}, "per_block"),
    ({"per_address": 11}, "per_address"), ({"mints": 0}, "per_mint or mints"), ({"per_mint": 0}, "per_mint or mints"),
    ({"price": -1}, "price"), ({"pool_tokens": 10, "pool_bps": 0, "price": 1}, "pool reserve"),
    ({"pool_tokens": 10, "pool_bps": 100}, "pool reserve"), ({"premine_unlock": 10_000}, "premine_unlock"),
    ({"symbol": "ART"}, "reserved"), ({"extra": 1}, "Invalid token_fair_create payload"),
])
def test_create_values_are_checked(env, change, why):
    msg = env.reject(env.alice.asset_tx(env.bc, "token_fair_create", fair(**change), 0))
    assert why.lower() in msg.lower(), msg


def test_pool_reserve_opens_a_locked_pool_when_sold_out(env):
    e = env
    tid = create(e, e.alice, mints=4, per_tx=4, per_mint=1000, price=10 * ART, premine=1000, pool_tokens=2000,
                 pool_bps=5000)
    pool_try = e.alice.asset_tx(e.bc, "pool_create", {"asset": tid, "token_amount": 100, "art": ART}, ART)
    assert "opens when its fair mint ends" in e.reject(pool_try)
    before = e.art(e.alice)
    e.step([mint(e, e.bob, tid, 4)])
    paid = 40 * ART
    fee = paid // 100
    to_pool = (paid - fee) // 2
    assert e.art(e.alice) - before == paid - fee - to_pool
    pool = e.bc.assets.t["pools"][tid]
    assert pool["token"] == 2000 and pool["art"] == to_pool
    assert e.bc.assets.lp(tid, custody_holder(tid)) == pool["lp_total"] - C.AMM_MINIMUM_LIQUIDITY
    # nobody can take that liquidity out; trading works
    e.step([e.bob.asset_tx(e.bc, "pool_swap", {"asset": tid, "dir": "sell", "amount_in": 100, "min_out": 1}, 0)])
    assert e.bc.assets.t["fair"][tid]["done"]


def test_close_after_end_scales_the_reserve_and_burns_the_rest(env):
    e = env
    h = e.bc.height
    tid = create(e, e.alice, mints=10, per_tx=5, per_mint=1000, price=ART, pool_tokens=4000, pool_bps=10_000,
                 end=h + 6)
    e.step([mint(e, e.bob, tid, 5)])
    close = lambda w: w.asset_tx(e.bc, "token_fair_close", {"asset": tid}, 0)
    assert "not ended" in e.reject(close(e.carol))
    while e.bc.height + 1 < h + 6:
        e.step([])
    e.step([close(e.carol)])                         # anybody may close it
    tok, pool = e.bc.assets.t["tokens"][tid], e.bc.assets.t["pools"][tid]
    assert pool["token"] == 2000                     # half the lots were minted -> half the reserve
    assert tok["supply"] == 5000 + 2000 and tok["max_supply"] == tok["supply"]
    assert "already over" in e.reject(close(e.carol))


def test_tiny_reserve_is_burned_and_its_art_paid_to_the_creator(env):
    e = env
    h = e.bc.height
    tid = create(e, e.alice, mints=10, per_mint=1, price=1, pool_tokens=1, pool_bps=10_000, end=h + 4)
    e.step([mint(e, e.bob, tid, 1)])
    while e.bc.height + 1 < h + 4:
        e.step([])
    e.step([e.carol.asset_tx(e.bc, "token_fair_close", {"asset": tid}, 0)])
    assert tid not in e.bc.assets.t["pools"]
    assert e.bc.assets.t["tokens"][tid]["supply"] == 1


def test_burn_during_a_fair_mint_keeps_the_open_lots(env):
    e = env
    tid = create(e, e.alice, mints=10)
    e.step([mint(e, e.bob, tid, 2)])
    e.step([e.bob.asset_tx(e.bc, "token_burn", {"asset": tid, "amount": 500}, 0)])
    tok = e.bc.assets.t["tokens"][tid]
    assert tok["supply"] == 1500 and tok["max_supply"] == 9500
    e.step([mint(e, e.carol, tid, 5)])
    assert e.bc.assets.t["tokens"][tid]["supply"] == 6500


def test_app_fee_is_paid_in_the_same_transaction(env):
    e = env
    app = e.carol
    before = e.art(app)
    af = {"to": app.address, "amount": ART // 2}
    t = e.alice.asset_tx(e.bc, "token_fair_create", {**fair(price=ART), "app_fee": af}, ART // 2)
    e.step([t])
    tid = t.tx_hash()[:16]
    creator_before = e.art(e.alice)
    e.step([mint(e, e.bob, tid, 2, app_fee=af)])
    assert e.art(app) - before == ART                                 # deploy + mint
    assert e.art(e.alice) - creator_before == 2 * ART - 2 * ART // 100  # the creator's share is unchanged
    # a classic token, a public mint and an order carry app fees too
    tok = e.alice.asset_tx(e.bc, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0, "supply": 10,
                                                  "mintable": False, "app_fee": af}, ART // 2)
    e.step([tok])


@pytest.mark.parametrize("af,why", [
    ({"to": "nope", "amount": 1}, "Invalid"), ({"to": None, "amount": 1}, "Invalid"),
    ({"amount": 1}, "Invalid"), ({"to": "X", "amount": 0}, "Invalid"),
    ({"to": "X", "amount": C.APP_FEE_MAX + 1}, "Invalid"),
])
def test_app_fee_values_are_checked(env, af, why):
    e = env
    af = {k: (e.carol.address if v == "X" else v) for k, v in af.items()}
    amt = af.get("amount", 0) if isinstance(af.get("amount"), int) and af["amount"] <= C.APP_FEE_MAX else 0
    msg = e.reject(e.alice.asset_tx(e.bc, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0,
                                                           "supply": 10, "mintable": False, "app_fee": af}, max(amt, 0)))
    assert why in msg, msg


def test_app_fee_only_on_listed_actions_and_amount_must_match(env):
    e = env
    tid = e.new_token(e.alice)
    af = {"to": e.carol.address, "amount": 100}
    bad = e.alice.asset_tx(e.bc, "token_transfer", {"asset": tid, "to": e.bob.address, "amount": 1, "app_fee": af}, 100)
    assert "Invalid" in e.reject(bad)
    short = e.alice.asset_tx(e.bc, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0, "supply": 10,
                                                    "mintable": False, "app_fee": af}, 50)
    assert "must burn exactly" in e.reject(short)


def test_app_fee_on_buy_order_keeps_the_escrow_right(env):
    e = env
    tid = e.new_token(e.alice)
    af = {"to": e.carol.address, "amount": 1000}
    before = e.art(e.carol)
    from artcoin.core import orderbook
    d = {"asset": tid, "side": "buy", "price": ART, "qty": 100, "expires": 0}
    want = orderbook.place_amount(e.bc, d)
    e.step([e.bob.asset_tx(e.bc, "order_place", {**d, "app_fee": af}, want + 1000)])
    assert e.art(e.carol) - before == 1000


def test_activation_height(env, monkeypatch):
    e = env
    monkeypatch.setattr(C, "FAIR_MINT_ACTIVATION_HEIGHT", e.bc.height + 5)
    monkeypatch.setattr(C, "APP_FEE_ACTIVATION_HEIGHT", e.bc.height + 5)
    msg = e.reject(e.alice.asset_tx(e.bc, "token_fair_create", fair(), 0))
    assert "not active before block" in msg
    af = {"to": e.carol.address, "amount": 100}
    msg = e.reject(e.alice.asset_tx(e.bc, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0,
                                                           "supply": 10, "mintable": False, "app_fee": af}, 100))
    assert "app_fee is not active" in msg


def test_app_fee_starts_with_artnames_and_opens_nothing_else(env, monkeypatch):
    """Mainnet order: ArtNames and app fees at 3,282, the assets and the fair mint at 52,500."""
    from artcoin.core import names as N
    e = env
    h = e.bc.height
    monkeypatch.setattr(C, "ARTNAMES_ACTIVATION_HEIGHT", h + 1)
    monkeypatch.setattr(C, "APP_FEE_ACTIVATION_HEIGHT", h + 2)
    for k in ("ASSETS_ACTIVATION_HEIGHT", "FAIR_MINT_ACTIVATION_HEIGHT"):
        monkeypatch.setattr(C, k, h + 100)
    af = {"to": e.carol.address, "amount": ART}
    price = N.yearly_price("market")
    def reg(): return e.alice.asset_tx(e.bc, "name_register", {"name": "market", "years": 1, "app_fee": af}, price + ART)
    assert f"app_fee is not active before block {h + 2}" in e.reject(reg())
    e.step([])
    before = e.art(e.carol)
    e.step([reg()])
    assert e.art(e.carol) - before == ART
    e.step([e.alice.asset_tx(e.bc, "name_renew", {"name": "market", "years": 1, "app_fee": af}, price + ART)])
    assert e.art(e.carol) - before == 2 * ART
    assert "not active before block" in e.reject(e.alice.asset_tx(
        e.bc, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0, "supply": 10, "mintable": False, "app_fee": af}, ART))
    assert "not active before block" in e.reject(e.alice.asset_tx(e.bc, "token_fair_create", {**fair(), "app_fee": af}, ART))


def test_the_mainnet_heights():
    import subprocess, sys
    out = subprocess.run([sys.executable, "-c", "from artcoin.core import constants as C; print(C.ARTNAMES_ACTIVATION_HEIGHT, "
                          "C.APP_FEE_ACTIVATION_HEIGHT, C.ARTNFT_TRANSFER_HEIGHT, C.ASSETS_ACTIVATION_HEIGHT, C.FAIR_MINT_ACTIVATION_HEIGHT)"],
                         capture_output=True, text=True, cwd=__file__.rsplit("/", 1)[0]).stdout.split()
    assert out == ["3282", "3282", "6562", "52500", "52500"]
