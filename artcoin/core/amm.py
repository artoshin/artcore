"""ArtCoin -- native AMM: constant-product pools of token / ART (docs/21-assets.md, section 8).

One pool per token. The pool holds `token` units and `art` artoshi (the ART side is part of meta.custody_art) and
issues LP shares (`lp_total`; the holders' shares are in the `lp` table).

    swap:   out = in_eff * R_out // (R_in * 10_000 + in_eff)        with in_eff = in * (10_000 - AMM_FEE_BPS)
            (the whole input, fee included, joins the reserves, so k = R_token * R_art never decreases)
    first deposit:   shares = isqrt(token_amount * art_amount); AMM_MINIMUM_LIQUIDITY of them are locked forever
    add liquidity:   shares = min(token_amount * L // R_token, art * L // R_art); the pool takes
                     ceil(shares * R / L) of each side, the unused ART is refunded and unused tokens stay with the sender
    remove:          token_out = shares * R_token // L,  art_out = shares * R_art // L   (round down: the pool never loses)

The swap fee stays in the pool, i.e. it belongs to the liquidity providers (it is not a protocol fee).
Everything is integer arithmetic (Python ints / Rust u128 with checked math); there are no floats anywhere.
"""
from math import isqrt
from typing import Optional

from . import constants as C
from .assets import check_keys, is_int, ceil_div, pay

_BIG = C.MAX_TOKEN_SUPPLY * 10      # sanity bound for caller-supplied amounts


def _amt(v) -> bool:
    return is_int(v) and 0 < v <= _BIG


def art_in(bc, d) -> Optional[int]:
    """ART carried by pool_create / pool_add (declared in the memo as `art`)."""
    if not isinstance(d, dict) or not _amt(d.get("art")) or d["art"] > C.MAX_SUPPLY:
        return None
    return d["art"]


def swap_amount(bc, d) -> Optional[int]:
    if not isinstance(d, dict) or not _amt(d.get("amount_in")):
        return None
    if d.get("dir") == "buy":
        return d["amount_in"] if d["amount_in"] <= C.MAX_SUPPLY else None
    return 0 if d.get("dir") == "sell" else None


def pool_create(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("asset", "token_amount", "art")):
        return "Invalid pool_create payload"
    asset = d["asset"]
    if not isinstance(asset, str) or st.get("tokens", asset) is None:
        return "Token not found"
    if asset in st.t["pools"]:
        return "A pool for this token already exists"
    f = st.get("fair", asset)
    if f is not None and f["pool_tokens"] and not f["done"]:
        return "This token's pool opens when its fair mint ends"
    tokens, art = d["token_amount"], d["art"]
    if not _amt(tokens):
        return "Invalid token_amount"
    if st.bal(asset, tx.sender) < tokens:
        return "Insufficient token balance"
    shares = isqrt(tokens * art)
    if shares <= C.AMM_MINIMUM_LIQUIDITY:
        return "Initial liquidity is too small"
    st.add_bal(asset, tx.sender, -tokens, u)
    st.put("pools", asset, {"token": tokens, "art": art, "lp_total": shares}, u)
    st.add_lp(asset, tx.sender, shares - C.AMM_MINIMUM_LIQUIDITY, u)
    st.add_meta("custody_art", art, u)
    return None


def pool_add(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("asset", "token_amount", "art", "min_lp")):
        return "Invalid pool_add payload"
    asset = d["asset"]
    pool = st.get("pools", asset) if isinstance(asset, str) else None
    if pool is None:
        return "Pool not found"
    tokens, art, min_lp = d["token_amount"], d["art"], d["min_lp"]
    if not _amt(tokens) or not is_int(min_lp) or min_lp < 0:
        return "Invalid amounts"
    shares = min(tokens * pool["lp_total"] // pool["token"], art * pool["lp_total"] // pool["art"])
    if shares <= 0 or shares < min_lp:
        return "Liquidity below the minimum shares requested"
    used_tokens = ceil_div(shares * pool["token"], pool["lp_total"])
    used_art = ceil_div(shares * pool["art"], pool["lp_total"])
    if st.bal(asset, tx.sender) < used_tokens:
        return "Insufficient token balance"
    st.add_bal(asset, tx.sender, -used_tokens, u)
    pool = dict(pool)
    pool["token"] += used_tokens
    pool["art"] += used_art
    pool["lp_total"] += shares
    st.put("pools", asset, pool, u)
    st.add_lp(asset, tx.sender, shares, u)
    st.add_meta("custody_art", used_art, u)
    pay(ctx, tx, tx.sender, art - used_art)                 # refund the ART that was not needed
    return None


def pool_remove(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("asset", "lp", "min_token", "min_art")):
        return "Invalid pool_remove payload"
    asset = d["asset"]
    pool = st.get("pools", asset) if isinstance(asset, str) else None
    if pool is None:
        return "Pool not found"
    lp, min_t, min_a = d["lp"], d["min_token"], d["min_art"]
    if not _amt(lp) or not is_int(min_t) or min_t < 0 or not is_int(min_a) or min_a < 0:
        return "Invalid amounts"
    if st.lp(asset, tx.sender) < lp:
        return "Insufficient LP shares"
    out_t = lp * pool["token"] // pool["lp_total"]
    out_a = lp * pool["art"] // pool["lp_total"]
    if out_t < min_t or out_a < min_a or (out_t == 0 and out_a == 0):
        return "Withdrawal below the minimum requested"
    st.add_lp(asset, tx.sender, -lp, u)
    pool = dict(pool)
    pool["token"] -= out_t
    pool["art"] -= out_a
    pool["lp_total"] -= lp
    st.put("pools", asset, pool, u)
    if out_t:
        st.add_bal(asset, tx.sender, out_t, u)
    st.add_meta("custody_art", -out_a, u)
    pay(ctx, tx, tx.sender, out_a)
    return None


def pool_swap(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("asset", "dir", "amount_in", "min_out")):
        return "Invalid pool_swap payload"
    asset = d["asset"]
    pool = st.get("pools", asset) if isinstance(asset, str) else None
    if pool is None:
        return "Pool not found"
    amount_in, min_out = d["amount_in"], d["min_out"]
    if not is_int(min_out) or min_out < 0:
        return "Invalid min_out"
    eff = amount_in * (10_000 - C.AMM_FEE_BPS)
    pool = dict(pool)
    if d["dir"] == "buy":                                    # ART in, tokens out
        out = eff * pool["token"] // (pool["art"] * 10_000 + eff)
        if out < max(min_out, 1) or out >= pool["token"]:
            return "Swap output is below the minimum requested"
        pool["art"] += amount_in
        pool["token"] -= out
        st.put("pools", asset, pool, u)
        st.add_bal(asset, tx.sender, out, u)
        st.add_meta("custody_art", amount_in, u)
    else:                                                    # tokens in, ART out
        if st.bal(asset, tx.sender) < amount_in:
            return "Insufficient token balance"
        out = eff * pool["art"] // (pool["token"] * 10_000 + eff)
        if out < max(min_out, 1) or out >= pool["art"]:
            return "Swap output is below the minimum requested"
        pool["token"] += amount_in
        pool["art"] -= out
        st.put("pools", asset, pool, u)
        st.add_bal(asset, tx.sender, -amount_in, u)
        st.add_meta("custody_art", -out, u)
        pay(ctx, tx, tx.sender, out)
    return None
