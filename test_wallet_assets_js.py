"""The web wallet's Assets tab, cross-checked against the Python reference (needs node >= 18).

  * pure helpers (decimal parsing, memo serialisation with big integers, order lock) must match Python exactly;
  * every action the wallet can build is built by the wallet's own JavaScript against a REAL node (REST), signed by
    the Python wallet and then accepted by the consensus rules, with a byte-identical memo.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.core import constants as C
from artcoin.core.units import ARTOSHI
from artcoin.network.node import create_node
from test_assets import Env, URI

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(HERE, "wallet", "artcoin-wallet.html")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def wallet_js(tmp_path) -> str:
    """The assets part of the wallet script: pure helpers + the ASSET_ACTIONS builders (no DOM)."""
    s = open(HTML, encoding="utf-8").read()
    a, b = s.index("// ASSETS-CORE-BEGIN"), s.index("function assetEl(")
    path = str(tmp_path / "assets_core.js")
    prelude = "const $ = () => null; const getNodeUrl = () => process.env.NODE_URL;\n"
    open(path, "w", encoding="utf-8").write(prelude + s[a:b])
    return path


def run_js(core, body: str, env=None) -> str:
    runner = os.path.join(os.path.dirname(core), "runner.js")
    code = open(core, encoding="utf-8").read()
    open(runner, "w", encoding="utf-8").write(code + f"\n(async () => {{ {body} }})().catch(e => {{ console.error(e); process.exit(1); }});\n")
    r = subprocess.run(["node", runner], capture_output=True, text=True, timeout=60, env=dict(os.environ, **(env or {})))
    assert r.returncode == 0, r.stderr
    return r.stdout


@needs_node
def test_pure_helpers_match_python(tmp_path):
    from artcoin.assets_cli import fmt_units, parse_units
    from artcoin.wallet.wallet import Wallet
    core = wallet_js(tmp_path)
    dec_cases = [("12.5", 2), ("0", 0), ("7", 0), ("0.00000001", 8), ("1000000000000", 18), ("3.14159", 6), ("0.1", 1)]
    out = run_js(core, "const r=[]; for (const [s,d] of " + json.dumps(dec_cases) +
                       ") r.push([parseDec(s,d).toString(), fmtUnits(parseDec(s,d), d)]); console.log(JSON.stringify(r));")
    for (s, d), (units, text) in zip(dec_cases, json.loads(out)):
        assert int(units) == parse_units(s, d, False) and text == fmt_units(int(units), d)
    for bad in ("1.234", "-1", "1e3", "", " ", "1,5", "abc"):
        out = run_js(core, f"try {{ parseDec({json.dumps(bad)}, 2); console.log('NO'); }} catch (e) {{ console.log('ERR'); }}")
        assert out.strip() == "ERR", bad
    payload = {"zeta": "x", "alpha": 10 ** 30 + 7, "mid": True, "n": 5, "s": "\u0410rt \"q\"", "big": 2 ** 100, "z": False}
    marked = {k: ({"$big": str(v)} if isinstance(v, int) and not isinstance(v, bool) and v > 2 ** 53 else v)
              for k, v in payload.items()}
    js_obj = ("const o = " + json.dumps(marked) + "; for (const k in o) if (o[k] && o[k].$big) o[k] = BigInt(o[k].$big); "
              "console.log(memoJson(o));")
    assert run_js(core, js_obj).strip() == Wallet._j(payload)
    # lists (the ring / s lists of a shield withdrawal) serialise exactly like Python's json.dumps(sort_keys, compact)
    with_lists = {"ring": [0, 3, 7, 12], "s": ["ab" * 32, "cd" * 32], "denom": 100000000, "to": "ART1x", "e": [], "flag": [True, False]}
    assert run_js(core, "console.log(memoJson(" + json.dumps(with_lists) + "));").strip() == Wallet._j(with_lists)
    cases = [(1000, 2 * ARTOSHI, 2), (333, 3 * ARTOSHI + 1, 2), (10 ** 24, 12345, 18), (7, 10 ** 15, 0)]
    out = run_js(core, "console.log(JSON.stringify(" + json.dumps(cases) +
                       ".map(([q,p,d]) => orderLock(BigInt(q), BigInt(p), d, 20).toString())));")
    for (q, p, d), got in zip(cases, json.loads(out)):
        assert int(got) == -(-(q * p) // 10 ** d) + C.MAX_FILLS_PER_ORDER


@pytest.fixture
def live(tmp_path):
    e = Env()
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield e, f"http://127.0.0.1:{server.server_port}", wallet_js(tmp_path)
    server.shutdown()


@needs_node
def test_every_wallet_action_is_built_by_javascript_and_accepted_by_consensus(live):
    e, url, core = live
    seen = []

    def go(wallet, action, values):
        built = json.loads(run_js(core, f"const b = await ASSET_ACTIONS.{action}.build({json.dumps(values)}); "
                                        "console.log(JSON.stringify({type: b.type, memo: memoJson(b.memo), amount: b.amount.toString()}));",
                                  {"NODE_URL": url}).strip().splitlines()[-1])
        tx = wallet.asset_tx(e.bc, built["type"], json.loads(built["memo"]), int(built["amount"]))
        assert tx.memo == built["memo"], "the wallet's memo is not byte-identical to the Python serialisation"
        e.step([tx])
        seen.append(built["type"])
        return built

    a, b, c = e.alice, e.bob, e.carol
    go(a, "token_create", {"name": "Gold", "symbol": "GLD", "decimals": "2", "supply": "1000", "mintable": "true",
                           "max_supply": "5000", "uri": ""})
    gld = list(e.bc.assets.t["tokens"])[0]
    assert e.bc.assets.bal(gld, a.address) == 100_000
    go(a, "token_transfer", {"asset": gld, "to": b.address, "amount": "250.5"})
    go(a, "token_mint", {"asset": gld, "to": a.address, "amount": "10"})
    go(b, "token_burn", {"asset": gld, "amount": "0.5"})
    go(a, "collection_create", {"name": "Gallery", "symbol": "GAL", "max_supply": "10", "royalty_bps": "300",
                                "closed": "false", "base_uri": ""})
    col = list(e.bc.assets.t["collections"])[0]
    go(a, "item_mint", {"collection": col, "to": b.address, "uri": URI, "sha256": ""})
    go(a, "item_mint", {"collection": col, "to": b.address, "uri": URI + "2", "sha256": ""})
    go(a, "item_mint", {"collection": col, "to": b.address, "uri": URI + "3", "sha256": ""})
    go(b, "item_transfer", {"collection": col, "token": "3", "to": c.address})
    go(c, "item_burn", {"collection": col, "token": "3"})
    go(b, "list_item", {"collection": col, "token": "1", "price": "5", "expires": ""})
    lid = list(e.bc.assets.t["listings"])[0]
    go(c, "listing_buy", {"listing": lid})
    go(c, "list_item", {"collection": col, "token": "1", "price": "9", "expires": ""})
    go(c, "listing_cancel", {"listing": list(e.bc.assets.t["listings"])[0]})
    go(b, "list_token", {"asset": gld, "qty": "5", "price": "3", "expires": ""})
    go(b, "auction_create", {"collection": col, "token": "2", "reserve": "2", "duration": "8", "inc": "500"})
    aid = list(e.bc.assets.t["auctions"])[0]
    go(c, "auction_bid", {"auction": aid, "amount": "2.5"})
    go(a, "order_place", {"asset": gld, "side": "sell", "price": "2", "qty": "100", "tif": "gtc", "expires": ""})
    go(c, "order_place", {"asset": gld, "side": "buy", "price": "1.5", "qty": "20", "tif": "gtc", "expires": ""})
    oid = [k for k, o in e.bc.assets.t["orders"].items() if o["owner"] == c.address][0]
    go(c, "order_cancel", {"order": oid})
    go(a, "pool_create", {"asset": gld, "tokens": "100", "art": "20"})
    go(b, "pool_swap", {"asset": gld, "dir": "buy", "amount": "1", "min_out": ""})
    go(b, "pool_swap", {"asset": gld, "dir": "sell", "amount": "2", "min_out": ""})
    go(a, "pool_add", {"asset": gld, "tokens": "10", "art": "3", "min_lp": ""})
    go(a, "pool_remove", {"asset": gld, "lp": "1000", "min_token": "", "min_art": ""})
    while e.bc.height + 1 < e.bc.assets.t["auctions"][aid]["end"]:
        e.step([])
    go(a, "auction_settle", {"auction": aid})
    go(b, "token_transfer", {"asset": gld, "to": a.address, "amount": "1"})
    # an auction without bids can be cancelled
    go(a, "item_mint", {"collection": col, "to": a.address, "uri": URI + "4", "sha256": ""})
    go(a, "auction_create", {"collection": col, "token": "4", "reserve": "2", "duration": "8", "inc": "500"})
    go(a, "auction_cancel", {"auction": list(e.bc.assets.t["auctions"])[0]})
    # rules v6: public mint, batch mint, batch transfer, multisend
    go(a, "collection_create", {"name": "Drops", "symbol": "DRP", "max_supply": "20", "royalty_bps": "",
                                "closed": "false", "base_uri": "ipfs://drops/"})
    drp = [k for k, cl in e.bc.assets.t["collections"].items() if cl["symbol"] == "DRP"][0]
    go(a, "collection_sale", {"collection": drp, "price": "1.5", "start": "0", "end": "0", "per_address": "3", "per_tx": "2"})
    go(b, "public_mint", {"collection": drp, "qty": "2"})
    assert e.bc.assets.t["items"][f"{drp}:2"] == {"owner": b.address, "uri": "ipfs://drops/2.json", "sha256": ""}
    go(a, "item_mint_batch", {"collection": drp, "lines": f"{c.address} {URI}/x\n{a.address} {URI}/y {'ab' * 32}\n"})
    go(b, "item_transfer_batch", {"lines": f"{drp} 1 {c.address}\n{drp} 2 {a.address}"})
    assert e.bc.assets.t["items"][f"{drp}:1"]["owner"] == c.address
    go(a, "token_multisend", {"asset": gld, "lines": f"{b.address} 1.25\n{c.address} 2"})
    go(a, "collection_sale_close", {"collection": drp})
    assert "sale" not in e.bc.assets.t["collections"][drp]
    # rules v7: ArtNFTs (from mining) in a fixed-price listing and an auction
    m = e.miner
    mine = sorted(n.nft_id for n in e.bc.nfts.values() if n.owner == m.address and not n.staked_to)
    assert len(mine) >= 2
    go(m, "list_nft", {"nft": mine[0], "price": "4", "expires": ""})
    lid = [k for k, li in e.bc.assets.t["listings"].items() if li.get("nft") == mine[0]][0]
    assert e.bc.nfts[mine[0]].owner != m.address            # held by the chain while for sale
    go(a, "listing_buy", {"listing": lid})
    assert e.bc.nfts[mine[0]].owner == a.address
    go(m, "auction_nft", {"nft": mine[1], "reserve": "2", "duration": "8", "inc": "500"})
    aid = [k for k, au in e.bc.assets.t["auctions"].items() if au.get("nft") == mine[1]][0]
    go(m, "auction_cancel", {"auction": aid})
    assert e.bc.nfts[mine[1]].owner == m.address
    from artcoin.core.models import ASSET_ACTION_TYPES
    # the shield pool and the staking pools need ring signatures: they are built by the Python CLI/library only (docs/22, docs/24)
    from artcoin.core.models import SHIELD_ACTION_TYPES, SPOOL_ACTION_TYPES
    # ArtNames are bought and managed in a separate name app and the CLI, not in the wallet (the wallet only pays to them)
    name_types = {"name_register", "name_renew", "name_transfer", "name_set_primary"}
    # vaults and ART multisend (rules v9) are built by the asset command line and the pool, not the wallet (yet)
    name_types |= {"msig_create", "msig_deposit", "msig_propose", "msig_approve", "msig_cancel", "lock_create",
                   "lock_claim", "htlc_create", "htlc_claim", "htlc_refund", "art_multisend"}
    # fair mints (rules v11) are built by apps through the SDK and by the asset command line, not the web wallet
    name_types |= {"token_fair_create", "token_fair_mint", "token_fair_close", "token_fair_unlock"}
    missing = set(ASSET_ACTION_TYPES) - set(SHIELD_ACTION_TYPES) - set(SPOOL_ACTION_TYPES) - name_types - set(seen)
    assert not missing, missing


@needs_node
def test_wallet_assets_ui_is_xss_safe_and_has_no_new_network_origin():
    html = open(HTML, encoding="utf-8").read()
    a, b = html.index("// ASSETS-CORE-BEGIN"), html.index("async function loadBook()")
    block = html[a:html.index("\n}\n", b) + 3]
    assert "innerHTML" not in block and "outerHTML" not in block and "document.write" not in block and "eval(" not in block
    assert "<script src=" not in html and "connect-src 'self' https: http://localhost:* http://127.0.0.1:*;" in html   # (L4; an IPv6 literal is not valid in CSP: browsers ignore it)
