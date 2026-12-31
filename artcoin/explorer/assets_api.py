"""Read-only REST endpoints for the native assets (docs/21-assets.md): tokens, NFT collections, marketplace,
auctions, order book and AMM pools. Registered by `create_explorer`; all reads happen under the chain lock.

Number formats
  * ART amounts (`price`, `bid`, `locked_art`, `art`, `custody_art`, ...) are integer ARTOSHI (JSON numbers, they stay
    far below 2^53);
  * token quantities (`supply`, `balance`, `qty`, `rem`, `token`, `lp`, ...) can reach 10^30, which a JavaScript number
    cannot hold, so they are returned as DECIMAL STRINGS of smallest units. Use `decimals` to format them.
"""
from flask import jsonify, redirect, request

from ..core import constants as C
from ..core.assets import is_custody


TOKEN_SORTS = ("newest", "holders", "liquidity", "market_cap")
MCAP_MIN_LIQUIDITY = 100 * 10 ** 8        # 100 ART in the pool before /tokens reports a market cap


def _q(x) -> str:
    return str(int(x))


def _token_out(tid: str, t: dict) -> dict:
    return {"id": tid, "creator": t["creator"], "name": t["name"], "symbol": t["symbol"], "decimals": t["decimals"],
            "supply": _q(t["supply"]), "max_supply": _q(t["max_supply"]), "mintable": t["mintable"], "uri": t["uri"],
            "created": t["created"]}


def _collection_out(cid: str, c: dict) -> dict:
    return dict(c, id=cid)


def _item_out(key: str, it: dict) -> dict:
    col, _, n = key.partition(":")
    out = {"collection": col, "token": int(n), "owner": it["owner"], "uri": it["uri"], "sha256": it["sha256"]}
    if is_custody(it["owner"]):
        out["custody"] = it["owner"][len("custody:"):]        # id of the listing / auction that holds it
    return out


def _listing_out(lid: str, li: dict) -> dict:
    out = dict(li, id=lid)
    if "qty" in out:
        out["qty"] = _q(out["qty"])
    return out


def _order_out(oid: str, o: dict) -> dict:
    return {"id": oid, "owner": o["owner"], "asset": o["asset"], "side": o["side"], "price": o["price"],
            "rem": _q(o["rem"]), "locked_art": o["locked_art"], "expires": o["expires"], "seq": o["seq"]}


def _pool_out(tid: str, p: dict) -> dict:
    return {"asset": tid, "token": _q(p["token"]), "art": p["art"], "lp_total": _q(p["lp_total"]),
            "fee_bps": C.AMM_FEE_BPS, "minimum_liquidity": C.AMM_MINIMUM_LIQUIDITY}


def _page(args_int):
    return args_int("limit", 50, 1, 500), args_int("offset", 0, 0, 10 ** 9)


def amm_quote(pool: dict, direction: str, amount_in: int):
    """The exact consensus swap formula (core/amm.py) without changing anything. None = the swap would fail."""
    eff = amount_in * (10_000 - C.AMM_FEE_BPS)
    if direction == "buy":
        out = eff * pool["token"] // (pool["art"] * 10_000 + eff)
        return out if 1 <= out < pool["token"] else None
    out = eff * pool["art"] // (pool["token"] * 10_000 + eff)
    return out if 1 <= out < pool["art"] else None


def register(app, chain_ref, int_arg):
    def st():
        return chain_ref[0].assets.t

    def not_found(what):
        return jsonify({"error": f"{what} not found"}), 404

    @app.route("/assets")
    def assets_page():
        """The asset pages live in the main explorer (Tokens, Collections, Market, Exchange tabs)."""
        return redirect("/#/tokens", code=302)

    @app.route("/assets/stats")
    def assets_stats():
        bc = chain_ref[0]
        return jsonify({
            "active": bc.height + 1 >= C.ASSETS_ACTIVATION_HEIGHT,
            "activation_height": C.ASSETS_ACTIVATION_HEIGHT,
            "height": bc.height,
            "counts": bc.assets.counts(),
            "custody_art": bc.assets.custody_art(),
            "order_seq": bc.assets.meta("order_seq"),
        })

    @app.route("/assets/params")
    def assets_params():
        names = ("TOKEN_CREATE_FEE", "COLLECTION_CREATE_FEE", "ITEM_MINT_FEE", "MARKET_FEE_BPS", "ORDERBOOK_FEE_BPS",
                 "AMM_FEE_BPS", "AMM_MINIMUM_LIQUIDITY", "MAX_TOKEN_DECIMALS", "MAX_COLLECTION_SUPPLY",
                 "MAX_ROYALTY_BPS", "MAX_TOKENS_PER_CREATOR", "MAX_COLLECTIONS_PER_CREATOR", "MAX_LISTINGS_PER_ADDRESS",
                 "MAX_ORDERS_PER_ADDRESS", "MAX_FILLS_PER_ORDER", "MIN_FILL_QUOTE", "MAX_PRICE", "MIN_AUCTION_BLOCKS",
                 "MAX_AUCTION_BLOCKS", "AUCTION_EXTENSION_BLOCKS", "MAX_LISTING_BLOCKS", "NAME_MAX", "SYMBOL_MAX",
                 "URI_MAX", "ASSETS_ACTIVATION_HEIGHT", "MAX_BATCH_ITEMS", "MAX_BATCH_MEMO", "MAX_MINT_PER_TX",
                 "ARTNAME_MIN_LEN", "ARTNAME_MAX_LEN", "ARTNAME_YEAR_BLOCKS", "ARTNAME_GRACE_BLOCKS", "ARTNAME_MAX_YEARS",
                 "ARTNAME_PRICE_3", "ARTNAME_PRICE_4", "ARTNAME_PRICE_5", "ARTNAME_PRICE_6", "MSIG_MAX_OWNERS",
                 "MSIG_MAX_PROPOSALS", "MAX_LOCK_BLOCKS", "MAX_VAULTS_PER_ADDRESS", "ARTNAMES_ACTIVATION_HEIGHT",
                 "ARTNFT_TRANSFER_HEIGHT", "NAME_FEE_MINERS_BPS", "NAME_FEE_GRANTS_BPS", "NAME_FEE_WINDOW",
                 "GRANTS_ADDRESS", "MAX_ALLOWLIST_PROOF", "FAIR_MINT_ACTIVATION_HEIGHT", "FAIR_MAX_MINTS",
                 "FAIR_MAX_PER_TX", "FAIR_MAX_PER_BLOCK", "FAIR_MAX_CREATOR_BPS", "FAIR_FEE_BPS", "APP_FEE_MAX",
                 "APP_FEE_ACTIVATION_HEIGHT")
        out = {n: getattr(C, n) for n in names}
        out["MAX_TOKEN_SUPPLY"] = _q(C.MAX_TOKEN_SUPPLY)
        from artcoin.core.assets import APP_FEE_TYPES
        out["APP_FEE_TYPES"] = sorted(APP_FEE_TYPES)
        return jsonify(out)

    # -- shield pool (docs/22-shield-pool.md) ---------------------------------------------------------------
    @app.route("/shield/params")
    def shield_params():
        from ..governance.proposals import feature_problem
        bc = chain_ref[0]
        why = feature_problem(bc.governance, "shield_deposit", bc.height + 1)
        return jsonify({"active": feature_problem(bc.governance, "shield_withdraw", bc.height + 1) is None,
                        "deposits_open": why is None, "why": why,                 # governance switch (docs/28)
                        "governance": bool(C.FEATURE_GOVERNANCE),
                        "activation_height": C.SHIELD_ACTIVATION_HEIGHT,
                        "denominations": list(C.SHIELD_DENOMS), "ring_size": C.SHIELD_RING_SIZE,
                        "unshield_delay": C.UNSHIELD_DELAY})

    @app.route("/shield/pool")
    def shield_pool():
        t = st()["shield"]
        rows = []
        for d in C.SHIELD_DENOMS:
            c, sp = t.get(f"c:{d}", 0), t.get(f"s:{d}", 0)
            rows.append({"denom": d, "deposited": c, "withdrawn": sp, "unspent": c - sp,
                         "can_withdraw": c > sp,
                         # notes still IN the pool, not every note ever deposited: once a pool was emptied its old
                         # notes are provably spent, so 16 of them around one live note hide nothing
                         "anonymity_set": min(C.SHIELD_RING_SIZE, c - sp)})
        from ..core import private_cap
        bc_ = chain_ref[0]
        caps = private_cap.report(bc_.assets, bc_.height + 1)
        return jsonify({"denominations": rows, "custody_art": bc_.assets.custody_art(),
                        # one cap per product (cap null = no cap on this network); `private_cap` = the shield pool's (older clients)
                        "caps": caps, "private_cap": caps["shield"]})

    @app.route("/shield/notes/<int:denom>")
    def shield_notes(denom):
        if denom not in C.SHIELD_DENOMS:
            return not_found("Denomination")
        t = st()["shield"]
        # the notes a ring may use: `total`, `offset` count from `first` (rules v16: earlier notes were all spent)
        first, count = t.get(f"f:{denom}", 0), t.get(f"c:{denom}", 0)
        offset = int_arg("offset", 0, 0, 10 ** 9)
        limit = int_arg("limit", 500, 1, 2000)
        end = min(count, first + offset + limit)
        return jsonify({"denom": denom, "total": count - first, "first": first, "live": count - t.get(f"s:{denom}", 0),
                        "notes": [{"index": i, "pk": t[f"n:{denom}:{i}"]} for i in range(first + offset, end)]})

    # A wallet must not ask "is MY key image spent?": the question itself tells the node operator which image belongs to whom,
    # and he recognises the withdrawal when the image appears on the chain. It fetches the whole list and compares at home.
    _spent_cache = {}

    def _spent_list(table):
        bc = chain_ref[0]
        tip = bc.chain[-1].hash
        hit = _spent_cache.get(table)
        if hit is None or hit[0] != tip:
            rows = sorted((int(h), k[2:]) for k, h in list(st()[table].items()) if k.startswith("k:"))
            hit = _spent_cache[table] = (tip, rows)
        rows = hit[1]
        offset = int_arg("offset", 0, 0, 10 ** 9)
        limit = int_arg("limit", 2000, 1, 5000)
        return jsonify({"total": len(rows), "images": [i for _, i in rows[offset:offset + limit]]})

    @app.route("/shield/spent")
    def shield_spent_list():
        return _spent_list("shield")

    @app.route("/spool/spent")
    def spool_spent_list():
        return _spent_list("spool")

    @app.route("/shield/spent/<image>")
    def shield_spent(image):
        h = st()["shield"].get(f"k:{image}")
        return jsonify({"image": image, "spent": h is not None, "height": h})

    # -- shielded staking pools (docs/24-shielded-staking.md) -----------------------------------------------
    def _pool_row(v):
        from artcoin.core import spool
        t = st()["spool"]
        info = chain_ref[0].registry.get_info(v)
        shares = t.get(f"s:{v}", 0)
        return {"validator": v, "shares": shares, "price": spool.price(chain_ref[0].assets, v),
                "entry_price": spool.entry_price(chain_ref[0].assets, v), "queued": spool.v16(chain_ref[0].height + 1),
                "active_at": spool.active_at(chain_ref[0].height + 1), "waiting_shares": t.get(f"y:{v}", 0), "waiting_art": t.get(f"x:{v}", 0),
                "principal": t.get(f"a:{v}", 0), "reserve": t.get(f"r:{v}", 0), "streaming": t.get(f"t:{v}", 0),
                "stream_blocks_left": t.get(f"l:{v}", 0), "accepting": bool(info and not info.exited),
                "boost": info.nft_boost if info else None,
                "notes": {str(d): {"total": t.get(f"c:{v}:{d}", 0), "live": t.get(f"m:{v}:{d}", 0)} for d in C.SPOOL_DENOMS}}

    @app.route("/spool/params")
    def spool_params():
        from ..governance.proposals import feature_problem
        bc = chain_ref[0]
        why = feature_problem(bc.governance, "spool_deposit", bc.height + 1)
        return jsonify({"active": feature_problem(bc.governance, "spool_withdraw", bc.height + 1) is None,
                        "deposits_open": why is None, "why": why,
                        "governance": bool(C.FEATURE_GOVERNANCE),
                        "activation_height": C.SPOOL_ACTIVATION_HEIGHT, "denominations": list(C.SPOOL_DENOMS),
                        "queued": bc.height + 1 >= C.RULES_V16_HEIGHT, "budget_max": C.SPOOL_BUDGET_MAX,
                        "initial_price": C.SPOOL_INITIAL_PRICE, "ring_size": C.SHIELD_RING_SIZE, "stream_blocks": C.EPOCH_BLOCKS,
                        "unshield_delay": C.UNSHIELD_DELAY})

    @app.route("/spool/pools")
    def spool_pools():
        from artcoin.core import spool
        from artcoin.core import private_cap
        bc_ = chain_ref[0]
        return jsonify({"pools": [_pool_row(v) for v in spool.pool_list(bc_.assets)],
                        "cap": private_cap.report(bc_.assets, bc_.height + 1)["spool"]})

    @app.route("/spool/pool/<validator>")
    def spool_pool(validator):
        from artcoin.core import spool
        if validator not in spool.pool_list(chain_ref[0].assets):
            return not_found("Pool")
        return jsonify(_pool_row(validator))

    @app.route("/spool/notes/<validator>/<int:denom>")
    def spool_notes(validator, denom):
        if denom not in C.SPOOL_DENOMS:
            return not_found("Denomination")
        t = st()["spool"]
        first, count = t.get(f"f:{validator}:{denom}", 0), t.get(f"c:{validator}:{denom}", 0)
        offset = int_arg("offset", 0, 0, 10 ** 9)
        limit = int_arg("limit", 500, 1, 2000)
        end = min(count, first + offset + limit)
        return jsonify({"validator": validator, "denom": denom, "total": count - first, "first": first,
                        "live": t.get(f"m:{validator}:{denom}", 0),
                        "notes": [{"index": i, "pk": t[f"n:{validator}:{denom}:{i}"]} for i in range(first + offset, end)]})

    @app.route("/spool/waiting")
    def spool_waiting():
        """Deposits that wait for the next epoch settlement (rules v16): `active_at` = the block they join or come back in."""
        from artcoin.core import spool
        t = st()["spool"]
        first = t.get("qd", 0)
        offset = int_arg("offset", 0, 0, 10 ** 9)
        limit = int_arg("limit", 500, 1, 2000)
        rows = []
        for i in range(first + offset, min(t.get("qc", 0), first + offset + limit)):
            v, denom, pk, _sender, amount, height = t[f"q:{i}"].split("|")
            rows.append({"validator": v, "denom": int(denom), "pk": pk, "amount": int(amount), "height": int(height),
                         "active_at": spool.active_at(int(height))})
        return jsonify({"total": t.get("qc", 0) - first, "waiting": rows})

    @app.route("/spool/spent/<image>")
    def spool_spent(image):
        h = st()["spool"].get(f"k:{image}")
        return jsonify({"image": image, "spent": h is not None, "height": h})

    # -- tokens ---------------------------------------------------------------------------------------------
    @app.route("/tokens")
    def tokens():
        """Every token with its market facts. `sort` = newest (default) | holders | liquidity | market_cap.

        holders      addresses with a balance, not counting marketplace custody
        liquidity    ART (artoshi) in its AMM pool, 0 without a pool
        price        artoshi per whole token at the pool's spot price, null without a pool
        market_cap   artoshi, a decimal string; null unless the pool holds at least MCAP_MIN_LIQUIDITY ART, since a
                     price from a thin pool is easy to push around
        same_symbol  how many other tokens use the same symbol (case-insensitive): symbols are not unique, the id is
        """
        limit, offset = _page(int_arg)
        creator = request.args.get("creator")
        sort = request.args.get("sort", "newest")
        if sort not in TOKEN_SORTS:
            return jsonify({"error": "sort must be one of " + ", ".join(TOKEN_SORTS)}), 400
        s = st()
        holders = {}
        for k, v in s["bal"].items():
            tid, _, holder = k.partition(":")
            if v > 0 and not is_custody(holder):
                holders[tid] = holders.get(tid, 0) + 1
        symbols = {}
        for t in s["tokens"].values():
            symbols[t["symbol"].upper()] = symbols.get(t["symbol"].upper(), 0) + 1
        rows = []
        for k, v in s["tokens"].items():
            if creator and v["creator"] != creator:
                continue
            out = _token_out(k, v)
            p = s["pools"].get(k)
            price = p["art"] * 10 ** v["decimals"] // p["token"] if p and p["token"] > 0 else None
            mcap = (v["supply"] * p["art"] // p["token"] if p and p["token"] > 0 and p["art"] >= MCAP_MIN_LIQUIDITY
                    else None)
            out.update(fair=k in s["fair"], holders=holders.get(k, 0), liquidity=p["art"] if p else 0, price=price,
                       market_cap=None if mcap is None else _q(mcap), same_symbol=symbols[v["symbol"].upper()] - 1)
            rows.append((out, mcap))
        if sort == "holders":
            rows.sort(key=lambda r: (-r[0]["holders"], -r[0]["liquidity"], r[0]["id"]))
        elif sort == "liquidity":
            rows.sort(key=lambda r: (-r[0]["liquidity"], -r[0]["holders"], r[0]["id"]))
        elif sort == "market_cap":
            rows.sort(key=lambda r: (r[1] is None, -(r[1] or 0), -r[0]["holders"], r[0]["id"]))
        else:
            rows.sort(key=lambda r: (-r[0]["created"], r[0]["id"]))
        return jsonify({"total": len(rows), "sort": sort, "mcap_min_liquidity": MCAP_MIN_LIQUIDITY,
                        "tokens": [r[0] for r in rows[offset:offset + limit]]})

    @app.route("/token/<tid>")
    def token_detail(tid):
        t = st()["tokens"].get(tid)
        if t is None:
            return not_found("Token")
        holders = [(k.split(":", 1)[1], v) for k, v in st()["bal"].items() if k.startswith(tid + ":")]
        holders.sort(key=lambda kv: (-kv[1], kv[0]))
        pool = st()["pools"].get(tid)
        out = _token_out(tid, t)
        out["holders"] = len(holders)
        out["top_holders"] = [{"address": a, "balance": _q(v), "custody": is_custody(a)} for a, v in holders[:20]]
        out["pool"] = _pool_out(tid, pool) if pool else None
        return jsonify(out)

    @app.route("/assets/address/<addr>")
    def address_assets(addr):
        s = st()
        bal = []
        for k, v in s["bal"].items():
            tid, _, holder = k.partition(":")
            if holder == addr:
                t = s["tokens"][tid]
                bal.append({"asset": tid, "symbol": t["symbol"], "name": t["name"], "decimals": t["decimals"],
                            "balance": _q(v)})
        bal.sort(key=lambda r: r["symbol"])
        lp = [{"asset": k.split(":", 1)[0], "lp": _q(v)} for k, v in s["lp"].items() if k.endswith(":" + addr)]
        items = [_item_out(k, v) for k, v in s["items"].items() if v["owner"] == addr]
        return jsonify({
            "address": addr,
            "tokens": bal,
            "lp_shares": lp,
            "items": items,
            "created_tokens": [_token_out(k, v) for k, v in s["tokens"].items() if v["creator"] == addr],
            "created_collections": [_collection_out(k, v) for k, v in s["collections"].items() if v["creator"] == addr],
            "listings": [_listing_out(k, v) for k, v in s["listings"].items() if v["seller"] == addr],
            "auctions": [dict(v, id=k) for k, v in s["auctions"].items() if v["seller"] == addr],
            "bids": [dict(v, id=k) for k, v in s["auctions"].items() if v["bidder"] == addr],
            "orders": [_order_out(k, v) for k, v in s["orders"].items() if v["owner"] == addr],
        })

    # -- fair mints (rules v11, docs/21-assets.md section 2b) ---------------------------------------------------
    def _fair_out(tid: str, height: int) -> dict:
        s = st()
        f, t = s["fair"][tid], s["tokens"][tid]
        nxt = height + 1
        status = ("done" if f["done"] else "not started" if nxt < f["start"]
                  else "ended" if f["end"] and nxt >= f["end"] else "live")
        total = f["mints"] * f["per_mint"]
        minters = sum(1 for k in s["fmints"] if k.startswith(tid + ":"))
        out = _token_out(tid, t)
        out["fair"] = dict(f, status=status, remaining=f["mints"] - f["minted"],
                           progress_bps=f["minted"] * 10_000 // f["mints"], minters=minters,
                           # lots still free in the next block (others in the mempool may take them first)
                           room_next_block=0 if status != "live" else min(f["per_block"], f["mints"] - f["minted"]),
                           public_supply=_q(total), per_mint=_q(f["per_mint"]), pool_tokens=_q(f["pool_tokens"]),
                           locked=_q(f["locked"]))
        out["pool"] = _pool_out(tid, s["pools"][tid]) if tid in s["pools"] else None
        return out

    @app.route("/fairs")
    def fairs():
        """Fair mints. status = live (default) | not started | ended | done | all; sort = progress (default) | newest | minters."""
        limit, offset = _page(int_arg)
        want, sort = request.args.get("status", "live"), request.args.get("sort", "progress")
        if sort not in ("progress", "newest", "minters"):
            return jsonify({"error": "sort must be progress, newest or minters"}), 400
        h = chain_ref[0].height
        rows = [_fair_out(tid, h) for tid in st()["fair"]]
        if want != "all":
            rows = [r for r in rows if r["fair"]["status"] == want]
        key = {"progress": lambda r: (-r["fair"]["progress_bps"], -r["created"], r["id"]),
               "newest": lambda r: (-r["created"], r["id"]),
               "minters": lambda r: (-r["fair"]["minters"], -r["created"], r["id"])}[sort]
        rows.sort(key=key)
        return jsonify({"total": len(rows), "fairs": rows[offset:offset + limit]})

    @app.route("/fair/<tid>")
    def fair_detail(tid):
        if tid not in st()["fair"]:
            return not_found("Fair mint")
        return jsonify(_fair_out(tid, chain_ref[0].height))

    @app.route("/fair/<tid>/minted/<addr>")
    def fair_minted_by(tid, addr):
        """How many lots `addr` took from this fair mint (counts against its per_address limit)."""
        if tid not in st()["fair"]:
            return not_found("Fair mint")
        return jsonify({"asset": tid, "address": addr, "minted": st()["fmints"].get(f"{tid}:{addr}", 0)})

    # -- collections and items ------------------------------------------------------------------------------
    @app.route("/collections")
    def collections():
        limit, offset = _page(int_arg)
        creator = request.args.get("creator")
        rows = [(k, v) for k, v in st()["collections"].items() if not creator or v["creator"] == creator]
        rows.sort(key=lambda kv: (-kv[1]["created"], kv[0]))
        return jsonify({"total": len(rows), "collections": [_collection_out(k, v) for k, v in rows[offset:offset + limit]]})

    @app.route("/collection/<cid>")
    def collection_detail(cid):
        c = st()["collections"].get(cid)
        if c is None:
            return not_found("Collection")
        out = _collection_out(cid, c)
        out["items"] = sum(1 for k in st()["items"] if k.startswith(cid + ":"))
        sale = c.get("sale")
        if sale:                                    # the state of its public mint at the next block
            nxt = chain_ref[0].height + 1
            out["sale_status"] = ("closed" if not c["mintable"] else "sold out" if c["minted"] >= c["max_supply"]
                                  else "not started" if nxt < sale["start"] else "ended" if sale["end"] and nxt >= sale["end"]
                                  else "live")
            out["remaining"] = c["max_supply"] - c["minted"]
        return jsonify(out)

    @app.route("/collection/<cid>/minted/<addr>")
    def collection_minted_by(cid, addr):
        """How many items `addr` took from this collection's public mint (counts against `sale.per_address`)."""
        if cid not in st()["collections"]:
            return not_found("Collection")
        return jsonify({"collection": cid, "address": addr, "minted": st()["pmints"].get(f"{cid}:{addr}", 0)})

    @app.route("/collection/<cid>/items")
    def collection_items(cid):
        if cid not in st()["collections"]:
            return not_found("Collection")
        limit, offset = _page(int_arg)
        owner = request.args.get("owner")
        rows = [(int(k.split(":")[1]), k, v) for k, v in st()["items"].items()
                if k.startswith(cid + ":") and (not owner or v["owner"] == owner)]
        rows.sort()
        return jsonify({"total": len(rows), "items": [_item_out(k, v) for _, k, v in rows[offset:offset + limit]]})

    @app.route("/item/<cid>/<int:n>")
    def item_detail(cid, n):
        it = st()["items"].get(f"{cid}:{n}")
        if it is None:
            return not_found("Item")
        out = _item_out(f"{cid}:{n}", it)
        out["collection_info"] = _collection_out(cid, st()["collections"][cid])
        return jsonify(out)

    # -- vaults (rules v9) --------------------------------------------------------------------------------------------
    def _vault_out(vid, kind, r, h):
        from ..core import vaults as V
        out = dict(r, id=vid, kind=kind)
        if kind == "msig":
            out["owners"] = r["owners"].split(",")
            out["tokens"] = {k.split(":", 1)[0]: _q(v) for k, v in st()["bal"].items() if k.endswith(":custody:" + vid)}
            out["proposals"] = [dict(p, id=pid, approvals=p["approvals"].split(","))
                                for pid, p in st()["mprops"].items() if p["msig"] == vid]
        elif kind == "lock":
            out["claimable"] = V.vested(r, h) - r["claimed"]
        for k in ("amount", "claimed"):
            if k in out and r.get("asset"):
                out[k] = _q(out[k])
        return out

    @app.route("/vault/<vid>")
    def vault_detail(vid):
        h = chain_ref[0].height + 1
        for table, kind in (("msigs", "msig"), ("locks", "lock"), ("htlcs", "htlc")):
            r = st()[table].get(vid)
            if r is not None:
                return jsonify(_vault_out(vid, kind, r, h))
        p = st()["mprops"].get(vid)
        if p is not None:
            return jsonify(dict(p, id=vid, kind="proposal", approvals=p["approvals"].split(",")))
        return not_found("Vault")

    @app.route("/vaults")
    def vaults_of():
        """Multisigs an address owns, and locks / HTLCs it created or receives (?address=ART1...)."""
        addr, h = request.args.get("address", ""), chain_ref[0].height + 1
        t = st()
        return jsonify({
            "address": addr,
            "msigs": [_vault_out(k, "msig", r, h) for k, r in t["msigs"].items() if addr in r["owners"].split(",")],
            "locks": [_vault_out(k, "lock", r, h) for k, r in t["locks"].items() if addr in (r["from"], r["to"])],
            "htlcs": [_vault_out(k, "htlc", r, h) for k, r in t["htlcs"].items() if addr in (r["from"], r["to"])],
        })

    # -- ArtNames (rules v8) -------------------------------------------------------------------------------------
    def _name_out(name, rec, h):
        from ..core import names as N
        return {"name": name, "display": name + N.SUFFIX, "owner": rec["owner"], "expires": rec["expires"],
                "created": rec["created"], "status": N.status(rec, h), "resolves_to": N.resolve(chain_ref[0].assets, name, h),
                "grace_ends": rec["expires"] + C.ARTNAME_GRACE_BLOCKS}

    @app.route("/name/<name>")
    def name_detail(name):
        """One name (with or without ".art"). A name nobody holds answers `available` and its yearly price."""
        from ..core import names as N
        n, h = N.strip_suffix(name), chain_ref[0].height + 1
        if not N.valid_artname(n):
            return jsonify({"error": "Invalid name", "rules": "3-32 characters a-z 0-9 -, not starting or ending with -"}), 400
        rec = st()["names"].get(n)
        out = _name_out(n, rec, h) if rec else {"name": n, "display": n + N.SUFFIX, "status": "free"}
        out["available"] = out["status"] == "free"
        out["yearly_price"] = N.yearly_price(n)
        return jsonify(out)

    @app.route("/name/resolve/<name>")
    def name_resolve(name):
        """The address a payment to `name` goes to (404 while the name is free, expired or for sale)."""
        from ..core import names as N
        n = N.strip_suffix(name)
        addr = N.resolve(chain_ref[0].assets, n, chain_ref[0].height + 1) if N.valid_artname(n) else None
        return jsonify({"name": n, "address": addr}) if addr else not_found("Name")

    @app.route("/names")
    def names_list():
        """Names held by `owner` (?owner=ART1...), or all names, newest first."""
        from ..core import names as N
        limit, offset = _page(int_arg)
        owner, h = request.args.get("owner"), chain_ref[0].height + 1
        rows = [(k, v) for k, v in st()["names"].items() if not owner or v["owner"] == owner]
        rows.sort(key=lambda kv: (-kv[1]["created"], kv[0]))
        out = {"total": len(rows), "names": [_name_out(k, v, h) for k, v in rows[offset:offset + limit]]}
        if owner:
            out["primary"] = N.primary_of(chain_ref[0].assets, owner, h)
        return jsonify(out)

    @app.route("/names/primaries")
    def names_primaries():
        """{address: "name.art"} of every address whose primary name is set and active (explorers show names next to
        addresses with one request instead of one per address)."""
        from ..core import names as N
        h = chain_ref[0].height + 1
        out = {}
        for addr, name in st()["primary"].items():
            if N.primary_of(chain_ref[0].assets, addr, h) == name:
                out[addr] = name + N.SUFFIX
        return jsonify({"height": h - 1, "primaries": out})

    @app.route("/name/primary/<addr>")
    def name_primary(addr):
        from ..core import names as N
        return jsonify({"address": addr, "primary": N.primary_of(chain_ref[0].assets, addr, chain_ref[0].height + 1)})

    # -- marketplace ------------------------------------------------------------------------------------------
    @app.route("/market/listings")
    def market_listings():
        limit, offset = _page(int_arg)
        seller, kind = request.args.get("seller"), request.args.get("kind")
        rows = [(k, v) for k, v in st()["listings"].items()
                if (not seller or v["seller"] == seller) and (not kind or v["kind"] == kind)]
        rows.sort(key=lambda kv: (-kv[1]["created"], kv[0]))
        return jsonify({"total": len(rows), "listings": [_listing_out(k, v) for k, v in rows[offset:offset + limit]]})

    @app.route("/market/listing/<lid>")
    def market_listing(lid):
        li = st()["listings"].get(lid)
        return jsonify(_listing_out(lid, li)) if li else not_found("Listing")

    @app.route("/market/auctions")
    def market_auctions():
        limit, offset = _page(int_arg)
        rows = sorted(st()["auctions"].items(), key=lambda kv: (kv[1]["end"], kv[0]))
        return jsonify({"total": len(rows), "height": chain_ref[0].height,
                        "auctions": [dict(v, id=k) for k, v in rows[offset:offset + limit]]})

    @app.route("/market/auction/<aid>")
    def market_auction(aid):
        au = st()["auctions"].get(aid)
        return jsonify(dict(au, id=aid)) if au else not_found("Auction")

    # -- order book --------------------------------------------------------------------------------------------
    @app.route("/market/orderbook/<tid>")
    def orderbook(tid):
        t = st()["tokens"].get(tid)
        if t is None:
            return not_found("Token")
        nxt = chain_ref[0].height + 1
        live = [(k, o) for k, o in st()["orders"].items()
                if o["asset"] == tid and not (o["expires"] and nxt >= o["expires"])]

        def levels(side, reverse):
            agg = {}
            for _, o in live:
                if o["side"] == side:
                    agg[o["price"]] = agg.get(o["price"], 0) + o["rem"]
            return [{"price": p, "qty": _q(q)} for p, q in sorted(agg.items(), reverse=reverse)]

        bids, asks = levels("buy", True), levels("sell", False)
        limit = int_arg("limit", 100, 1, 500)
        orders = sorted(live, key=lambda e: e[1]["seq"])[:limit]
        return jsonify({"asset": tid, "symbol": t["symbol"], "decimals": t["decimals"],
                        "price_unit": "artoshi per 1 whole token (10^decimals units)",
                        "best_bid": bids[0]["price"] if bids else None, "best_ask": asks[0]["price"] if asks else None,
                        "bids": bids, "asks": asks, "orders": [_order_out(k, o) for k, o in orders]})

    @app.route("/market/orders")
    def market_orders():
        limit, offset = _page(int_arg)
        owner, asset = request.args.get("owner"), request.args.get("asset")
        rows = [(k, o) for k, o in st()["orders"].items()
                if (not owner or o["owner"] == owner) and (not asset or o["asset"] == asset)]
        rows.sort(key=lambda kv: kv[1]["seq"])
        return jsonify({"total": len(rows), "orders": [_order_out(k, o) for k, o in rows[offset:offset + limit]]})

    # -- AMM pools -----------------------------------------------------------------------------------------------
    @app.route("/amm/pools")
    def amm_pools():
        limit, offset = _page(int_arg)
        rows = sorted(st()["pools"].items())
        out = []
        for tid, p in rows[offset:offset + limit]:
            d = _pool_out(tid, p)
            d["symbol"] = st()["tokens"][tid]["symbol"]
            d["decimals"] = st()["tokens"][tid]["decimals"]
            out.append(d)
        return jsonify({"total": len(rows), "pools": out})

    @app.route("/amm/pool/<tid>")
    def amm_pool(tid):
        p = st()["pools"].get(tid)
        if p is None:
            return not_found("Pool")
        d = _pool_out(tid, p)
        t = st()["tokens"][tid]
        d.update(symbol=t["symbol"], decimals=t["decimals"])
        d["spot_price"] = p["art"] * 10 ** t["decimals"] // p["token"]       # artoshi per whole token
        return jsonify(d)

    @app.route("/amm/quote")
    def amm_quote_route():
        tid = request.args.get("asset", "")
        direction = request.args.get("dir", "")
        p = st()["pools"].get(tid)
        if p is None:
            return not_found("Pool")
        try:
            amount_in = int(request.args.get("amount_in", ""))
        except ValueError:
            return jsonify({"error": "amount_in must be an integer"}), 400
        if direction not in ("buy", "sell") or amount_in <= 0 or amount_in > C.MAX_TOKEN_SUPPLY * 10:
            return jsonify({"error": "dir must be buy or sell and amount_in positive"}), 400
        out = amm_quote(p, direction, amount_in)
        return jsonify({"asset": tid, "dir": direction, "amount_in": _q(amount_in),
                        "amount_out": None if out is None else _q(out), "fee_bps": C.AMM_FEE_BPS,
                        "note": "buy: amount_in is ARTOSHI, amount_out is token units; sell: the other way round"})
