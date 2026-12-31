#!/usr/bin/env python3
"""ArtCoin -- native assets command line (tokens, NFT collections, marketplace, auctions, order book, pools).

Talks to a node over REST (any node; use a comma separated list for failover), signs transactions locally with
your wallet file and submits them with POST /tx/receive. Nothing secret ever leaves your machine.

    python3 -m artcoin.assets_cli --node http://localhost:5001 --wallet miner_wallet.json <command> ...

Amounts
  * ART amounts are decimal ART ("2.5"); prices are ART per ONE WHOLE token ("0.25");
  * token quantities are decimal WHOLE tokens ("12.5", converted with the token's decimals); add --units to give
    smallest units instead.

One address may queue up to 25 unconfirmed transactions (actions included); each is checked on the state its earlier ones
leave. Add --wait to return only after the block confirms the transaction.

Batch files (mint-batch, transfer-batch, multisend): one entry per line, fields separated by spaces, `#` starts a comment.
Up to 100 entries go into one transaction; a longer file is sent as several transactions in a row.

Read commands (no wallet needed): info, tokens, token, balance, collections, collection, items, listings, auctions,
book, pools, pool, quote, name, names, vault, vaults.   Write commands: token-create, token-transfer, token-mint, token-burn, collection-create,
item-mint, item-transfer, item-burn, list-item, list-token, listing-cancel, buy, auction-create, bid, settle,
auction-cancel, list-nft, auction-nft, name-register, name-renew, name-transfer, name-primary, list-name, auction-name,
order, msig-create, msig-deposit, msig-propose, msig-approve, msig-cancel, lock-create, lock-claim, htlc-secret,
htlc-create, htlc-claim, htlc-refund, multisend-art, order-cancel, pool-create, pool-add, pool-remove, swap, sale-open, sale-close, public-mint,
fair-create, fair-mint, fair-close, fair-unlock (and the reads fairs, fair),
mint-batch, transfer-batch, multisend.
"""
import argparse
import json
import os
import sys
from decimal import Decimal, InvalidOperation

ARTOSHI = 100_000_000
# actions that create a record whose id is the first 16 hex characters of the transaction hash (docs/21-assets.md)
NEW_RECORD = {"token_create": "token", "collection_create": "collection", "listing_create": "listing",
              "auction_create": "auction", "order_place": "order", "msig_create": "multisig",
              "msig_propose": "proposal", "lock_create": "lock", "htlc_create": "htlc", "token_fair_create": "token"}


def _api():
    from .validator import standalone as s      # reuses the audited signing / failover / submit code
    return s


def parse_art(text: str) -> int:
    try:
        d = Decimal(str(text))
    except InvalidOperation:
        raise SystemExit(f"not a number: {text!r}")
    v = d * ARTOSHI
    if v != v.to_integral_value() or v < 0:
        raise SystemExit(f"ART amounts have at most 8 decimals and cannot be negative: {text!r}")
    return int(v)


def parse_units(text: str, decimals: int, raw: bool) -> int:
    if raw:
        if not str(text).isdigit():
            raise SystemExit(f"--units needs a whole number: {text!r}")
        return int(text)
    try:
        d = Decimal(str(text))
    except InvalidOperation:
        raise SystemExit(f"not a number: {text!r}")
    v = d * (10 ** decimals)
    if v != v.to_integral_value() or v < 0:
        raise SystemExit(f"this token has {decimals} decimals: {text!r}")
    return int(v)


def fmt_units(units, decimals: int) -> str:
    units = int(units)
    if decimals == 0:
        return str(units)
    s = str(units).rjust(decimals + 1, "0")
    whole, frac = s[:-decimals], s[-decimals:].rstrip("0")
    return whole + ("." + frac if frac else "")


def fmt_art(artoshi) -> str:
    return fmt_units(artoshi, 8) + " ART"


class Client:
    def __init__(self, node: str, wallet_path: str = "", wait: int = 0):
        self.s = _api()
        self.wait = wait
        self.node = node
        self.w = self.s.load_wallet(wallet_path) if wallet_path else None
        self._params = None

    def get(self, path):
        r = self.s.api(self.node, path)
        if isinstance(r, dict) and r.get("error"):
            raise SystemExit(f"error: {r['error']}")
        return r

    @property
    def params(self):
        if self._params is None:
            self._params = self.get("/assets/params")
        return self._params

    def token(self, tid):
        return self.get(f"/token/{tid}")

    def tx(self, tx_type, payload, amount=0):
        if self.w is None:
            raise SystemExit("this command needs --wallet")
        fee = getattr(self, "app_fee", None)
        if fee:
            payload, amount = dict(payload, app_fee=fee), int(amount) + fee["amount"]
        memo = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        info = self.s.api(self.node, f"/address/{self.w['address']}")
        if not info or "nonce" not in info:
            raise SystemExit("could not read the account from the node")
        nonce = int(info["next_nonce"]) if "next_nonce" in info else int(info["nonce"]) + 1
        t = self.s.build_action(self.w, info.get("chain_id", ""), nonce, tx_type, None, int(amount), memo)
        r = self.s.api(self.node, "/tx/receive", "POST", t)
        ok, msg = bool(r.get("ok")), (r.get("msg") or r.get("error") or "")
        txid = self.s.tx_hash_of(t)
        if not ok:
            print("REFUSED: " + msg)
            return 1
        print(f"submitted: {msg or 'it takes effect when the next block confirms it'}\ntx: {txid}")
        if tx_type in NEW_RECORD:
            print(f"{NEW_RECORD[tx_type]} id: {txid[:16]}")
        if self.wait:
            return self.wait_confirmed(txid)
        return 0

    def wait_confirmed(self, txid) -> int:
        """Block until the transaction is in a block (an address may have only ONE unconfirmed action at a time,
        so scripts that send several actions from one wallet wait after each)."""
        import time
        end = time.time() + self.wait
        while time.time() < end:
            r = self.s.api(self.node, f"/tx/{txid}")
            if isinstance(r, dict) and r.get("block_idx") is not None:
                print(f"confirmed in block {r['block_idx']}")
                return 0
            time.sleep(2)
        print(f"not confirmed after {self.wait} s (still pending?): check GET /tx/{txid}")
        return 2


def _units(c: Client, a) -> int:
    return parse_units(a.amount, c.token(a.asset)["decimals"], a.units)


def _order_lock(c: Client, asset, side, price, qty) -> int:
    if side == "sell":
        return 0
    dec = c.token(asset)["decimals"]
    return -(-(qty * price) // 10 ** dec) + int(c.params["MAX_FILLS_PER_ORDER"])


def _nm(s: str) -> str:
    """An ArtName as the chain stores it: lower case, without ".art"."""
    s = s.strip().lower()
    return s[:-4] if s.endswith(".art") else s


def resolve_to(c, to: str) -> str:
    """An address, or an ArtName ("alice.art") resolved to the address it points to now."""
    if to.lower().endswith(".art"):
        addr = c.get(f"/name/resolve/{_nm(to)}")["address"]
        print(f"{to} -> {addr}")
        return addr
    return to


def allowlist_tree(addresses):
    """(root, {address: proof}) of an allowlist (rules v10): leaves sha256("artcoin-allowlist:" + address), each parent
    sha256 of its two children in byte order; an odd node is carried up unchanged."""
    import hashlib as _h
    addrs = sorted(set(addresses))
    if not addrs:
        raise SystemExit("allowlist is empty")
    level = [(_h.sha256(("artcoin-allowlist:" + a).encode()).digest(), [a]) for a in addrs]
    proofs = {a: [] for a in addrs}
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            if i + 1 == len(level):
                nxt.append(level[i])
                continue
            (x, ax), (y, ay) = level[i], level[i + 1]
            for a in ax:
                proofs[a].append(y.hex())
            for a in ay:
                proofs[a].append(x.hex())
            nxt.append((_h.sha256(min(x, y) + max(x, y)).digest(), ax + ay))
        level = nxt
    return level[0][0].hex(), proofs


def build_parser():
    p = argparse.ArgumentParser(prog="assets_cli", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", default=os.environ.get("ARTCOIN_NODE", "http://localhost:5001"))
    p.add_argument("--wallet", default=os.environ.get("ARTCOIN_WALLET", ""))
    p.add_argument("--wait", action="store_true", help="after sending, wait until a block confirms the transaction")
    p.add_argument("--wait-timeout", type=int, default=1800, help="seconds --wait waits at most (default 1800)")
    p.add_argument("--app-fee", nargs=2, metavar=("ADDRESS", "ART"), default=None,
                   help="add an app fee (rules v11): pay ART to ADDRESS in the same transaction")
    sub = p.add_subparsers(dest="cmd", required=True)

    def cmd(name, *args, **flags):
        sp = sub.add_parser(name)
        for a in args:
            sp.add_argument(a)
        for f, kw in flags.items():
            sp.add_argument("--" + f.replace("_", "-"), **kw)
        return sp

    cmd("info")
    cmd("tokens", limit={"type": int, "default": 50})
    cmd("token", "asset")
    cmd("balance", "address")
    cmd("collections", limit={"type": int, "default": 50})
    cmd("collection", "collection")
    cmd("items", "collection", limit={"type": int, "default": 50})
    cmd("listings", limit={"type": int, "default": 50})
    cmd("auctions")
    cmd("book", "asset")
    cmd("pools")
    cmd("pool", "asset")
    q = cmd("quote", "asset", "dir", "amount")
    q.add_argument("--units", action="store_true")

    t = cmd("token-create", "name", "symbol")
    t.add_argument("--decimals", type=int, default=2)
    t.add_argument("--supply", default="0", help="whole tokens (or units with --units)")
    t.add_argument("--max-supply", default=None)
    t.add_argument("--mintable", action="store_true")
    t.add_argument("--uri", default="")
    t.add_argument("--units", action="store_true")
    for name, extra in (("token-transfer", ("asset", "to", "amount")), ("token-mint", ("asset", "to", "amount")),
                        ("token-burn", ("asset", "amount"))):
        sp = cmd(name, *extra)
        sp.add_argument("--units", action="store_true")

    cc = cmd("collection-create", "name", "symbol")
    cc.add_argument("--max-supply", type=int, default=None)
    cc.add_argument("--royalty-bps", type=int, default=0)
    cc.add_argument("--closed", action="store_true", help="a collection nobody can mint into")
    cc.add_argument("--base-uri", default="")
    cc.add_argument("--provenance", default="", help="SHA-256 (64 hex) over all the metadata, fixed for ever")
    im = cmd("item-mint", "collection", "to", "uri")
    im.add_argument("--sha256", default="")
    cmd("item-transfer", "collection", "token", "to")
    cmd("item-burn", "collection", "token")

    li = cmd("list-item", "collection", "token", "price")
    li.add_argument("--expires", type=int, default=0)
    lt = cmd("list-token", "asset", "qty", "price", expires={"type": int, "default": 0})
    lt.add_argument("--units", action="store_true")
    cmd("listing-cancel", "listing")
    cmd("buy", "listing")

    ac = cmd("auction-create", "collection", "token", "reserve", "duration")
    ac.add_argument("--increment-bps", type=int, default=500)
    ln = cmd("list-nft", "nft", "price")
    ln.add_argument("--expires", type=int, default=0)
    an = cmd("auction-nft", "nft", "reserve", "duration")
    an.add_argument("--increment-bps", type=int, default=500)
    # ArtNames (rules v8): NAME with or without ".art"
    cmd("name", "name")
    cmd("names", owner={"default": ""}, limit={"type": int, "default": 50})
    cmd("name-register", "name", "years")
    cmd("name-renew", "name", "years")
    cmd("name-transfer", "name", "to")
    np_ = sub.add_parser("name-primary")
    np_.add_argument("name", nargs="?", default="")
    np_.add_argument("--clear", action="store_true", help="remove the primary name")
    lnm = cmd("list-name", "name", "price")
    lnm.add_argument("--expires", type=int, required=True, help="block height; must be before the name expires")
    anm = cmd("auction-name", "name", "reserve", "duration")
    anm.add_argument("--increment-bps", type=int, default=500)
    # vaults (rules v9). AMOUNT is ART, or whole tokens with --asset (smallest units with --units)
    cmd("vault", "id")
    cmd("vaults", "address")
    mc = sub.add_parser("msig-create")
    mc.add_argument("owners", nargs="+")
    mc.add_argument("--threshold", type=int, required=True)
    for name, extra in (("msig-deposit", ("msig", "amount")), ("msig-propose", ("msig", "to", "amount")),
                        ("lock-create", ("to", "amount")), ("htlc-create", ("to", "amount"))):
        sp = cmd(name, *extra)
        sp.add_argument("--asset", default="", help="token id (default: ART)")
        sp.add_argument("--units", action="store_true")
        if name == "lock-create":
            sp.add_argument("--start", type=int, required=True, help="block height vesting starts")
            sp.add_argument("--end", type=int, required=True, help="block height everything is free (= start: a time lock)")
            sp.add_argument("--cliff", type=int, default=None, help="nothing is free before this height (default: start)")
        if name == "htlc-create":
            sp.add_argument("--hash", required=True, help="sha256 of the secret, 64 lower-case hex (see htlc-secret)")
            sp.add_argument("--timeout", type=int, required=True, help="block height from which the creator can refund")
    cmd("msig-approve", "proposal")
    cmd("msig-cancel", "proposal")
    cmd("lock-claim", "lock")
    cmd("htlc-secret")
    cmd("htlc-claim", "htlc", "preimage")
    cmd("htlc-refund", "htlc")
    cmd("multisend-art", "file")
    cmd("bid", "auction", "amount")
    cmd("settle", "auction")
    cmd("auction-cancel", "auction")

    o = cmd("order", "asset", "side", "price", "qty")
    o.add_argument("--tif", choices=["gtc", "ioc", "post_only"], default="gtc")
    o.add_argument("--expires", type=int, default=0)
    o.add_argument("--units", action="store_true")
    cmd("order-cancel", "order")

    pc = cmd("pool-create", "asset", "tokens", "art")
    pc.add_argument("--units", action="store_true")
    pa = cmd("pool-add", "asset", "tokens", "art")
    pa.add_argument("--min-lp", type=int, default=0)
    pa.add_argument("--units", action="store_true")
    pr = cmd("pool-remove", "asset", "lp")
    pr.add_argument("--min-token", type=int, default=0)
    pr.add_argument("--min-art", default="0")
    sw = cmd("swap", "asset", "dir", "amount")
    sw.add_argument("--min-out", default="0", help="minimum output (tokens or ART, as the amount)")
    sw.add_argument("--units", action="store_true")

    so = cmd("sale-open", "collection", "price")
    so.add_argument("--start", type=int, default=0, help="first block of the sale (default: now)")
    so.add_argument("--end", type=int, default=0, help="block at which the sale ends (default 0: no end)")
    so.add_argument("--per-address", type=int, default=0, help="most items one address may mint (0: no limit)")
    so.add_argument("--per-tx", type=int, default=5, help="most items per public-mint transaction (1-20)")
    so.add_argument("--allowlist", default="", help="Merkle root from `allowlist FILE`: only those addresses may mint")
    cmd("sale-close", "collection")
    pm = cmd("public-mint", "collection", "qty")
    pm.add_argument("--proofs", default="", help="proofs JSON from `allowlist FILE --out` (allowlist mints)")
    al = cmd("allowlist", "file")
    al.add_argument("--out", default="allowlist_proofs.json", help="where to write every address's proof")
    cmd("mint-batch", "collection", "file")
    cmd("transfer-batch", "file")
    ms = cmd("multisend", "asset", "file")
    ms.add_argument("--units", action="store_true")
    # fair mint (rules v11)
    cmd("fairs", status={"default": "live", "help": "live, not started, ended, done or all"},
        sort={"default": "progress", "help": "progress, newest or minters"}, limit={"type": int, "default": 50})
    cmd("fair", "asset")
    fc = cmd("fair-create", "name", "symbol", "per_mint", "mints")
    fc.add_argument("--decimals", type=int, default=0)
    fc.add_argument("--price", default="0", help="ART per lot (default 0: a free mint)")
    fc.add_argument("--per-tx", type=int, default=1, help="most lots one fair-mint may take (1-20)")
    fc.add_argument("--per-block", type=int, default=10, help="most lots all mints in one block may take (1-1000)")
    fc.add_argument("--per-address", type=int, default=0, help="most lots one address may mint (0: no limit)")
    fc.add_argument("--start", type=int, default=0, help="first block of the mint")
    fc.add_argument("--end", type=int, default=0, help="block at which the mint ends (0: until sold out)")
    fc.add_argument("--uri", default="")
    fc.add_argument("--premine", default="0", help="whole tokens to the creator (with the pool reserve at most 50%%)")
    fc.add_argument("--premine-unlock", type=int, default=0, help="lock the premine until this block")
    fc.add_argument("--pool-tokens", default="0", help="whole tokens reserved for a pool with locked liquidity")
    fc.add_argument("--pool-bps", type=int, default=0, help="share of every paid mint held for that pool (basis points)")
    fc.add_argument("--units", action="store_true", help="per_mint, premine and pool tokens are base units")
    cmd("fair-mint", "asset", "qty")
    cmd("fair-close", "asset")
    cmd("fair-unlock", "asset")
    return p


def read_lines(path):
    """Entries of a batch file: one per line, fields split on whitespace, '#' comments and blank lines skipped."""
    out = []
    with open(path) as f:
        for raw in f:
            line = raw.split("#", 1)[0].strip()
            if line:
                out.append(line.split())
    if not out:
        raise SystemExit(f"{path}: no entries")
    return out


def send_batches(c, tx_type, entries, make, max_items, amount=None):
    """Send `entries` in chunks of `max_items`; `make(chunk)` builds the memo (`amount(chunk)` the ART it carries).
    Stops at the first refusal."""
    for i in range(0, len(entries), max_items):
        chunk = entries[i:i + max_items]
        print(f"entries {i + 1}-{i + len(chunk)} of {len(entries)}")
        rc = c.tx(tx_type, make(chunk), amount(chunk) if amount else 0)
        if rc:
            return rc
    return 0


def run(a) -> int:
    c = Client(a.node, a.wallet, a.wait_timeout if a.wait else 0)
    if getattr(a, "app_fee", None):
        c.app_fee = {"to": a.app_fee[0], "amount": parse_art(a.app_fee[1])}
    n = a.cmd
    # ---- reads
    if n == "info":
        st = c.get("/assets/stats")
        print(json.dumps(st, indent=2))
        print(json.dumps(c.params, indent=2))
    elif n == "tokens":
        for t in c.get(f"/tokens?limit={a.limit}")["tokens"]:
            print(f"{t['id']}  {t['symbol']:<8} {t['name']:<24} supply {fmt_units(t['supply'], t['decimals'])}  dec {t['decimals']}")
    elif n == "token":
        print(json.dumps(c.token(a.asset), indent=2))
    elif n == "name":
        print(json.dumps(c.get(f"/name/{_nm(a.name)}"), indent=2))
    elif n == "allowlist":
        addrs = [e[0] for e in read_lines(a.file)]
        root, proofs = allowlist_tree(addrs)
        with open(a.out, "w") as f:
            json.dump({"root": root, "proofs": proofs}, f, indent=1)
        print(f"allowlist of {len(proofs)} addresses\nroot: {root}\nproofs written to {a.out} (give each minter the file)")
    elif n == "vault":
        print(json.dumps(c.get(f"/vault/{a.id}"), indent=2))
    elif n == "vaults":
        print(json.dumps(c.get(f"/vaults?address={a.address}"), indent=2))
    elif n == "htlc-secret":
        import hashlib as _h, secrets as _s
        sec = _s.token_bytes(32)
        print(f"secret (keep it private until you claim): {sec.hex()}\nhash (give this to the other side):   "
              f"{_h.sha256(sec).hexdigest()}")
    elif n == "names":
        r = c.get(f"/names?limit={a.limit}" + (f"&owner={a.owner}" if a.owner else ""))
        for x in r["names"]:
            print(f"{x['display']:<36} {x['status']:<9} expires {x['expires']:<9} {x['owner']}")
        if a.owner:
            print(f"primary: {r.get('primary') or '-'}")
    elif n == "balance":
        r = c.get(f"/assets/address/{a.address}")
        for t in r["tokens"]:
            print(f"{t['symbol']:<8} {fmt_units(t['balance'], t['decimals']):>20}   ({t['asset']})")
        for it in r["items"]:
            print(f"item {it['collection']}:{it['token']}  {it['uri']}")
        for p in r["lp_shares"]:
            print(f"LP   {p['lp']} shares of pool {p['asset']}")
    elif n == "collections":
        for cl in c.get(f"/collections?limit={a.limit}")["collections"]:
            print(f"{cl['id']}  {cl['symbol']:<8} {cl['name']:<24} minted {cl['minted']}/{cl['max_supply']}  royalty {cl['royalty_bps']} bps")
    elif n == "collection":
        print(json.dumps(c.get(f"/collection/{a.collection}"), indent=2))
    elif n == "items":
        for it in c.get(f"/collection/{a.collection}/items?limit={a.limit}")["items"]:
            print(f"#{it['token']:<6} owner {it['owner'][:20]}...  {it['uri']}")
    elif n == "listings":
        for li in c.get(f"/market/listings?limit={a.limit}")["listings"]:
            what = (f"item {li['collection']}:{li['token']}" if li["kind"] == "item" else
                    f"ArtNFT {li['nft'][:16]}..." if li["kind"] == "artnft" else f"{li['qty']} units of {li['asset']}")
            print(f"{li['id']}  {what:<44} {fmt_art(li['price'])}")
    elif n == "auctions":
        r = c.get("/market/auctions")
        for au in r["auctions"]:
            what = f"ArtNFT {au['nft'][:16]}..." if "nft" in au else f"item {au['collection']}:{au['token']}"
            print(f"{au['id']}  {what}  reserve {fmt_art(au['reserve'])}  bid {fmt_art(au['bid'])}  "
                  f"ends at block {au['end']} (now {r['height']})")
    elif n == "book":
        b = c.get(f"/market/orderbook/{a.asset}")
        dec = b["decimals"]
        print(f"{b['symbol']}: price in ART per whole token")
        for lv in reversed(b["asks"][:10]):
            print(f"  ask {fmt_units(lv['price'], 8):>14}  {fmt_units(lv['qty'], dec):>16}")
        print("  " + "-" * 36)
        for lv in b["bids"][:10]:
            print(f"  bid {fmt_units(lv['price'], 8):>14}  {fmt_units(lv['qty'], dec):>16}")
    elif n == "pools":
        for p in c.get("/amm/pools")["pools"]:
            print(f"{p['asset']}  {p['symbol']:<8} token {p['token']}  art {fmt_art(p['art'])}  lp {p['lp_total']}")
    elif n == "pool":
        print(json.dumps(c.get(f"/amm/pool/{a.asset}"), indent=2))
    elif n == "quote":
        dec = c.token(a.asset)["decimals"]
        amount = parse_art(a.amount) if a.dir == "buy" else parse_units(a.amount, dec, a.units)
        r = c.get(f"/amm/quote?asset={a.asset}&dir={a.dir}&amount_in={amount}")
        out = r["amount_out"]
        print("the swap would fail" if out is None else
              (f"you receive {fmt_units(out, dec)} tokens" if a.dir == "buy" else f"you receive {fmt_art(out)}"))
    # ---- writes
    elif n == "token-create":
        p = {"name": a.name, "symbol": a.symbol, "decimals": a.decimals,
             "supply": parse_units(a.supply, a.decimals, a.units), "mintable": a.mintable}
        if a.max_supply is not None:
            p["max_supply"] = parse_units(a.max_supply, a.decimals, a.units)
        if a.uri:
            p["uri"] = a.uri
        return c.tx("token_create", p, c.params["TOKEN_CREATE_FEE"])
    elif n in ("token-transfer", "token-mint"):
        key = n.replace("-", "_")
        return c.tx(key, {"asset": a.asset, "to": resolve_to(c, a.to), "amount": _units(c, a)})
    elif n == "token-burn":
        return c.tx("token_burn", {"asset": a.asset, "amount": _units(c, a)})
    elif n == "collection-create":
        p = {"name": a.name, "symbol": a.symbol}
        if a.max_supply is not None:
            p["max_supply"] = a.max_supply
        if a.royalty_bps:
            p["royalty_bps"] = a.royalty_bps
        if a.closed:
            p["mintable"] = False
        if a.base_uri:
            p["base_uri"] = a.base_uri
        if a.provenance:
            p["provenance"] = a.provenance
        return c.tx("collection_create", p, c.params["COLLECTION_CREATE_FEE"])
    elif n == "item-mint":
        p = {"collection": a.collection, "to": a.to, "uri": a.uri}
        if a.sha256:
            p["sha256"] = a.sha256
        return c.tx("item_mint", p, c.params["ITEM_MINT_FEE"])
    elif n == "item-transfer":
        return c.tx("item_transfer", {"collection": a.collection, "token": int(a.token), "to": resolve_to(c, a.to)})
    elif n == "item-burn":
        return c.tx("item_burn", {"collection": a.collection, "token": int(a.token)})
    elif n == "list-item":
        p = {"kind": "item", "collection": a.collection, "token": int(a.token), "price": parse_art(a.price)}
        if a.expires:
            p["expires"] = a.expires
        return c.tx("listing_create", p)
    elif n == "list-token":
        dec = c.token(a.asset)["decimals"]
        p = {"kind": "token", "asset": a.asset, "qty": parse_units(a.qty, dec, a.units), "price": parse_art(a.price)}
        if a.expires:
            p["expires"] = a.expires
        return c.tx("listing_create", p)
    elif n == "listing-cancel":
        return c.tx("listing_cancel", {"listing": a.listing})
    elif n == "buy":
        li = c.get(f"/market/listing/{a.listing}")
        return c.tx("listing_buy", {"listing": a.listing}, li["price"])
    elif n == "auction-create":
        return c.tx("auction_create", {"collection": a.collection, "token": int(a.token), "reserve": parse_art(a.reserve),
                                       "duration": int(a.duration), "min_increment_bps": a.increment_bps})
    elif n == "list-nft":
        p = {"kind": "artnft", "nft": a.nft, "price": parse_art(a.price)}
        if a.expires:
            p["expires"] = a.expires
        return c.tx("listing_create", p)
    elif n == "auction-nft":
        return c.tx("auction_create", {"nft": a.nft, "reserve": parse_art(a.reserve), "duration": int(a.duration),
                                       "min_increment_bps": a.increment_bps})
    elif n in ("name-register", "name-renew"):
        info = c.get(f"/name/{_nm(a.name)}")
        years = int(a.years)
        return c.tx(n.replace("-", "_"), {"name": _nm(a.name), "years": years}, info["yearly_price"] * years)
    elif n == "name-transfer":
        return c.tx("name_transfer", {"name": _nm(a.name), "to": resolve_to(c, a.to)})
    elif n == "name-primary":
        return c.tx("name_set_primary", {"name": "" if a.clear else _nm(a.name)})
    elif n == "list-name":
        return c.tx("listing_create", {"kind": "name", "name": _nm(a.name), "price": parse_art(a.price), "expires": a.expires})
    elif n == "auction-name":
        return c.tx("auction_create", {"name": _nm(a.name), "reserve": parse_art(a.reserve), "duration": int(a.duration),
                                       "min_increment_bps": a.increment_bps})
    elif n in ("msig-deposit", "msig-propose", "lock-create", "htlc-create"):
        amount = parse_units(a.amount, c.token(a.asset)["decimals"], a.units) if a.asset else parse_art(a.amount)
        art = 0 if a.asset else amount
        p = {"amount": amount}
        if a.asset:
            p["asset"] = a.asset
        if n == "msig-deposit":
            p["msig"] = a.msig
            return c.tx("msig_deposit", p, art)
        if n == "msig-propose":
            p.update(msig=a.msig, to=resolve_to(c, a.to))
            return c.tx("msig_propose", p)
        p["to"] = resolve_to(c, a.to)
        if n == "lock-create":
            p.update(start=a.start, end=a.end)
            if a.cliff is not None:
                p["cliff"] = a.cliff
            return c.tx("lock_create", p, art)
        p.update(hash=a.hash, timeout=a.timeout)
        return c.tx("htlc_create", p, art)
    elif n == "msig-create":
        return c.tx("msig_create", {"owners": [resolve_to(c, o) for o in a.owners], "threshold": a.threshold})
    elif n in ("msig-approve", "msig-cancel"):
        return c.tx(n.replace("-", "_"), {"proposal": a.proposal})
    elif n == "lock-claim":
        return c.tx("lock_claim", {"lock": a.lock})
    elif n == "htlc-claim":
        return c.tx("htlc_claim", {"htlc": a.htlc, "preimage": a.preimage.lower()})
    elif n == "htlc-refund":
        return c.tx("htlc_refund", {"htlc": a.htlc})
    elif n == "multisend-art":
        lim = int(c.params.get("MAX_BATCH_ITEMS", 100))

        def art_out(e):
            if len(e) != 2:
                raise SystemExit(f"multisend-art line needs: address amount: {' '.join(e)}")
            return {"to": resolve_to(c, e[0]), "amount": parse_art(e[1])}
        entries = [art_out(e) for e in read_lines(a.file)]
        return send_batches(c, "art_multisend", entries, lambda ch: {"outputs": ch}, lim,
                            amount=lambda ch: sum(o["amount"] for o in ch))
    elif n == "bid":
        amt = parse_art(a.amount)
        return c.tx("auction_bid", {"auction": a.auction, "amount": amt}, amt)
    elif n == "settle":
        return c.tx("auction_settle", {"auction": a.auction})
    elif n == "auction-cancel":
        return c.tx("auction_cancel", {"auction": a.auction})
    elif n == "order":
        dec = c.token(a.asset)["decimals"]
        qty, price = parse_units(a.qty, dec, a.units), parse_art(a.price)
        p = {"asset": a.asset, "side": a.side, "price": price, "qty": qty}
        if a.tif != "gtc":
            p["tif"] = a.tif
        if a.expires:
            p["expires"] = a.expires
        return c.tx("order_place", p, _order_lock(c, a.asset, a.side, price, qty))
    elif n == "order-cancel":
        return c.tx("order_cancel", {"order": a.order})
    elif n in ("pool-create", "pool-add"):
        dec = c.token(a.asset)["decimals"]
        art = parse_art(a.art)
        p = {"asset": a.asset, "token_amount": parse_units(a.tokens, dec, a.units), "art": art}
        if n == "pool-add":
            p["min_lp"] = a.min_lp
        return c.tx(n.replace("-", "_"), p, art)
    elif n == "pool-remove":
        return c.tx("pool_remove", {"asset": a.asset, "lp": int(a.lp), "min_token": a.min_token,
                                    "min_art": parse_art(a.min_art)})
    elif n == "swap":
        dec = c.token(a.asset)["decimals"]
        if a.dir == "buy":
            amount_in, min_out = parse_art(a.amount), parse_units(a.min_out, dec, a.units)
        else:
            amount_in, min_out = parse_units(a.amount, dec, a.units), parse_art(a.min_out)
        return c.tx("pool_swap", {"asset": a.asset, "dir": a.dir, "amount_in": amount_in, "min_out": min_out},
                    amount_in if a.dir == "buy" else 0)
    elif n == "sale-open":
        p = {"collection": a.collection, "open": True, "price": parse_art(a.price), "start": a.start, "end": a.end,
             "per_address": a.per_address, "per_tx": a.per_tx}
        if a.allowlist:
            p["allowlist"] = a.allowlist.lower()
        return c.tx("collection_sale", p)
    elif n == "sale-close":
        return c.tx("collection_sale", {"collection": a.collection, "open": False})
    elif n == "public-mint":
        col = c.get(f"/collection/{a.collection}")
        if not col.get("sale"):
            raise SystemExit("error: this collection has no open public mint")
        qty = int(a.qty)
        p = {"collection": a.collection, "qty": qty}
        if col["sale"].get("allowlist"):
            if not a.proofs:
                raise SystemExit("error: this mint has an allowlist: pass --proofs <file from `allowlist`>")
            with open(a.proofs) as f:
                proofs = json.load(f)
            me = c.w["address"] if c.w else ""
            if me not in proofs.get("proofs", {}):
                raise SystemExit(f"error: {me} is not in {a.proofs}")
            if proofs.get("root") != col["sale"]["allowlist"]:
                raise SystemExit("error: the proofs file was made for a different allowlist")
            p["proof"] = proofs["proofs"][me]
        return c.tx("public_mint", p, col["sale"]["price"] * qty)
    elif n == "fairs":
        r = c.get(f"/fairs?status={a.status.replace(' ', '%20')}&sort={a.sort}&limit={a.limit}")
        for f in r["fairs"]:
            x = f["fair"]
            print(f"{f['id']}  {f['symbol']:<8} {x['status']:<11} {x['progress_bps'] / 100:6.2f}%  "
                  f"{x['minted']}/{x['mints']} lots  {x['minters']} minters  price {fmt_units(x['price'], 8)} ART  {f['name']}")
        print(f"{r['total']} fair mints")
        return 0
    elif n == "fair":
        print(json.dumps(c.get(f"/fair/{a.asset}"), indent=2))
        return 0
    elif n == "fair-create":
        u = lambda v: parse_units(v, a.decimals, a.units)
        p = {"name": a.name, "symbol": a.symbol, "decimals": a.decimals, "per_mint": u(a.per_mint), "mints": int(a.mints),
             "price": parse_art(a.price), "per_tx": a.per_tx, "per_block": a.per_block, "per_address": a.per_address,
             "start": a.start, "end": a.end}
        for k, v in (("uri", a.uri), ("premine", u(a.premine)), ("premine_unlock", a.premine_unlock),
                     ("pool_tokens", u(a.pool_tokens)), ("pool_bps", a.pool_bps)):
            if v:
                p[k] = v
        return c.tx("token_fair_create", p)
    elif n == "fair-mint":
        f = c.get(f"/fair/{a.asset}")["fair"]
        if f["status"] != "live":
            raise SystemExit(f"error: this fair mint is {f['status']}")
        return c.tx("token_fair_mint", {"asset": a.asset, "qty": int(a.qty)}, f["price"] * int(a.qty))
    elif n == "fair-close":
        return c.tx("token_fair_close", {"asset": a.asset})
    elif n == "fair-unlock":
        return c.tx("token_fair_unlock", {"asset": a.asset})
    elif n == "mint-batch":
        lim = int(c.params.get("MAX_BATCH_ITEMS", 100))

        def item(e):
            if len(e) not in (2, 3):
                raise SystemExit(f"mint-batch line needs: address uri [sha256]: {' '.join(e)}")
            d = {"to": e[0], "uri": e[1]}
            if len(e) == 3:
                d["sha256"] = e[2]
            return d
        entries = [item(e) for e in read_lines(a.file)]
        return send_batches(c, "item_mint_batch", entries, lambda ch: {"collection": a.collection, "items": ch}, lim)
    elif n == "transfer-batch":
        lim = int(c.params.get("MAX_BATCH_ITEMS", 100))

        def mv(e):
            if len(e) != 3 or not e[1].isdigit():
                raise SystemExit(f"transfer-batch line needs: collection item-number address: {' '.join(e)}")
            return {"collection": e[0], "token": int(e[1]), "to": e[2]}
        entries = [mv(e) for e in read_lines(a.file)]
        return send_batches(c, "item_transfer_batch", entries, lambda ch: {"items": ch}, lim)
    elif n == "multisend":
        lim = int(c.params.get("MAX_BATCH_ITEMS", 100))
        dec = c.token(a.asset)["decimals"]

        def out(e):
            if len(e) != 2:
                raise SystemExit(f"multisend line needs: address amount: {' '.join(e)}")
            return {"to": e[0], "amount": parse_units(e[1], dec, a.units)}
        entries = [out(e) for e in read_lines(a.file)]
        return send_batches(c, "token_multisend", entries, lambda ch: {"asset": a.asset, "outputs": ch}, lim)
    return 0


def main(argv=None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
