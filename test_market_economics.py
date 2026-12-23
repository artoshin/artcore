"""Properties of the pools, the order book and the vaults that must hold for any input: no round trip earns anything, the invariant of a
pool never falls, nothing is paid twice. (The differential fuzz, tools/gen_asset_fuzz_golden.py, checks the same rules against Rust.)"""
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import amm, constants as C, orderbook, vaults
from artcoin.core.assets import AssetState, check_invariants


class Tx:
    n = 0

    def __init__(self, sender, amount=0):
        Tx.n += 1
        self.sender, self.amount, self._h = sender, amount, f"{Tx.n:064x}"[::-1]

    def tx_hash(self):
        return self._h


class Chain:
    def __init__(self, dec=0):
        self.assets, self.art, self.height = AssetState(), {}, 10
        self.assets.put("tokens", "T", {"creator": "a", "name": "T", "symbol": "T", "decimals": dec, "supply": 2 * 10 ** 20,
                                        "max_supply": 2 * 10 ** 20, "mintable": False, "uri": "", "created": 1}, {})
        for w in "ab":
            self.assets.add_bal("T", w, 10 ** 20, {})

    def run(self, fn, who, d, amount=0, *height):
        ctx = {"assets": {}, "payouts": [], "pool_fees": 0}
        err = fn(self, Tx(who, amount), d, ctx, *height)
        if err is None:
            self.art[who] = self.art.get(who, 0) - amount
            for _, to, sat, _ in ctx["payouts"]:
                self.art[to] = self.art.get(to, 0) + sat
            self.art["fees"] = self.art.get("fees", 0) + ctx["pool_fees"]
            assert check_invariants(self.assets) == []
            assert sum(self.art.values()) + self.assets.custody_art() == 0      # every artoshi is somewhere
        return err


@pytest.mark.parametrize("seed", range(6))
def test_no_sequence_of_pool_actions_earns_a_trader_anything(seed):
    rnd = random.Random(seed)
    bc = Chain()
    t0, a0 = rnd.randrange(2_000, 10 ** 12), rnd.randrange(2_000, 10 ** 12)
    assert bc.run(amm.pool_create, "a", {"asset": "T", "token_amount": t0, "art": a0}, a0) is None
    lp0 = bc.assets.lp("T", "a")
    for _ in range(300):
        p = dict(bc.assets.get("pools", "T"))
        r, amt = rnd.random(), rnd.choice([1, 2, 999, rnd.randrange(1, 10 ** 12)])
        if r < .4:
            bc.run(amm.pool_swap, "b", {"asset": "T", "dir": "buy", "amount_in": amt, "min_out": 0}, amt)
        elif r < .75:
            bc.run(amm.pool_swap, "b", {"asset": "T", "dir": "sell", "amount_in": amt, "min_out": 0})
        elif r < .9:
            bc.run(amm.pool_add, "b", {"asset": "T", "token_amount": rnd.randrange(1, 10 ** 12), "art": amt, "min_lp": 0}, amt)
        else:
            bc.run(amm.pool_remove, "b", {"asset": "T", "lp": max(bc.assets.lp("T", "b") // rnd.randint(1, 4), 1), "min_token": 0, "min_art": 0})
        q = bc.assets.get("pools", "T")
        # value of a share never falls: k / lp^2 is what a share is worth in both sides together
        assert q["token"] * q["art"] * p["lp_total"] ** 2 >= p["token"] * p["art"] * q["lp_total"] ** 2
    if bc.assets.lp("T", "b"):
        assert bc.run(amm.pool_remove, "b", {"asset": "T", "lp": bc.assets.lp("T", "b"), "min_token": 0, "min_art": 0}) is None
    # b trades the pool back to its first price: he cannot be ahead in both (what he gained in one side he lost in the other)
    dt, da = bc.assets.bal("T", "b") - 10 ** 20, bc.art.get("b", 0)
    assert not (dt >= 0 and da > 0) and not (dt > 0 and da >= 0)
    assert bc.assets.lp("T", "a") == lp0


@pytest.mark.parametrize("dec", [0, 2, 18])
def test_the_order_book_never_pays_more_than_was_locked_or_beyond_a_limit(dec):
    rnd = random.Random(dec)
    bc, unit = Chain(dec), 10 ** dec
    for _ in range(400):
        who = rnd.choice("ab")
        if rnd.random() < .2 and bc.assets.t["orders"]:
            oid = rnd.choice(list(bc.assets.t["orders"]))
            bc.run(orderbook.order_cancel, bc.assets.t["orders"][oid]["owner"], {"order": oid})
            continue
        side = rnd.choice(("buy", "sell"))
        price, qty = rnd.randrange(C.MIN_FILL_QUOTE, 5 * C.MIN_FILL_QUOTE), rnd.randrange(1, 40) * unit // rnd.choice((1, 1, 3) if dec else (1,)) or 1
        d = {"asset": "T", "side": side, "price": price, "qty": qty, "tif": rnd.choice(orderbook.TIFS)}
        t0, a0 = bc.assets.bal("T", who), bc.art.get(who, 0)
        amount = orderbook.place_amount(bc, d)
        if bc.run(orderbook.order_place, who, d, amount, bc.height) is None and d["tif"] == "ioc":
            dt, da = bc.assets.bal("T", who) - t0, bc.art[who] - a0
            if side == "buy":
                assert 0 <= dt <= qty and 0 <= -da <= -(-dt * price // unit) + C.MAX_FILLS_PER_ORDER
            else:
                assert 0 <= -dt <= qty and da >= -dt * price // unit * (10_000 - C.ORDERBOOK_FEE_BPS) // 10_000 - C.MAX_FILLS_PER_ORDER


def test_a_lock_frees_its_amount_once_and_never_early():
    rnd = random.Random(3)
    for _ in range(300):
        s = rnd.randrange(50)
        e = s + rnd.randrange(60)
        lk = {"amount": rnd.randrange(1, 10 ** 15), "start": s, "end": e, "cliff": rnd.randint(s, e)}
        free = [vaults.vested(lk, h) for h in range(130)]
        assert free == sorted(free) and free[-1] == lk["amount"] and all(f == 0 for h, f in enumerate(free) if h < lk["cliff"])
        assert all(f * (e - s) <= lk["amount"] * (h - s) for h, f in enumerate(free) if s <= h < e)
