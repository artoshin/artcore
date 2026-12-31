"""ArtCoin -- native order book exchange: limit orders for token / ART markets (docs/21-assets.md, section 7).

Every market is "token against ART". `price` is artoshi per ONE WHOLE token (10^decimals smallest units); `qty` is in
the token's smallest units. All arithmetic is integer.

    quote(x, p) = x * p / 10^decimals        (the ART value of x units at price p)

Escrow: a sell order moves its tokens into custody ("custody:<order id>"); a buy order puts its ART into custody
(meta.custody_art, order.locked_art). The buy order's transaction carries the lock:
    amount = ceil(qty * price / 10^decimals) + MAX_FILLS_PER_ORDER
(the extra MAX_FILLS_PER_ORDER artoshi pay for rounding up on at most that many fills; the unused part is refunded).

Matching (inside the transaction that places the order, in block order, fully deterministic):
  * the book is walked in price-time priority: best price first, then the older order (lower `seq`);
  * a fill happens at the RESTING (maker) order's price; the taker never pays more / receives less than its limit;
  * rounding favours the maker: a buying taker pays ceil(x*p/D), a selling taker receives floor(x*p/D);
  * the seller pays the protocol fee: fee = quote * ORDERBOOK_FEE_BPS // 10_000 (validator pool), seller gets the rest;
  * a fill must be worth at least MIN_FILL_QUOTE artoshi unless it finishes the resting order (dust control);
  * at most MAX_FILLS_PER_ORDER fills per transaction;
  * matching stops at a dust fill or at the fill limit; what is left of a GTC order then cannot rest (it would cross
    the book) and is refunded exactly like an IOC remainder;
  * an order that would trade against the sender's own resting order is rejected (cancel it first).
Expired orders (expires > 0 and height >= expires) are ignored by matching and stay until their owner cancels them.

Time-in-force (`tif`): "gtc" (default) rests the unfilled part, "ioc" refunds it, "post_only" rests like "gtc" but is
rejected when it would trade at all (it can only ever be a maker).
"""
from typing import Optional

from . import constants as C
from .assets import (check_keys, is_int, ceil_div, custody_holder, next_id, pay, pool_fee)

SIDES = ("buy", "sell")
TIFS = ("gtc", "ioc", "post_only")


def _parse(bc, d) -> Optional[tuple]:
    """(token record, side, price, qty, expires, tif) of a well-formed order memo, else None."""
    if not isinstance(d, dict) or not check_keys(d, ("asset", "side", "price", "qty"), ("expires", "tif")):
        return None
    tok = bc.assets.get("tokens", d["asset"]) if isinstance(d["asset"], str) else None
    price, qty = d["price"], d["qty"]
    if tok is None or d["side"] not in SIDES or d.get("tif", "gtc") not in TIFS:
        return None
    if not is_int(price) or not (1 <= price <= C.MAX_PRICE) or not is_int(qty) or not (1 <= qty <= C.MAX_TOKEN_SUPPLY):
        return None
    if not is_int(d.get("expires", 0)):
        return None
    return tok, d["side"], price, qty, d.get("expires", 0), d.get("tif", "gtc")


def place_amount(bc, d) -> Optional[int]:
    p = _parse(bc, d)
    if p is None:
        return None
    tok, side, price, qty, _, _ = p
    if side == "sell":
        return 0
    return ceil_div(qty * price, 10 ** tok["decimals"]) + C.MAX_FILLS_PER_ORDER


def _quote(x: int, price: int, unit: int, round_up: bool) -> int:
    return ceil_div(x * price, unit) if round_up else (x * price) // unit


def _book(st, asset: str, side: str, taker_price: int, taker_side: str, block_index: int) -> list:
    """Resting orders of `side` for `asset` that cross a taker at `taker_price`, best first."""
    out = []
    for oid, o in st.t["orders"].items():
        if o["asset"] != asset or o["side"] != side:
            continue
        if o["expires"] and block_index >= o["expires"]:
            continue
        if taker_side == "buy" and o["price"] > taker_price:
            continue
        if taker_side == "sell" and o["price"] < taker_price:
            continue
        out.append((oid, o))
    if taker_side == "buy":
        out.sort(key=lambda e: (e[1]["price"], e[1]["seq"]))
    else:
        out.sort(key=lambda e: (-e[1]["price"], e[1]["seq"]))
    return out


def order_place(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    p = _parse(bc, d)
    if p is None:
        return "Invalid order_place payload"
    tok, side, price, qty, expires, tif = p
    asset, unit = d["asset"], 10 ** tok["decimals"]
    if not (expires == 0 or block_index < expires <= block_index + C.MAX_LISTING_BLOCKS):
        return "Invalid expiry height"
    if ceil_div(qty * price, unit) < C.MIN_FILL_QUOTE:
        return "Order value is below the minimum"
    if sum(1 for o in st.t["orders"].values() if o["owner"] == tx.sender) >= C.MAX_ORDERS_PER_ADDRESS:
        return "Too many open orders for this address"
    oid = next_id(tx)
    if oid in st.t["orders"]:
        return "Order id collision"
    if side == "sell" and st.bal(asset, tx.sender) < qty:
        return "Insufficient token balance"

    # ---- plan the fills without touching the state (so every rejection happens before any change)
    opp = "sell" if side == "buy" else "buy"
    crossing = _book(st, asset, opp, price, side, block_index)
    if tif == "post_only" and crossing:
        return "Post-only order would trade"
    plan, rem, stopped_early = [], qty, False
    for moid, mo in crossing:
        if rem == 0:
            break
        if mo["owner"] == tx.sender:
            return "Order would trade against your own order"
        if len(plan) >= C.MAX_FILLS_PER_ORDER:
            stopped_early = True
            break
        x = min(rem, mo["rem"])
        quote = _quote(x, mo["price"], unit, round_up=(side == "buy"))
        if quote < 1 or (quote < C.MIN_FILL_QUOTE and x != mo["rem"]):
            stopped_early = True
            break
        plan.append((moid, x, quote))
        rem -= x
    spent = sum(q for _, _, q in plan)

    # ---- escrow
    if side == "sell":
        st.add_bal(asset, tx.sender, -qty, u)
        st.add_bal(asset, custody_holder(oid), qty, u)
        locked = 0
    else:
        locked = place_amount(bc, d)               # tx.amount minus any app fee
        st.add_meta("custody_art", locked, u)

    # ---- execute the fills
    for moid, x, quote in plan:
        mo = dict(st.get("orders", moid))
        fee = quote * C.ORDERBOOK_FEE_BPS // 10_000
        pool_fee(ctx, fee)
        if side == "buy":                           # taker buys from resting seller `mo`
            st.add_bal(asset, custody_holder(moid), -x, u)
            st.add_bal(asset, tx.sender, x, u)
            pay(ctx, tx, mo["owner"], quote - fee)
            locked -= quote
        else:                                       # taker sells to resting buyer `mo`
            st.add_bal(asset, custody_holder(oid), -x, u)
            st.add_bal(asset, mo["owner"], x, u)
            pay(ctx, tx, tx.sender, quote - fee)
            mo["locked_art"] -= quote
        st.add_meta("custody_art", -quote, u)
        mo["rem"] -= x
        if mo["rem"] == 0:
            if mo["side"] == "buy" and mo["locked_art"]:        # refund the rounding dust of a finished buy order
                pay(ctx, tx, mo["owner"], mo["locked_art"])
                st.add_meta("custody_art", -mo["locked_art"], u)
            st.drop("orders", moid, u)
        else:
            st.put("orders", moid, mo, u)

    # ---- what is left of the taker order
    rests = rem > 0 and tif in ("gtc", "post_only") and not stopped_early
    if rests:
        if side == "buy":
            needed = ceil_div(rem * price, unit)
            assert locked >= needed, "buy order lock too small (a rounding bug)"
            if locked > needed:
                pay(ctx, tx, tx.sender, locked - needed)
                st.add_meta("custody_art", needed - locked, u)
                locked = needed
        st.add_meta("order_seq", 1, u)
        st.put("orders", oid, {"owner": tx.sender, "asset": asset, "side": side, "price": price, "rem": rem,
                               "locked_art": locked if side == "buy" else 0, "expires": expires,
                               "seq": st.meta("order_seq")}, u)
    else:
        if side == "sell" and rem:
            st.add_bal(asset, custody_holder(oid), -rem, u)
            st.add_bal(asset, tx.sender, rem, u)
        if side == "buy" and locked:
            pay(ctx, tx, tx.sender, locked)
            st.add_meta("custody_art", -locked, u)
    return None


def order_cancel(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("order",)):
        return "Invalid order_cancel payload"
    oid = d["order"]
    o = st.get("orders", oid) if isinstance(oid, str) else None
    if o is None:
        return "Order not found"
    if o["owner"] != tx.sender:
        return "Not your order"
    if o["side"] == "sell":
        st.add_bal(o["asset"], custody_holder(oid), -o["rem"], u)
        st.add_bal(o["asset"], o["owner"], o["rem"], u)
    elif o["locked_art"]:
        pay(ctx, tx, o["owner"], o["locked_art"])
        st.add_meta("custody_art", -o["locked_art"], u)
    st.drop("orders", oid, u)
    return None
