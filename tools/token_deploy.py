#!/usr/bin/env python3
"""ArtCoin token tool: deploy (create) a token on the chain, list / inspect tokens, transfer and mint them.

A token is a native asset: there is no smart contract to write or audit. `create` sends ONE signed action (`token_create`) that every node applies
identically; the creator receives the whole initial supply. Amounts are given in WHOLE TOKENS (e.g. 1000 or 12.5); the tool converts them to the token's
smallest units (x 10^decimals), which is what the chain stores.

  # deploy: 1,000,000 MTK with 8 decimals, fixed supply (nobody can ever mint more)
  python3 tools/token_deploy.py create --wallet run/node1/miner1.json --node http://127.0.0.1:5001 \\
          --name "My Token" --symbol MTK --supply 1000000 --decimals 8

  # a mintable token (the creator can mint more later, up to --max-supply)
  python3 tools/token_deploy.py create --wallet W.json --node URL --name "Game Gold" --symbol GOLD --supply 1000 --mintable --max-supply 1000000000

  python3 tools/token_deploy.py list    --node URL [--creator ART1...]
  python3 tools/token_deploy.py info    MTK|<token id> --node URL
  python3 tools/token_deploy.py transfer MTK --to ART1... --amount 250.5 --wallet W.json --node URL
  python3 tools/token_deploy.py mint    GOLD --to ART1... --amount 500 --wallet W.json --node URL        (mintable tokens, creator only)

Rules (core/assets.py): symbol 1-8 characters A-Z / 0-9; name 1-32 characters (letters, digits, punctuation, Cyrillic), single spaces; decimals 0-18;
supply <= 10^30 smallest units; a token that is not mintable needs a positive supply; at most 20 tokens per creator; some words are reserved.
Native assets switch on at C.ASSETS_ACTIVATION_HEIGHT (testnet: block 1,100, mainnet: block 105,000).
Creating a token costs only the ordinary network fee (the wallet needs a little ART)."""
import argparse
import decimal
import json
import os
import sys
import time
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from artcoin.branding import print_banner                      # noqa: E402
from artcoin.core import assets as A, constants as C           # noqa: E402  (the SAME rules the nodes apply)
from artcoin.core.security import is_valid_address             # noqa: E402
from artcoin.validator import standalone as S                  # noqa: E402  (api(), submit_action(): sign + POST /tx/receive)

decimal.getcontext().prec = 80          # supplies go up to 10^30 smallest units
DEFAULT_NODE = "http://127.0.0.1:5001"


def die(msg, code=1):
    print(f"\n  ❌ {msg}\n")
    sys.exit(code)


def to_units(text, decimals, what):
    """Whole tokens ("12.5") -> smallest units (int), exactly."""
    try:
        d = Decimal(str(text).replace(",", "").strip())
    except decimal.InvalidOperation:
        die(f"{what}: '{text}' is not a number")
    if d < 0:
        die(f"{what} must not be negative")
    u = d.scaleb(decimals)
    if u != u.to_integral_value():
        die(f"{what}: this token has {decimals} decimal place(s), '{text}' has more")
    return int(u)


def fmt(units, decimals):
    s = format(Decimal(int(units)).scaleb(-decimals), "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return f"{int(s.split('.')[0]):,}" + (("." + s.split(".")[1]) if "." in s else "")


def load_wallet(path):
    if not path:
        die("--wallet FILE is required")
    try:
        w = S.load_wallet(path)
        assert w["address"] and w["private_key_hex"] and w["public_key_hex"]
        return w
    except Exception as e:
        die(f"cannot read wallet '{path}': {e}")


def node_state(node):
    st = S.api(node, "/stats")
    ass = S.api(node, "/assets/stats")
    if not st or "height" not in st or not ass or "active" not in ass:
        die(f"cannot read the node at {node} (is it running? is it up to date?)")
    return st, ass


def require_active(node):
    st, ass = node_state(node)
    if not ass["active"]:
        left = max(0, ass["activation_height"] - (st["height"] + 1))
        eta = left * float(st.get("block_time") or 600)
        die(f"Tokens are not active yet: they switch on at block {ass['activation_height']:,} (the node is at {st['height']:,}): "
            f"{left:,} block(s), about {eta / 60:.0f} min.")
    return st


def all_tokens(node, creator=None):
    out, off = [], 0
    while True:
        q = f"/tokens?limit=200&offset={off}" + (f"&creator={creator}" if creator else "")
        d = S.api(node, q)
        rows = d.get("tokens") or []
        out += rows
        off += len(rows)
        if not rows or off >= d.get("total", 0):
            return out


def resolve(node, ref):
    """A token id (hex) or a symbol -> the token record (a symbol must be unique, else give the id)."""
    ref = ref.strip()
    if len(ref) == 16 and all(c in "0123456789abcdef" for c in ref):
        t = S.api(node, f"/token/{ref}")
        if t and t.get("id"):
            return t
    hits = [t for t in all_tokens(node) if t["symbol"] == ref.upper()]
    if len(hits) == 1:
        return S.api(node, f"/token/{hits[0]['id']}") or hits[0]
    if not hits:
        die(f"no token '{ref}' on this chain")
    die(f"{len(hits)} tokens use the symbol {ref.upper()}: use the token id: " + ", ".join(t["id"] for t in hits))


def wait_for(pred, seconds, what):
    t0 = time.time()
    while time.time() - t0 < seconds:
        r = pred()
        if r:
            return r
        time.sleep(3)
    print(f"  ⏳ {what}: not seen after {seconds}s (the transaction may still be in the mempool: check again with `list`).")
    return None


def cmd_create(a):
    w = load_wallet(a.wallet)
    name, symbol = a.name, a.symbol.upper()
    if not A.valid_name(name):
        die("Invalid name: 1-32 characters, letters / digits / punctuation / Cyrillic, no leading, trailing or double spaces")
    if not A.valid_symbol(symbol):
        die("Invalid symbol: 1-8 characters, A-Z and 0-9 only")
    bad = A.reserved_problem(name, symbol)
    if bad:
        die(bad)
    if not (0 <= a.decimals <= C.MAX_TOKEN_DECIMALS):
        die(f"decimals must be 0-{C.MAX_TOKEN_DECIMALS}")
    if a.uri and not A.valid_uri(a.uri):
        die("Invalid uri: ipfs://..., ar://... or https://... (ASCII, no spaces)")
    supply = to_units(a.supply, a.decimals, "supply")
    if supply > C.MAX_TOKEN_SUPPLY:
        die(f"supply is too large (at most 10^30 smallest units = {fmt(C.MAX_TOKEN_SUPPLY, a.decimals)} tokens)")
    if not a.mintable and supply == 0:
        die("A token that is not mintable needs a positive supply (or add --mintable)")
    payload = {"name": name, "symbol": symbol, "decimals": a.decimals, "supply": supply, "mintable": bool(a.mintable)}
    max_supply = supply
    if a.max_supply is not None:
        if not a.mintable:
            die("--max-supply only makes sense with --mintable (a fixed token's maximum is its supply)")
        max_supply = to_units(a.max_supply, a.decimals, "max-supply")
        if not (supply <= max_supply <= C.MAX_TOKEN_SUPPLY):
            die("max-supply must be at least the initial supply and at most 10^30 smallest units")
        payload["max_supply"] = max_supply
    elif a.mintable:
        max_supply = C.MAX_TOKEN_SUPPLY
    if a.uri:
        payload["uri"] = a.uri

    st = require_active(a.node)
    info = S.api(a.node, f"/address/{w['address']}")
    if not info or "chain_id" not in info:
        die("cannot read your account from the node")
    mine = [t for t in all_tokens(a.node, w["address"])]
    if len(mine) >= C.MAX_TOKENS_PER_CREATOR:
        die(f"this wallet already created {len(mine)} tokens: the limit is {C.MAX_TOKENS_PER_CREATOR} per creator")
    if any(t["symbol"] == symbol for t in all_tokens(a.node)):
        print(f"  ⚠️  another token already uses the symbol {symbol}: symbols are NOT unique, people will tell them apart by the id.")

    print(f"\n  Deploy a token on chain {info['chain_id']}\n")
    print(f"    Name      : {name}\n    Symbol    : {symbol}\n    Decimals  : {a.decimals}")
    print(f"    Supply    : {fmt(supply, a.decimals)} {symbol}  (all of it goes to {w['address']})")
    print("    Mintable  : " + (f"yes, up to {fmt(max_supply, a.decimals)} {symbol}: only the creator can mint" if a.mintable
                                else "no: the supply is final for ever"))
    if a.uri:
        print(f"    URI       : {a.uri}")
    print(f"    Fee       : the network fee only (about {S.MIN_TX_FEE / 1e8:.5f} ₳ or a little more)\n")
    if a.dry_run:
        print("  (dry run: nothing was sent)\n  memo = " + S._j(payload) + "\n")
        return
    if not a.yes and input("  Deploy it? This cannot be undone [y/n]: ").strip().lower() != "y":
        die("cancelled", 0)
    ok, msg = S.submit_action(a.node, w, "token_create", None, 0, S._j(payload))
    if not ok:
        die(f"the node refused it: {msg}")
    print("  ✅ submitted: it is part of the chain when the next block is mined.")
    if a.no_wait:
        return
    h0 = st["height"]
    tok = wait_for(lambda: next((t for t in all_tokens(a.node, w["address"]) if t["symbol"] == symbol and t["created"] > h0), None),
                   a.wait, "waiting for the block")
    if tok:
        print(f"\n  🎉 Token deployed in block {tok['created']:,}\n")
        print(f"    id      : {tok['id']}\n    symbol  : {tok['symbol']}   decimals: {tok['decimals']}   supply: {fmt(tok['supply'], tok['decimals'])}")
        print(f"\n  Send some:   python3 tools/token_deploy.py transfer {tok['id']} --to ART1... --amount 100 --wallet {a.wallet} --node {a.node}")
        print(f"  Look at it:  python3 tools/token_deploy.py info {tok['id']} --node {a.node}      (or the explorer's Assets page)\n")


def cmd_list(a):
    rows = all_tokens(a.node, a.creator)
    print(f"\n  {len(rows)} token(s)\n")
    for t in rows:
        print(f"  {t['id']}  {t['symbol']:<8} {t['name'][:28]:<28} supply {fmt(t['supply'], t['decimals']):>22}  dec {t['decimals']:>2}  "
              f"{'mintable' if t['mintable'] else 'fixed':<8} block {t['created']:,}")
    print()


def cmd_info(a):
    t = resolve(a.node, a.token)
    d = t["decimals"]
    print(f"\n  {t['name']} ({t['symbol']})   id {t['id']}\n  creator   : {t['creator']}\n  created   : block {t['created']:,}")
    print(f"  decimals  : {d}\n  supply    : {fmt(t['supply'], d)}   max {fmt(t['max_supply'], d)}   {'mintable' if t['mintable'] else 'fixed supply'}")
    if t.get("uri"):
        print(f"  uri       : {t['uri']}")
    print(f"  holders   : {t.get('holders', '?')}" + ("   (has an AMM pool)" if t.get("pool") else ""))
    for h in (t.get("top_holders") or [])[:10]:
        print(f"      {h['address']}  {fmt(h['balance'], d)}")
    print()


def _action(a, tx_type, verb):
    w = load_wallet(a.wallet)
    require_active(a.node)
    t = resolve(a.node, a.token)
    if not is_valid_address(a.to):
        die("--to is not a valid ArtCoin address (checksum)")
    units = to_units(a.amount, t["decimals"], "amount")
    if units <= 0:
        die("amount must be positive")
    if tx_type == "token_mint":
        if not t["mintable"]:
            die(f"{t['symbol']} is not mintable")
        if t["creator"] != w["address"]:
            die("only the creator can mint")
    print(f"\n  {verb} {fmt(units, t['decimals'])} {t['symbol']}  ({t['id']})\n    to {a.to}")
    if not a.yes and input("  Continue [y/n]: ").strip().lower() != "y":
        die("cancelled", 0)
    ok, msg = S.submit_action(a.node, w, tx_type, None, 0, S._j({"asset": t["id"], "to": a.to, "amount": units}))
    if not ok:
        die(f"the node refused it: {msg}")
    print("  ✅ submitted: it takes effect when the next block is mined.\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="ArtCoin token tool", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, wallet=True):
        p.add_argument("--node", default=DEFAULT_NODE, help="node REST URL (default %(default)s); several: comma separated")
        if wallet:
            p.add_argument("--wallet", help="wallet JSON file of the account that signs")
        p.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    c = sub.add_parser("create", help="deploy a new token")
    common(c)
    c.add_argument("--name", required=True)
    c.add_argument("--symbol", required=True)
    c.add_argument("--supply", required=True, help="initial supply in whole tokens (e.g. 1000000)")
    c.add_argument("--decimals", type=int, default=8)
    c.add_argument("--mintable", action="store_true", help="the creator may mint more later")
    c.add_argument("--max-supply", help="whole tokens; only with --mintable (default: the protocol maximum)")
    c.add_argument("--uri", default="", help="ipfs:// ar:// or https:// link to a logo / description")
    c.add_argument("--dry-run", action="store_true", help="validate and show the transaction, send nothing")
    c.add_argument("--no-wait", action="store_true")
    c.add_argument("--wait", type=int, default=180, help="seconds to wait for the block (default %(default)s)")
    c.set_defaults(fn=cmd_create)
    l = sub.add_parser("list", help="list tokens")
    common(l, wallet=False)
    l.add_argument("--creator")
    l.set_defaults(fn=cmd_list)
    i = sub.add_parser("info", help="show one token")
    common(i, wallet=False)
    i.add_argument("token", help="symbol or token id")
    i.set_defaults(fn=cmd_info)
    for name, txt in (("transfer", "send tokens"), ("mint", "mint more of a mintable token (creator only)")):
        p = sub.add_parser(name, help=txt)
        common(p)
        p.add_argument("token", help="symbol or token id")
        p.add_argument("--to", required=True)
        p.add_argument("--amount", required=True, help="whole tokens")
        p.set_defaults(fn=lambda a, n=name: _action(a, "token_" + n, "Transfer" if n == "transfer" else "Mint"))
    a = ap.parse_args(argv)
    print_banner("Token tool")
    a.fn(a)


if __name__ == "__main__":
    main()
