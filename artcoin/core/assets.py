"""ArtCoin -- native assets: fungible tokens, NFT collections and the shared asset ledger.

There is no virtual machine and no user code. A "token contract" or an "NFT contract" is a signed on-chain
action (`token_create`, `collection_create`, ...) that the block state transition applies identically on every
node. See docs/21-assets.md for the full specification and the design decisions.

Everything here is integer arithmetic (artoshi for ART, smallest units for tokens). There are no floats, no wall
clock and no randomness, so the Python reference and the Rust core reach byte-identical state.

State (class AssetState) is a set of flat tables, every value a JSON primitive or a small dict of primitives:

    tokens       token id            -> {creator, name, symbol, decimals, supply, max_supply, mintable, uri, created}
    pmints       "collection:holder" -> items that address took through public_mint (only while a collection had a sale)
    bal          "token:holder"      -> int (zero balances are removed)
    collections  collection id       -> {creator, name, symbol, max_supply, minted, royalty_bps, mintable, base_uri, created}
    items        "collection:n"      -> {owner, uri, sha256}
    listings     listing id          -> fixed-price sale of an item or a lot of tokens   (market.py)
    auctions     auction id          -> English auction of an item                       (market.py)
    orders       order id            -> resting limit order of the token/ART book        (orderbook.py)
    pools        token id            -> constant-product pool {token, art, lp_total}      (amm.py)
    lp           "token:holder"      -> int LP shares
    names        name                -> {owner, expires, created}  (ArtNames, rules v8: names.py)
    primary      address             -> name it shows as
    msigs / mprops / locks / htlcs   vaults (rules v9: vaults.py)
    fair         token id            -> fair mint of that token (token_fair_create): lot size, lots, price, limits,
                                        pool reserve, ART held for the pool, premine lock, progress   (section 2b)
    fmints       "token:holder"      -> lots that address took through token_fair_mint
    meta         {order_seq, custody_art}

Custody: an item or token lot that is locked by a listing / auction / order is moved to the pseudo-holder
"custody:<record id>" (not a valid address, so nobody can sign for it). ART that a record holds (an auction bid,
the quote locked by a buy order, the ART side of a pool) is counted in meta.custody_art and is NOT part of the
UTXO set any more; the supply cap and the audit tools count UTXO supply + custody_art.

Money flow of an action (the supply invariant):
    tx.amount is taken from the sender by the UTXO layer (exactly like every other action) and then either
    BURNED (nothing is burned any more: creating a token / collection / item costs only the normal transaction fee,
    its `amount` is 0), or PAID OUT to other addresses in the same block (`ctx["payouts"]`, new outputs),
    or HELD in custody (`meta.custody_art`).  Payouts never exceed what the transaction or its custody record
    brought in, so  UTXO supply + custody_art  only changes by coinbase rewards and `claim` mints.
Protocol fees (`ctx["pool_fees"]`) go to the validator pool of the block (burned if no validator is active).

Undo: every mutation goes through put()/drop(), which remember the first prior value of each touched key in
ctx["assets"]; AssetState.rollback() restores them (the same key-level copy-on-write idea as the NFT undo).
"""
import copy
from math import isqrt
import hashlib
import re
from typing import Optional

from . import constants as C

CUSTODY_PREFIX = "custody:"
MISSING = object()
TABLES = ("tokens", "bal", "collections", "items", "listings", "auctions", "orders", "pools", "lp", "meta", "shield", "spool",
          "pmints", "names", "primary", "msigs", "mprops", "locks", "htlcs", "fair", "fmints")

# Words that nobody may use as a token / collection symbol or name (compared after fold()).
RESERVED = frozenset({
    "ART", "ARTCOIN", "ARTOSHI", "OFFICIAL", "ADMIN", "SUPPORT", "VALIDATOR", "TREASURY",
    "BTC", "ETH", "USDT", "USDC", "USD", "EUR", "BNB", "SOL", "XRP", "ADA", "DOGE", "TON", "TRX", "DAI",
    "WBTC", "WETH",
})

# Cyrillic letters that look like Latin ones. Folding them makes an "ART" written with a Cyrillic A collide with "ART".
_CONFUSABLE = {
    "\u0410": "A", "\u0412": "B", "\u0415": "E", "\u041a": "K", "\u041c": "M", "\u041d": "H", "\u041e": "O",
    "\u0420": "P", "\u0421": "C", "\u0422": "T", "\u0425": "X", "\u0423": "Y", "\u0406": "I", "\u0408": "J",
    "\u0405": "S",
    "\u0430": "A", "\u0432": "B", "\u0435": "E", "\u043a": "K", "\u043c": "M", "\u043d": "H", "\u043e": "O",
    "\u0440": "P", "\u0441": "C", "\u0442": "T", "\u0445": "X", "\u0443": "Y", "\u0456": "I", "\u0458": "J",
    "\u0455": "S",
}


def custody_holder(record_id: str) -> str:
    return CUSTODY_PREFIX + record_id


def is_custody(holder: str) -> bool:
    return holder.startswith(CUSTODY_PREFIX)


# -- the ledger -------------------------------------------------------------------------------------------

class AssetState:
    def __init__(self):
        self.t = {name: {} for name in TABLES}
        self.t["meta"] = {"order_seq": 0, "custody_art": 0}

    # -- generic access
    def get(self, table: str, key: str, default=None):
        return self.t[table].get(key, default)

    def put(self, table: str, key: str, value, undo: dict) -> None:
        tk = (table, key)
        if tk not in undo:
            prior = self.t[table].get(key, MISSING)
            undo[tk] = prior if prior is MISSING else copy.deepcopy(prior)
        self.t[table][key] = copy.deepcopy(value)

    def drop(self, table: str, key: str, undo: dict) -> None:
        tk = (table, key)
        if tk not in undo:
            prior = self.t[table].get(key, MISSING)
            undo[tk] = prior if prior is MISSING else copy.deepcopy(prior)
        self.t[table].pop(key, None)

    def rollback(self, undo: dict) -> None:
        for (table, key), prior in undo.items():
            if prior is MISSING:
                self.t[table].pop(key, None)
            else:
                self.t[table][key] = prior
        undo.clear()

    # -- balances (tokens and LP shares)
    def bal(self, asset: str, holder: str) -> int:
        return self.t["bal"].get(f"{asset}:{holder}", 0)

    def add_bal(self, asset: str, holder: str, delta: int, undo: dict) -> None:
        key = f"{asset}:{holder}"
        new = self.t["bal"].get(key, 0) + delta
        assert new >= 0, "negative token balance (a validation bug)"
        if new == 0:
            self.drop("bal", key, undo)
        else:
            self.put("bal", key, new, undo)

    def lp(self, asset: str, holder: str) -> int:
        return self.t["lp"].get(f"{asset}:{holder}", 0)

    def add_lp(self, asset: str, holder: str, delta: int, undo: dict) -> None:
        key = f"{asset}:{holder}"
        new = self.t["lp"].get(key, 0) + delta
        assert new >= 0, "negative LP balance (a validation bug)"
        if new == 0:
            self.drop("lp", key, undo)
        else:
            self.put("lp", key, new, undo)

    # -- meta counters
    def meta(self, name: str) -> int:
        return self.t["meta"][name]

    def add_meta(self, name: str, delta: int, undo: dict) -> None:
        new = self.t["meta"][name] + delta
        assert new >= 0, "negative meta counter (a validation bug)"
        self.put("meta", name, new, undo)

    def custody_art(self) -> int:
        return self.t["meta"]["custody_art"]

    # -- (de)serialisation: the consensus view is exactly the table contents
    def view(self) -> dict:
        v = copy.deepcopy(self.t)
        for name in ("shield", "spool", "pmints", "names", "primary", "msigs", "mprops", "locks", "htlcs", "fair", "fmints"):   # keeps the state hash of a chain that never used them unchanged
            if not v[name]:
                del v[name]
        return v

    to_dict = view

    @classmethod
    def from_dict(cls, d: dict) -> "AssetState":
        st = cls()
        for name in TABLES:
            if name in d:
                st.t[name] = copy.deepcopy(d[name])
        st.t["meta"].setdefault("order_seq", 0)
        st.t["meta"].setdefault("custody_art", 0)
        return st

    def counts(self) -> dict:
        return {name: len(self.t[name]) for name in TABLES if name != "meta"}


def new_undo_log() -> dict:
    return {}


def check_invariants(st: AssetState) -> list:
    """Conservation checks used by the tests and the audit tools. Returns a list of problems (empty = consistent)."""
    errs = []
    t = st.t
    for tid, tok in t["tokens"].items():
        held = sum(v for k, v in t["bal"].items() if k.startswith(tid + ":"))
        held += t["pools"].get(tid, {}).get("token", 0)
        if held != tok["supply"]:
            errs.append(f"token {tid}: supply {tok['supply']} != held {held}")
        if tok["supply"] > tok["max_supply"]:
            errs.append(f"token {tid}: supply above max_supply")
    for k in t["bal"]:
        if k.split(":", 1)[0] not in t["tokens"]:
            errs.append(f"balance of unknown token: {k}")
    for k, v in t["bal"].items():
        if not isinstance(v, int) or v <= 0:
            errs.append(f"non-positive balance stored: {k}={v}")
    art = sum(a["bid"] for a in t["auctions"].values())
    art += sum(o["locked_art"] for o in t["orders"].values())
    art += sum(p["art"] for p in t["pools"].values())
    from . import shield, spool
    art += shield.custody_total(t["shield"]) + spool.custody_total(t["spool"])
    from . import vaults
    art += vaults.custody_art(t)
    art += sum(f["pool_art"] for f in t["fair"].values())
    for tid, f in t["fair"].items():
        want = f["locked"] + (0 if f["done"] else f["pool_tokens"])
        if t["bal"].get(f"{tid}:{custody_holder(tid)}", 0) != want:
            errs.append(f"fair {tid}: custody holds {t['bal'].get(f'{tid}:{custody_holder(tid)}', 0)} != {want}")
        if tid not in t["tokens"]:
            errs.append(f"fair {tid}: unknown token")
    errs += shield.check_invariants(t["shield"]) + spool.check_invariants(t["spool"])
    if art != t["meta"]["custody_art"]:
        errs.append(f"custody_art {t['meta']['custody_art']} != recomputed {art}")
    for key, it in t["items"].items():
        col, _, n = key.partition(":")
        c = t["collections"].get(col)
        if c is None:
            errs.append(f"item {key}: unknown collection")
        elif not (1 <= int(n) <= c["minted"]):
            errs.append(f"item {key}: token id outside 1..minted")
        if is_custody(it["owner"]):
            rid = it["owner"][len(CUSTODY_PREFIX):]
            if rid not in t["listings"] and rid not in t["auctions"]:
                errs.append(f"item {key}: custody record {rid} does not exist")
    for n, rec in t["names"].items():
        if is_custody(rec["owner"]):
            rid = rec["owner"][len(CUSTODY_PREFIX):]
            if t["listings"].get(rid, {}).get("name") != n and t["auctions"].get(rid, {}).get("name") != n:
                errs.append(f"name {n}: custody record {rid} does not hold it")
    for lid, li in t["listings"].items():
        if li["kind"] == "name":
            if t["names"].get(li["name"], {}).get("owner") != custody_holder(lid):
                errs.append(f"listing {lid}: name is not in its custody")
            continue
        if li["kind"] == "artnft":
            continue                     # the ArtNFT lives in the NFT store (see check_artnft_custody)
        if li["kind"] == "item":
            if t["items"].get(f"{li['collection']}:{li['token']}", {}).get("owner") != custody_holder(lid):
                errs.append(f"listing {lid}: item is not in its custody")
        elif t["bal"].get(f"{li['asset']}:{custody_holder(lid)}", 0) != li["qty"]:
            errs.append(f"listing {lid}: token lot is not in its custody")
    for aid, au in t["auctions"].items():
        if "name" in au:
            if t["names"].get(au["name"], {}).get("owner") != custody_holder(aid):
                errs.append(f"auction {aid}: name is not in its custody")
            continue
        if "nft" in au:
            continue
        if t["items"].get(f"{au['collection']}:{au['token']}", {}).get("owner") != custody_holder(aid):
            errs.append(f"auction {aid}: item is not in its custody")
    for oid, o in t["orders"].items():
        if o["side"] == "sell" and t["bal"].get(f"{o['asset']}:{custody_holder(oid)}", 0) != o["rem"]:
            errs.append(f"order {oid}: sell escrow != remaining quantity")
    for tid, p in t["pools"].items():
        held = sum(v for k, v in t["lp"].items() if k.startswith(tid + ":"))
        if held + C.AMM_MINIMUM_LIQUIDITY != p["lp_total"]:
            errs.append(f"pool {tid}: LP shares {held}+min != lp_total {p['lp_total']}")
    return errs


# -- validation helpers (shared with market.py / orderbook.py / amm.py) ------------------------------------

def is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def check_keys(d: dict, required: tuple, optional: tuple = ()) -> bool:
    """The memo must contain every required key and nothing outside required + optional."""
    keys = set(d)
    return set(required) <= keys <= set(required) | set(optional)


def valid_name(s) -> bool:
    if not isinstance(s, str) or not (1 <= len(s) <= C.NAME_MAX):
        return False
    if s != s.strip(" ") or "  " in s:
        return False
    return all(0x20 <= ord(c) <= 0x7E or 0x0400 <= ord(c) <= 0x04FF for c in s)


def valid_symbol(s) -> bool:
    return (isinstance(s, str) and 1 <= len(s) <= C.SYMBOL_MAX
            and all("A" <= c <= "Z" or "0" <= c <= "9" for c in s))


def valid_uri(s) -> bool:
    if not isinstance(s, str) or len(s) > C.URI_MAX:
        return False
    for prefix in ("ipfs://", "ar://", "https://"):
        if s.startswith(prefix) and len(s) > len(prefix):
            return all(0x21 <= ord(c) <= 0x7E for c in s)
    return False


def valid_sha256(s) -> bool:
    return isinstance(s, str) and len(s) == 64 and all(c in "0123456789abcdef" for c in s)


def fold(s: str) -> str:
    """Case-, space- and look-alike-insensitive form used to reject impersonation of reserved names."""
    out = []
    for c in s:
        if c == " ":
            continue
        o = ord(c)
        if 0x61 <= o <= 0x7A:
            c = chr(o - 32)
        out.append(_CONFUSABLE.get(c, c))
    return "".join(out)


def reserved_problem(name: str, symbol: str) -> Optional[str]:
    if fold(symbol) in RESERVED or fold(name) in RESERVED:
        return "Name or symbol is reserved"
    return None


def valid_holder_address(addr) -> bool:
    from .security import is_valid_address
    return isinstance(addr, str) and is_valid_address(addr)


def ceil_div(a: int, b: int) -> int:
    return -(-a // b)


def pay(ctx: dict, tx, addr: str, sat: int, delayed: bool = False) -> None:
    """Queue a payout of `sat` artoshi to `addr` (a new output created after the block's transactions).
    `delayed`: the money leaves a shield / staking pool (unshield) and cannot be spent for C.UNSHIELD_DELAY blocks (lock kind 2)."""
    if sat > 0:
        key = hashlib.sha256(f"payout:{tx.tx_hash()}:{len(ctx['payouts'])}".encode()).hexdigest()
        ctx["payouts"].append((key, addr, int(sat), 2 if delayed else 0))


def pool_fee(ctx: dict, sat: int) -> None:
    ctx["pool_fees"] += int(sat)


def next_id(tx) -> str:
    return tx.tx_hash()[:16]


# Records whose id is also a custody account ("custody:<id>") or a token / collection id, and the actions that make one.
ID_TABLES = ("tokens", "collections", "listings", "auctions", "orders", "msigs", "mprops", "locks", "htlcs")
ID_ACTIONS = frozenset({"token_create", "token_fair_create", "collection_create", "listing_create", "auction_create", "order_place",
                        "msig_create", "msig_propose", "lock_create", "htlc_create"})


def id_in_use(st, rid: str) -> bool:
    """Rules v16: one id, one record, in ALL tables. An id is 64 bits of the transaction hash, so two transactions of one's own with the
    same id cost about 2^32 hashes. Every table looked only at itself: a multisig with the id of a fair mint shared its custody
    account, and its owner could pay himself the locked premine and the pool reserve."""
    return any(rid in st.t[name] for name in ID_TABLES)


def count_where(table: dict, field: str, value) -> int:
    return sum(1 for r in table.values() if r.get(field) == value)


# -- token actions ------------------------------------------------------------------------------------------

def _token(st: AssetState, asset):
    return st.get("tokens", asset) if isinstance(asset, str) else None


def _create_token(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("name", "symbol", "decimals", "supply", "mintable"), ("max_supply", "uri")):
        return "Invalid token_create payload"
    name, symbol, dec, supply = d["name"], d["symbol"], d["decimals"], d["supply"]
    if not valid_name(name):
        return "Invalid token name"
    if not valid_symbol(symbol):
        return "Invalid token symbol (1-8 characters A-Z, 0-9)"
    bad = reserved_problem(name, symbol)
    if bad:
        return bad
    if not is_int(dec) or not (0 <= dec <= C.MAX_TOKEN_DECIMALS):
        return "Invalid decimals"
    if not isinstance(d["mintable"], bool):
        return "mintable must be true or false"
    if not is_int(supply) or not (0 <= supply <= C.MAX_TOKEN_SUPPLY):
        return "Invalid supply"
    max_supply = d.get("max_supply", supply if not d["mintable"] else C.MAX_TOKEN_SUPPLY)
    if not is_int(max_supply) or not (supply <= max_supply <= C.MAX_TOKEN_SUPPLY):
        return "Invalid max_supply"
    if not d["mintable"] and max_supply != supply:
        return "A token that is not mintable must have max_supply equal to supply"
    if not d["mintable"] and supply == 0:
        return "A token that is not mintable needs a positive supply"
    uri = d.get("uri", "")
    if uri != "" and not valid_uri(uri):
        return "Invalid uri"
    if count_where(st.t["tokens"], "creator", tx.sender) >= C.MAX_TOKENS_PER_CREATOR:
        return "Token limit per creator reached"
    tid = next_id(tx)
    if tid in st.t["tokens"]:
        return "Token id collision"
    st.put("tokens", tid, {"creator": tx.sender, "name": name, "symbol": symbol, "decimals": dec,
                           "supply": supply, "max_supply": max_supply, "mintable": d["mintable"],
                           "uri": uri, "created": bc.height + 1}, ctx["assets"])
    if supply:
        st.add_bal(tid, tx.sender, supply, ctx["assets"])
    return None


def _token_transfer(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("asset", "to", "amount")):
        return "Invalid token_transfer payload"
    if _token(st, d["asset"]) is None:
        return "Token not found"
    to, amt = d["to"], d["amount"]
    if not valid_holder_address(to) or to == tx.sender:
        return "Invalid token recipient"
    if not is_int(amt) or amt <= 0:
        return "Invalid amount"
    if st.bal(d["asset"], tx.sender) < amt:
        return "Insufficient token balance"
    st.add_bal(d["asset"], tx.sender, -amt, ctx["assets"])
    st.add_bal(d["asset"], to, amt, ctx["assets"])
    return None


def _token_mint(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("asset", "to", "amount")):
        return "Invalid token_mint payload"
    tok = _token(st, d["asset"])
    if tok is None:
        return "Token not found"
    if tok["creator"] != tx.sender:
        return "Only the creator can mint"
    if not tok["mintable"]:
        return "Token is not mintable"
    to, amt = d["to"], d["amount"]
    if not valid_holder_address(to):
        return "Invalid token recipient"
    if not is_int(amt) or amt <= 0 or tok["supply"] + amt > tok["max_supply"]:
        return "Invalid amount (above max_supply or not positive)"
    tok = dict(tok)
    tok["supply"] += amt
    st.put("tokens", d["asset"], tok, ctx["assets"])
    st.add_bal(d["asset"], to, amt, ctx["assets"])
    return None


def _token_burn(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("asset", "amount")):
        return "Invalid token_burn payload"
    tok = _token(st, d["asset"])
    if tok is None:
        return "Token not found"
    amt = d["amount"]
    if not is_int(amt) or amt <= 0 or st.bal(d["asset"], tx.sender) < amt:
        return "Invalid amount or insufficient token balance"
    tok = dict(tok)
    tok["supply"] -= amt
    if not tok["mintable"]:
        tok["max_supply"] -= amt                   # a fixed-supply token stays fixed (max_supply == supply; a token
                                                   # in a fair mint keeps its unminted lots)
    st.put("tokens", d["asset"], tok, ctx["assets"])
    st.add_bal(d["asset"], tx.sender, -amt, ctx["assets"])
    return None


# -- fair mint (section 2b): anyone mints a token in fixed lots ------------------------------------------------

FAIR_KEYS = ("name", "symbol", "decimals", "per_mint", "mints", "price", "per_tx", "per_block", "per_address", "start",
             "end")
FAIR_OPTIONAL = ("uri", "premine", "premine_unlock", "pool_tokens", "pool_bps")


def _create_fair(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, FAIR_KEYS, FAIR_OPTIONAL):
        return "Invalid token_fair_create payload"
    name, symbol, dec = d["name"], d["symbol"], d["decimals"]
    if not valid_name(name):
        return "Invalid token name"
    if not valid_symbol(symbol):
        return "Invalid token symbol (1-8 characters A-Z, 0-9)"
    bad = reserved_problem(name, symbol)
    if bad:
        return bad
    if not is_int(dec) or not (0 <= dec <= C.MAX_TOKEN_DECIMALS):
        return "Invalid decimals"
    nums = {k: d[k] for k in FAIR_KEYS[3:]}
    for k in FAIR_OPTIONAL[1:]:
        nums[k] = d.get(k, 0)
    if not all(is_int(v) for v in nums.values()):
        return "Fair mint values must be integers"
    per_mint, mints, price = nums["per_mint"], nums["mints"], nums["price"]
    premine, unlock, pool_tokens, pool_bps = nums["premine"], nums["premine_unlock"], nums["pool_tokens"], nums["pool_bps"]
    if not (1 <= per_mint <= C.MAX_TOKEN_SUPPLY) or not (1 <= mints <= C.FAIR_MAX_MINTS):
        return "Invalid per_mint or mints"
    if not (0 <= price <= C.MAX_SUPPLY):
        return "Invalid price"
    if not (1 <= nums["per_tx"] <= C.FAIR_MAX_PER_TX):
        return f"per_tx must be 1-{C.FAIR_MAX_PER_TX}"
    if not (1 <= nums["per_block"] <= C.FAIR_MAX_PER_BLOCK):
        return f"per_block must be 1-{C.FAIR_MAX_PER_BLOCK}"
    if not (0 <= nums["per_address"] <= mints):
        return "per_address must be 0 (no limit) to mints"
    start, end = nums["start"], nums["end"]
    if start < 0 or not (end == 0 or (end > start and end > block_index)):
        return "Invalid start / end height"
    if premine < 0 or pool_tokens < 0:
        return "Invalid premine or pool_tokens"
    total = per_mint * mints + premine + pool_tokens
    if total > C.MAX_TOKEN_SUPPLY:
        return "Total supply above the maximum"
    if (premine + pool_tokens) * 10_000 > total * C.FAIR_MAX_CREATOR_BPS:
        return f"premine + pool_tokens may be at most {C.FAIR_MAX_CREATOR_BPS // 100} % of the total supply"
    if not (unlock == 0 or (premine > 0 and unlock > block_index)):
        return "premine_unlock must be 0 (no lock) or a future height, and needs a premine"
    if not (0 <= pool_bps <= 10_000):
        return "pool_bps must be 0-10000"
    if (pool_tokens > 0) != (pool_bps > 0) or (pool_tokens > 0 and price == 0):
        return "A pool reserve needs pool_tokens, pool_bps and a price, all above 0"
    uri = d.get("uri", "")
    if uri != "" and not valid_uri(uri):
        return "Invalid uri"
    if count_where(st.t["tokens"], "creator", tx.sender) >= C.MAX_TOKENS_PER_CREATOR:
        return "Token limit per creator reached"
    tid = next_id(tx)
    if tid in st.t["tokens"]:
        return "Token id collision"
    st.put("tokens", tid, {"creator": tx.sender, "name": name, "symbol": symbol, "decimals": dec,
                           "supply": premine + pool_tokens, "max_supply": total, "mintable": False,
                           "uri": uri, "created": bc.height + 1}, u)
    locked = premine if unlock else 0
    if premine - locked:
        st.add_bal(tid, tx.sender, premine - locked, u)
    if locked + pool_tokens:
        st.add_bal(tid, custody_holder(tid), locked + pool_tokens, u)
    st.put("fair", tid, {"per_mint": per_mint, "mints": mints, "minted": 0, "price": price, "per_tx": nums["per_tx"],
                         "per_block": nums["per_block"], "per_address": nums["per_address"], "start": start, "end": end,
                         "pool_tokens": pool_tokens, "pool_bps": pool_bps, "pool_art": 0, "locked": locked,
                         "unlock": unlock, "blk": 0, "blk_n": 0, "done": False}, u)
    return None


def fair_mint_amount(bc, d) -> Optional[int]:
    """ART a token_fair_mint carries: price x qty."""
    if (not isinstance(d, dict) or not isinstance(d.get("asset"), str) or not is_int(d.get("qty"))
            or not (1 <= d["qty"] <= C.FAIR_MAX_PER_TX)):
        return None
    f = bc.assets.get("fair", d["asset"])
    return None if f is None else f["price"] * d["qty"]


def _fair_finish(st, tx, ctx, tid: str) -> None:
    """The mint is over (sold out, or its end height passed): unminted lots leave max_supply, and the pool reserve
    (scaled to the share of lots that were minted) opens the token's pool with the ART held for it. Its LP shares
    belong to custody:<token>, so nobody can ever withdraw that liquidity. A reserve too small for a pool is burned
    and its ART goes to the creator."""
    u = ctx["assets"]
    f, tok = dict(st.get("fair", tid)), dict(st.get("tokens", tid))
    tok["max_supply"] -= (f["mints"] - f["minted"]) * f["per_mint"]
    give = f["pool_tokens"] * f["minted"] // f["mints"]
    art = f["pool_art"]
    pooled = give > 0 and art > 0 and isqrt(give * art) > C.AMM_MINIMUM_LIQUIDITY and tid not in st.t["pools"]
    if f["pool_tokens"]:
        st.add_bal(tid, custody_holder(tid), -f["pool_tokens"], u)
    burned = f["pool_tokens"] - (give if pooled else 0)
    tok["supply"] -= burned
    tok["max_supply"] -= burned
    if pooled:
        shares = isqrt(give * art)
        st.put("pools", tid, {"token": give, "art": art, "lp_total": shares}, u)
        st.add_lp(tid, custody_holder(tid), shares - C.AMM_MINIMUM_LIQUIDITY, u)       # custody_art: stays (moves to the pool)
    elif art:
        st.add_meta("custody_art", -art, u)
        pay(ctx, tx, tok["creator"], art)
    f["pool_art"], f["done"] = 0, True
    st.put("tokens", tid, tok, u)
    st.put("fair", tid, f, u)


def _fair_mint(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("asset", "qty")):
        return "Invalid token_fair_mint payload"
    tid, qty = d["asset"], d["qty"]
    f = st.get("fair", tid)                        # fair_mint_amount() already found it
    if f["done"]:
        return "The fair mint is over"
    if block_index < f["start"]:
        return "The fair mint has not started"
    if f["end"] and block_index >= f["end"]:
        return "The fair mint has ended"
    if not (1 <= qty <= f["per_tx"]):
        return f"qty must be 1-{f['per_tx']}"
    if f["minted"] + qty > f["mints"]:
        return "Not enough lots left"
    in_block = f["blk_n"] if f["blk"] == block_index else 0
    if in_block + qty > f["per_block"]:
        return "This block's mint limit for the token is reached: try the next block"
    mkey = f"{tid}:{tx.sender}"
    had = st.get("fmints", mkey, 0)
    if f["per_address"] and had + qty > f["per_address"]:
        return "Mint limit per address reached"
    f = dict(f)
    f["minted"] += qty
    f["blk"], f["blk_n"] = block_index, in_block + qty
    paid = f["price"] * qty
    fee = paid * C.FAIR_FEE_BPS // 10_000
    to_pool = (paid - fee) * f["pool_bps"] // 10_000
    f["pool_art"] += to_pool
    st.put("fair", tid, f, u)
    st.put("fmints", mkey, had + qty, u)
    tok = dict(st.get("tokens", tid))
    tok["supply"] += qty * f["per_mint"]
    st.put("tokens", tid, tok, u)
    st.add_bal(tid, tx.sender, qty * f["per_mint"], u)
    pool_fee(ctx, fee)
    if to_pool:
        st.add_meta("custody_art", to_pool, u)
    pay(ctx, tx, tok["creator"], paid - fee - to_pool)
    if f["minted"] == f["mints"]:
        _fair_finish(st, tx, ctx, tid)
    return None


def _fair_close(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("asset",)):
        return "Invalid token_fair_close payload"
    f = st.get("fair", d["asset"]) if isinstance(d["asset"], str) else None
    if f is None:
        return "Fair mint not found"
    if f["done"]:
        return "The fair mint is already over"
    if not f["end"] or block_index < f["end"]:
        return "The fair mint has not ended"
    _fair_finish(st, tx, ctx, d["asset"])          # anybody may close it once its end height is reached
    return None


def _fair_unlock(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("asset",)):
        return "Invalid token_fair_unlock payload"
    tid = d["asset"]
    f = st.get("fair", tid) if isinstance(tid, str) else None
    if f is None:
        return "Fair mint not found"
    if st.get("tokens", tid)["creator"] != tx.sender:
        return "Only the creator can unlock the premine"
    if not f["locked"]:
        return "No locked premine"
    if block_index < f["unlock"]:
        return f"The premine is locked until block {f['unlock']}"
    st.add_bal(tid, custody_holder(tid), -f["locked"], u)
    st.add_bal(tid, tx.sender, f["locked"], u)
    f = dict(f)
    f["locked"] = 0
    st.put("fair", tid, f, u)
    return None


# -- app fee: an optional payment to the app that built the action ------------------------------------------

APP_FEE_TYPES = frozenset({
    "token_create", "token_fair_create", "token_fair_mint", "collection_create", "item_mint", "item_mint_batch",
    "public_mint", "listing_create", "listing_buy", "auction_create", "auction_bid", "order_place",
    "pool_create", "pool_add", "pool_swap", "name_register", "name_renew",
})


def split_app_fee(t: str, d):
    """(memo without app_fee, fee artoshi, recipient) -- fee None when app_fee is present but malformed."""
    if not isinstance(d, dict) or "app_fee" not in d:
        return d, 0, None
    af = d["app_fee"]
    rest = {k: v for k, v in d.items() if k != "app_fee"}
    if (t not in APP_FEE_TYPES or not isinstance(af, dict) or set(af) != {"to", "amount"}
            or not valid_holder_address(af["to"]) or not is_int(af["amount"])
            or not (1 <= af["amount"] <= C.APP_FEE_MAX)):
        return rest, None, None
    return rest, af["amount"], af["to"]


# -- collection / item actions -----------------------------------------------------------------------------

def _create_collection(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("name", "symbol"), ("max_supply", "royalty_bps", "mintable", "base_uri", "provenance")):
        return "Invalid collection_create payload"
    name, symbol = d["name"], d["symbol"]
    if not valid_name(name):
        return "Invalid collection name"
    if not valid_symbol(symbol):
        return "Invalid collection symbol (1-8 characters A-Z, 0-9)"
    bad = reserved_problem(name, symbol)
    if bad:
        return bad
    max_supply = d.get("max_supply", C.MAX_COLLECTION_SUPPLY)
    if not is_int(max_supply) or not (1 <= max_supply <= C.MAX_COLLECTION_SUPPLY):
        return "Invalid max_supply"
    royalty = d.get("royalty_bps", 0)
    if not is_int(royalty) or not (0 <= royalty <= C.MAX_ROYALTY_BPS):
        return "Invalid royalty_bps"
    mintable = d.get("mintable", True)
    if not isinstance(mintable, bool):
        return "mintable must be true or false"
    base_uri = d.get("base_uri", "")
    if base_uri != "" and not valid_uri(base_uri):
        return "Invalid base_uri"
    provenance = d.get("provenance", "")
    if provenance != "" and not valid_sha256(provenance):
        return "Invalid provenance"
    if count_where(st.t["collections"], "creator", tx.sender) >= C.MAX_COLLECTIONS_PER_CREATOR:
        return "Collection limit per creator reached"
    cid = next_id(tx)
    if cid in st.t["collections"]:
        return "Collection id collision"
    rec = {"creator": tx.sender, "name": name, "symbol": symbol, "max_supply": max_supply,
           "minted": 0, "royalty_bps": royalty, "mintable": mintable,
           "base_uri": base_uri, "created": bc.height + 1}
    if provenance:
        rec["provenance"] = provenance                 # SHA-256 over the metadata of every item, fixed for ever
    st.put("collections", cid, rec, ctx["assets"])
    return None


def _item_mint(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("collection", "to", "uri"), ("sha256",)):
        return "Invalid item_mint payload"
    col = st.get("collections", d["collection"]) if isinstance(d["collection"], str) else None
    if col is None:
        return "Collection not found"
    if col["creator"] != tx.sender:
        return "Only the creator can mint"
    if not col["mintable"]:
        return "Collection is closed"
    if col["minted"] >= col["max_supply"]:
        return "Collection is fully minted"
    if not valid_holder_address(d["to"]):
        return "Invalid item recipient"
    if not valid_uri(d["uri"]):
        return "Invalid uri"
    digest = d.get("sha256", "")
    if digest != "" and not valid_sha256(digest):
        return "Invalid sha256"
    col = dict(col)
    col["minted"] += 1
    st.put("collections", d["collection"], col, ctx["assets"])
    st.put("items", f"{d['collection']}:{col['minted']}", {"owner": d["to"], "uri": d["uri"], "sha256": digest},
           ctx["assets"])
    return None


def _batch(d, key: str) -> Optional[list]:
    """The list under `key` (1..MAX_BATCH_ITEMS objects), else None."""
    v = d.get(key)
    if not isinstance(v, list) or not (1 <= len(v) <= C.MAX_BATCH_ITEMS) or not all(isinstance(e, dict) for e in v):
        return None
    return v


def _item_mint_batch(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("collection", "items")):
        return "Invalid item_mint_batch payload"
    entries = _batch(d, "items")
    if entries is None:
        return f"items must be a list of 1-{C.MAX_BATCH_ITEMS} objects"
    col = st.get("collections", d["collection"]) if isinstance(d["collection"], str) else None
    if col is None:
        return "Collection not found"
    if col["creator"] != tx.sender:
        return "Only the creator can mint"
    if not col["mintable"]:
        return "Collection is closed"
    if col["minted"] + len(entries) > col["max_supply"]:
        return "Not enough items left in the collection"
    for e in entries:                                  # check every entry before anything changes
        if not check_keys(e, ("to", "uri"), ("sha256",)):
            return "Invalid item_mint_batch entry"
        if not valid_holder_address(e["to"]):
            return "Invalid item recipient"
        if not valid_uri(e["uri"]):
            return "Invalid uri"
        digest = e.get("sha256", "")
        if digest != "" and not valid_sha256(digest):
            return "Invalid sha256"
    col = dict(col)
    for e in entries:
        col["minted"] += 1
        st.put("items", f"{d['collection']}:{col['minted']}",
               {"owner": e["to"], "uri": e["uri"], "sha256": e.get("sha256", "")}, ctx["assets"])
    st.put("collections", d["collection"], col, ctx["assets"])
    return None


def _item_transfer_batch(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("items",)):
        return "Invalid item_transfer_batch payload"
    entries = _batch(d, "items")
    if entries is None:
        return f"items must be a list of 1-{C.MAX_BATCH_ITEMS} objects"
    keys = []
    for e in entries:
        if not check_keys(e, ("collection", "token", "to")):
            return "Invalid item_transfer_batch entry"
        key, it = _item(st, e)
        if it is None:
            return "Item not found"
        if it["owner"] != tx.sender:
            return "Not your item"
        if not valid_holder_address(e["to"]) or e["to"] == tx.sender:
            return "Invalid item recipient"
        if key in keys:
            return "The same item appears twice"
        keys.append(key)
    for key, e in zip(keys, entries):
        it = dict(st.get("items", key))
        it["owner"] = e["to"]
        st.put("items", key, it, ctx["assets"])
    return None


def _token_multisend(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("asset", "outputs")):
        return "Invalid token_multisend payload"
    if _token(st, d["asset"]) is None:
        return "Token not found"
    outs = _batch(d, "outputs")
    if outs is None:
        return f"outputs must be a list of 1-{C.MAX_BATCH_ITEMS} objects"
    total = 0
    for o in outs:
        if not check_keys(o, ("to", "amount")):
            return "Invalid token_multisend output"
        if not valid_holder_address(o["to"]) or o["to"] == tx.sender:
            return "Invalid token recipient"
        if not is_int(o["amount"]) or not (0 < o["amount"] <= C.MAX_TOKEN_SUPPLY):
            return "Invalid amount"
        total += o["amount"]
    if st.bal(d["asset"], tx.sender) < total:
        return "Insufficient token balance"
    st.add_bal(d["asset"], tx.sender, -total, ctx["assets"])
    for o in outs:
        st.add_bal(d["asset"], o["to"], o["amount"], ctx["assets"])
    return None


# -- public mint: a collection's creator opens a sale, buyers mint and pay in one transaction ---------------------------

SALE_KEYS = ("price", "start", "end", "per_address", "per_tx")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def allowlist_leaf(addr: str) -> bytes:
    """Rules v10: leaf of an allowlist Merkle tree (docs/21-assets.md section 5a)."""
    return hashlib.sha256(("artcoin-allowlist:" + addr).encode()).digest()


def allowlist_root_from(addr: str, proof) -> Optional[str]:
    """Root that `proof` (sibling hashes, 64 lower-case hex each) leads to from `addr`'s leaf; None = malformed proof.
    Each step hashes the two children in byte order, so a proof needs no left / right flags."""
    if not isinstance(proof, list) or len(proof) > C.MAX_ALLOWLIST_PROOF:
        return None
    node = allowlist_leaf(addr)
    for s in proof:
        if not isinstance(s, str) or not _HEX64.fullmatch(s):
            return None
        sib = bytes.fromhex(s)
        node = hashlib.sha256(min(node, sib) + max(node, sib)).digest()
    return node.hex()


def _collection_sale(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    opening = d.get("open")
    if opening is True:
        if not check_keys(d, ("collection", "open") + SALE_KEYS, ("allowlist",)):
            return "Invalid collection_sale payload"
    elif opening is False:
        if not check_keys(d, ("collection", "open")):
            return "Invalid collection_sale payload"
    else:
        return "open must be true or false"
    col = st.get("collections", d["collection"]) if isinstance(d["collection"], str) else None
    if col is None:
        return "Collection not found"
    if col["creator"] != tx.sender:
        return "Only the creator can open or close a public mint"
    col = dict(col)
    if opening is False:
        if "sale" not in col:
            return "The collection has no public mint"
        del col["sale"]
        st.put("collections", d["collection"], col, ctx["assets"])
        return None
    if not col["mintable"]:
        return "Collection is closed"
    if not col["base_uri"]:
        return "A public mint needs the collection's base_uri (item n gets base_uri + n + .json)"
    price, start, end, per_addr, per_tx = (d[k] for k in SALE_KEYS)
    if not all(is_int(v) for v in (price, start, end, per_addr, per_tx)):
        return "Sale values must be integers"
    if not (0 <= price <= C.MAX_SUPPLY):
        return "Invalid price"
    if start < 0 or not (end == 0 or (end > start and end > block_index)):
        return "Invalid start / end height"
    if not (0 <= per_addr <= C.MAX_COLLECTION_SUPPLY):
        return "Invalid per_address limit"
    if not (1 <= per_tx <= C.MAX_MINT_PER_TX):
        return f"per_tx must be 1-{C.MAX_MINT_PER_TX}"
    al = d.get("allowlist", "")
    if not isinstance(al, str) or (al and not _HEX64.fullmatch(al)):
        return "allowlist must be a Merkle root (64 lower-case hex) or empty"
    col["sale"] = {k: d[k] for k in SALE_KEYS}
    if al:
        col["sale"]["allowlist"] = al
    st.put("collections", d["collection"], col, ctx["assets"])
    return None


def public_mint_amount(bc, d) -> Optional[int]:
    """ART a public_mint carries: price x qty."""
    if (not isinstance(d, dict) or not isinstance(d.get("collection"), str) or not is_int(d.get("qty"))
            or not (1 <= d["qty"] <= C.MAX_MINT_PER_TX)):
        return None
    col = bc.assets.get("collections", d["collection"])
    if col is None or "sale" not in col:
        return None
    return col["sale"]["price"] * d["qty"]


def _public_mint(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("collection", "qty"), ("proof",)):
        return "Invalid public_mint payload"
    cid, qty = d["collection"], d["qty"]
    col = st.get("collections", cid)               # required_amount() already found the collection and its sale
    sale = col["sale"]
    if not col["mintable"]:
        return "Collection is closed"
    if block_index < sale["start"]:
        return "The public mint has not started"
    if sale["end"] and block_index >= sale["end"]:
        return "The public mint has ended"
    if not (1 <= qty <= sale["per_tx"]):
        return f"qty must be 1-{sale['per_tx']}"
    if sale.get("allowlist") and allowlist_root_from(tx.sender, d.get("proof", [])) != sale["allowlist"]:
        return "Not on the allowlist of this mint"
    if col["minted"] + qty > col["max_supply"]:
        return "Not enough items left in the collection"
    mkey = f"{cid}:{tx.sender}"
    had = st.get("pmints", mkey, 0)
    if sale["per_address"] and had + qty > sale["per_address"]:
        return "Mint limit per address reached"
    col = dict(col)
    for _ in range(qty):
        col["minted"] += 1
        st.put("items", f"{cid}:{col['minted']}",
               {"owner": tx.sender, "uri": f"{col['base_uri']}{col['minted']}.json", "sha256": ""}, ctx["assets"])
    st.put("collections", cid, col, ctx["assets"])
    st.put("pmints", mkey, had + qty, ctx["assets"])
    pay(ctx, tx, col["creator"], sale["price"] * qty)   # all of it goes to the creator (no protocol fee)
    return None


def _item(st: AssetState, d: dict):
    """The (key, record) of the item named by `collection` and `token` in memo `d`, or (None, None)."""
    col, tok = d.get("collection"), d.get("token")
    if not isinstance(col, str) or not is_int(tok) or tok <= 0:
        return None, None
    key = f"{col}:{tok}"
    return key, st.get("items", key)


def _item_transfer(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("collection", "token", "to")):
        return "Invalid item_transfer payload"
    key, it = _item(st, d)
    if it is None:
        return "Item not found"
    if it["owner"] != tx.sender:
        return "Not your item"
    if not valid_holder_address(d["to"]) or d["to"] == tx.sender:
        return "Invalid item recipient"
    it = dict(it)
    it["owner"] = d["to"]
    st.put("items", key, it, ctx["assets"])
    return None


def _item_burn(bc, tx, d, ctx) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("collection", "token")):
        return "Invalid item_burn payload"
    key, it = _item(st, d)
    if it is None:
        return "Item not found"
    if it["owner"] != tx.sender:
        return "Not your item"
    st.drop("items", key, ctx["assets"])
    return None


# -- dispatcher ----------------------------------------------------------------------------------------------

_HANDLERS = None


def _handlers() -> dict:
    global _HANDLERS
    if _HANDLERS is not None:
        return _HANDLERS
    from . import market, orderbook, amm, shield, spool, names, vaults
    _HANDLERS = {
        **vaults.HANDLERS,
        "name_register": names.name_register, "name_renew": names.name_renew,
        "name_transfer": names.name_transfer, "name_set_primary": names.name_set_primary,
        "spool_deposit": spool.spool_deposit, "spool_withdraw": spool.spool_withdraw, "spool_transfer": spool.spool_transfer,
        "shield_deposit": shield.shield_deposit, "shield_withdraw": shield.shield_withdraw,
        "token_create": _create_token, "token_transfer": _token_transfer,
        "token_mint": _token_mint, "token_burn": _token_burn,
        "collection_create": _create_collection, "item_mint": _item_mint,
        "item_transfer": _item_transfer, "item_burn": _item_burn,
        "listing_create": market.listing_create, "listing_cancel": market.listing_cancel,
        "listing_buy": market.listing_buy,
        "auction_create": market.auction_create, "auction_bid": market.auction_bid,
        "auction_settle": market.auction_settle, "auction_cancel": market.auction_cancel,
        "order_place": orderbook.order_place, "order_cancel": orderbook.order_cancel,
        "pool_create": amm.pool_create, "pool_add": amm.pool_add,
        "pool_remove": amm.pool_remove, "pool_swap": amm.pool_swap,
        "collection_sale": _collection_sale, "public_mint": _public_mint,
        "item_mint_batch": _item_mint_batch, "item_transfer_batch": _item_transfer_batch,
        "token_multisend": _token_multisend,
        "token_fair_create": _create_fair, "token_fair_mint": _fair_mint,
        "token_fair_close": _fair_close, "token_fair_unlock": _fair_unlock,
    }
    return _HANDLERS


def required_amount(bc, tx, d) -> Optional[int]:
    """Artoshi that asset action `tx` must carry (burned, paid out or put into custody -- see the module
    docstring), plus its optional app fee. None = the payload is invalid / not decidable here."""
    d, fee, _to = split_app_fee(tx.tx_type, d)
    if fee is None:
        return None
    base = _base_amount(bc, tx, d)
    return None if base is None else base + fee


def _base_amount(bc, tx, d) -> Optional[int]:
    t = tx.tx_type
    if t == "token_create":
        return C.TOKEN_CREATE_FEE
    if t == "collection_create":
        return C.COLLECTION_CREATE_FEE
    if t in ("item_mint", "item_mint_batch"):
        return C.ITEM_MINT_FEE
    if t == "public_mint":
        return public_mint_amount(bc, d)
    if t == "token_fair_mint":
        return fair_mint_amount(bc, d)
    if t == "art_multisend":
        from . import vaults
        return vaults.art_multisend_amount(tx, d)
    if t in ("msig_create", "msig_deposit", "msig_propose", "msig_approve", "msig_cancel", "lock_create", "lock_claim",
             "htlc_create", "htlc_claim", "htlc_refund"):
        from . import vaults
        return vaults.vault_amount(bc, t, d)
    if t in ("name_register", "name_renew"):
        from . import names
        return names.name_amount(bc, t, d)
    if t == "shield_deposit":
        from . import shield
        return shield.deposit_amount(bc, d)
    if t == "spool_deposit":
        from . import spool
        return spool.deposit_amount(bc, d)
    if t in ("listing_buy", "auction_bid", "order_place", "pool_create", "pool_add", "pool_swap"):
        from . import market, orderbook, amm
        fn = {"listing_buy": market.buy_amount, "auction_bid": market.bid_amount,
              "order_place": orderbook.place_amount, "pool_create": amm.art_in,
              "pool_add": amm.art_in, "pool_swap": amm.swap_amount}[t]
        return fn(bc, d)
    return 0


def apply(bc, tx, d, ctx, block_index: int, block_ts: int) -> Optional[str]:
    """Validate and apply one asset action (`d` = its parsed memo). `ctx` is the block's undo dict."""
    fn = _handlers().get(tx.tx_type)
    if fn is None:
        return f"Unknown action {tx.tx_type!r}"
    d, fee, to = split_app_fee(tx.tx_type, d)
    if fee is None:
        return "Invalid app_fee (an object {to, amount} on an action that allows it)"
    if fee and block_index < C.FAIR_MINT_ACTIVATION_HEIGHT:
        return f"app_fee is not active before block {C.FAIR_MINT_ACTIVATION_HEIGHT}"
    if tx.tx_type in ID_ACTIONS and block_index >= C.RULES_V16_HEIGHT and id_in_use(bc.assets, next_id(tx)):
        return "Id collision: sign the transaction again"
    err = fn(bc, tx, d, ctx) if tx.tx_type not in _NEEDS_HEIGHT else fn(bc, tx, d, ctx, block_index)
    if err is None and fee:
        pay(ctx, tx, to, fee)
    return err


# handlers that depend on the height of the block (expiries, auction end)
_NEEDS_HEIGHT = frozenset({
    "listing_create", "listing_buy", "auction_create", "auction_bid", "auction_settle", "order_place",
    "collection_sale", "public_mint", "name_register", "name_renew", "name_transfer", "name_set_primary",
    "msig_create", "msig_deposit", "msig_propose", "msig_approve", "msig_cancel", "lock_create", "lock_claim",
    "htlc_create", "htlc_claim", "htlc_refund", "art_multisend",
    "token_fair_create", "token_fair_mint", "token_fair_close", "token_fair_unlock",
})
