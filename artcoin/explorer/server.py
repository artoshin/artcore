"""ArtCoin — Web Explorer (Flask)"""

import os
from flask import Flask, jsonify, request, g
from flask_cors import CORS

from ..core import constants as C
from ..core.models import ACTION_TYPES

import json

# The kinds of transaction the explorer's address page lists separately (/address/<addr>/txs?type=...).
TX_KINDS = ("all", "art", "token", "nft", "names", "validator", "mining", "other")
_KIND_OF = {"transfer": "art", "art_multisend": "art", "coinbase": "mining",
            "nft_transfer": "nft", "nft_merge": "nft", "nft_merge_fee": "nft", "public_mint": "nft",
            "collection_sale": "nft", "stake": "validator", "unstake": "validator", "claim": "validator",
            "attestation": "validator", "ilock": "validator", "unstake_release": "validator",
            "staker_reward": "validator", "validator_reward": "validator", "validator_reg": "validator"}
_KIND_PREFIX = (("token_", "token"), ("pool_", "token"), ("order_", "token"), ("collection_", "nft"),
                ("item_", "nft"), ("listing_", "nft"), ("auction_", "nft"), ("name_", "names"),
                ("validator_", "validator"))


def tx_kind(tx_type: str) -> str:
    """The address-page kind of a transaction type: art, token, nft, names, validator, mining or other."""
    k = _KIND_OF.get(tx_type)
    if k:
        return k
    for pre, k in _KIND_PREFIX:
        if tx_type.startswith(pre):
            return k
    return "other"


def _int_arg(name: str, default: int, lo: int, hi: int) -> int:
    """Integer query parameter, clamped to [lo, hi]; garbage falls back to the
    default (it used to raise ValueError -> HTTP 500)."""
    try:
        v = int(request.args.get(name, default))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(v, hi))


def install_chain_lock(app: Flask, chain_ref: list) -> None:
    """Serialise every REST request against block/tx processing.

    Blockchain state is mutated by several threads (REST, P2P, miner) and an
    action dry-run temporarily changes the live registry before rolling it back;
    a reader that ran at that moment could see the transient state. The chain's
    re-entrant lock is held for the whole request (the P2P and mining threads
    take the same lock). /node/sync is exempt: it downloads a chain over the
    network first and only try_replace_chain() itself takes the lock. /ilock/todo is exempt too: it waits up to 20 s
    for a payment to lock and must not hold the lock while it waits (that stalled every other request)."""
    if app.config.get("_chain_lock_installed"):
        return
    app.config["_chain_lock_installed"] = True

    @app.before_request
    def _chain_lock_acquire():
        if request.path == "/node/sync" or request.path.startswith("/ilock/todo/"):
            return None                  # /ilock/todo long-polls: it takes the lock itself, only while it reads
        lk = chain_ref[0]._lock
        lk.acquire()
        g._chain_lock = lk
        return None

    @app.teardown_request
    def _chain_lock_release(exc=None):
        lk = g.pop("_chain_lock", None)
        if lk is not None:
            lk.release()


# ── REST endpoints ────────────────────────────────────────────────

def create_explorer(chain_ref: list, install_lock: bool = True) -> Flask:
    """
    Create the Flask app and bind it to chain_ref.
    node.py adds further routes on top of these.
    """
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False
    # CORS: lets explorers and wallets on other origins read the API
    CORS(app, resources={r"/api/*": {"origins": "*"},
                         r"/stats": {"origins": "*"},
                         r"/chainlock": {"origins": "*"},
                         r"/chain": {"origins": "*"},
                         r"/nfts":  {"origins": "*"},
                         r"/fee":   {"origins": "*"},
                         r"/block/*":    {"origins": "*"},
                         r"/address/*":  {"origins": "*"},
                         r"/validators": {"origins": "*"},
                         r"/network/*":  {"origins": "*"},
                         r"/search":     {"origins": "*"},
                         r"/mempool":    {"origins": "*"},
                         r"/tx/*":       {"origins": "*"},
                         r"/nft/*":      {"origins": "*"},
                         r"/holders":    {"origins": "*"},
                         r"/validator/*": {"origins": "*"},
                         r"/staker/*":    {"origins": "*"},
                         # native assets (explorer/assets_api.py)
                         r"/assets/*":     {"origins": "*"},
                         r"/tokens":       {"origins": "*"},
                         r"/token/*":      {"origins": "*"},
                         r"/collections":  {"origins": "*"},
                         r"/collection/*": {"origins": "*"},
                         r"/fairs":        {"origins": "*"},
                         r"/fair/*":       {"origins": "*"},
                         r"/item/*":       {"origins": "*"},
                         r"/market/*":     {"origins": "*"},
                         r"/amm/*":        {"origins": "*"},
                         r"/shield/*":     {"origins": "*"},
                         r"/spool/*":      {"origins": "*"},
                         # ArtNames, vaults, governance (read by dApps through the SDK)
                         r"/name/*":       {"origins": "*"},
                         r"/names":        {"origins": "*"},
                         r"/names/*":      {"origins": "*"},
                         r"/vault/*":      {"origins": "*"},
                         r"/vaults":       {"origins": "*"},
                         r"/governance*":  {"origins": "*"}})

    if install_lock:
        install_chain_lock(app, chain_ref)

    @app.route("/")
    def index():
        """A short description of this node's API. The block explorer and the website are not part of this repository."""
        return jsonify({"name": "ArtCoin node", "testnet": bool(chain_ref[0].testnet), "height": len(chain_ref[0].chain) - 1,
                        "wallet": "/wallet", "stats": "/stats", "chain": "/chain", "fee": "/fee"})

    _BRAND_FILES = {"logo.svg": "image/svg+xml", "logo.png": "image/png", "logo-128.png": "image/png", "logo-256.png": "image/png",
                    "favicon.png": "image/png", "favicon.ico": "image/x-icon"}

    # The web wallet, served by the node itself: same origin, so the browser is allowed to talk to THIS node only (connect-src 'self'),
    # it cannot be framed (clickjacking) and sends no referrer. Opened from a file or another host the page keeps its own meta CSP.
    WALLET_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; "
                  "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    @app.route("/wallet")
    def web_wallet():
        import os
        from flask import Response
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "wallet", "artcoin-wallet.html")
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            return jsonify({"error": "wallet file not found"}), 404
        return Response(body, mimetype="text/html", headers={
            "Content-Security-Policy": WALLET_CSP, "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})

    @app.route("/brand/<name>")
    def brand_asset(name):
        """The official logo files (a fixed whitelist: nothing else of the assets folder is served)."""
        import os
        from flask import Response
        if name not in _BRAND_FILES:
            return jsonify({"error": "not found"}), 404
        from artcoin.branding import ASSETS_DIR
        with open(os.path.join(ASSETS_DIR, name), "rb") as f:
            return Response(f.read(), mimetype=_BRAND_FILES[name], headers={"Cache-Control": "public, max-age=86400"})

    _holders_cache: dict = {}

    @app.route("/stats")
    def stats():
        return jsonify(chain_ref[0].stats())

    @app.route("/chain")
    def chain():
        size   = _int_arg("size", 20, 1, 100)       # audit #8: 500 blocks could be ~500 MB of JSON
        offset = _int_arg("offset", 0, 0, 10**9)
        bc     = chain_ref[0]
        blocks = bc.chain[-(size + offset):]
        if offset:
            blocks = blocks[:-offset]
        result = []
        for b in blocks:
            d = b.to_dict()
            d["total_fees"] = b.total_fees()
            result.append(d)
        return jsonify({"length": bc.height + 1, "blocks": result})

    @app.route("/block/<int:idx>")
    def block_by_idx(idx):
        bc = chain_ref[0]
        if idx < 0 or idx >= len(bc.chain):
            return jsonify({"error": "Block not found"}), 404
        b = bc.chain[idx]
        d = b.to_dict()
        d["total_fees"] = b.total_fees()
        return jsonify(d)

    @app.route("/tx/<tx_hash>")
    def tx_detail(tx_hash):
        bc = chain_ref[0]
        for tx in bc.pending_tx:                              # the mempool first: it is small, and a payment being
            if tx.tx_hash().startswith(tx_hash):              # watched for its InstantLock is there
                return jsonify({**tx.to_dict(), "status": "pending", "instant": chain_ref[0].ilock_status(tx.tx_hash())})
        found = bc.find_tx(tx_hash)
        if found:
            b, tx = found
            extra = {}
            if tx.tx_type == "claim":
                # a claim carries no amount: it pays the rewards owed when it is mined (artoshi; None if not recorded)
                extra["claimed_amount"] = bc.claimed_amount(tx.tx_hash())
            return jsonify({
                **tx.to_dict(),
                "block_idx":    b.index,
                "block_hash":   b.hash,
                "confirmations": bc.height - b.index + 1,
                **extra,
            })
        dr = bc.dropped_txs.get(tx_hash) if len(tx_hash) == 64 else None
        if dr is not None:
            # accepted, then given up for a better-paying one: the sender's nonce is free again, so the wallet can send it
            # again (it gets a new hash) with a higher fee
            return jsonify({**dr["tx"], "status": "dropped", "reason": dr["reason"], "dropped_at": dr["at"],
                            "fee_rate_to_beat": dr["fee_rate"]})
        return jsonify({"error": "TX not found"}), 404

    def _primary_name(bc, addr):
        """The ArtName the address chose to be shown as (rules v8), or None."""
        try:
            from ..core.names import primary_of, SUFFIX
            n = primary_of(bc.assets, addr, bc.height + 1)
            return n + SUFFIX if n else None
        except Exception:
            return None

    @app.route("/address/<addr>")
    def address_detail(addr):
        bc  = chain_ref[0]
        bal = bc.get_balance(addr)
        owned = bc.get_nfts(addr)
        # ?nft_limit=N: only the first N NFTs (nft_count still counts all). A wallet with thousands of NFTs answered
        # several MB here; the wallet extension and the explorer show only the first hundred or so.
        nft_limit = _int_arg("nft_limit", 0, 0, 10**7)
        nfts = [n.to_dict() for n in (owned[:nft_limit] if nft_limit else owned)]
        refs = bc.address_tx_refs(addr)
        v = bc.registry.get_info(addr)
        txs  = bc.get_address_txs(addr, last=20)
        first_tx = bc.tx_ref_entry(refs[0]) if refs else None
        last_tx  = txs[-1] if txs else None

        # Where the money is. "balance" above is only the SPENDABLE part:
        #   balance = max(0, utxo - locked)
        # so a validator that put everything into its stake shows 0 even
        # though the ART exists. raw_balance is the same sum WITHOUT the
        # max(0, ...) clamp; a negative value would point to an accounting
        # inconsistency rather than a normal "all staked" state.
        from ..core.units import art_to_artoshi
        utxo_bal   = bc.utxo.get_balance(addr)
        locked     = bc.registry.locked_of(addr)
        unclaimed  = art_to_artoshi(bc.registry.staker_rewards.get(addr, 0.0))
        breakdown = {
            "utxo":                        utxo_bal,
            "locked":                      locked,       # validator stake + delegations + unbonding
            "registered_validator_stake":  art_to_artoshi(bc.registry.self_stake(v)) if v and not v.exited else 0,
            # ART leaving a stake, back after VALIDATOR_UNBONDING blocks (it is part of "locked" until then)
            "unbonding":                   sum(art_to_artoshi(u["amount"]) for u in bc.registry.unbonding_queue
                                               if u.get("staker") == addr),
            "unclaimed_staker_rewards":    unclaimed,    # minted only when a `claim` transaction is confirmed
            "unclaimed_validator_earnings": art_to_artoshi(v.total_earned) if v else 0,
            "raw_balance":                 utxo_bal - locked,
            # minted money (coinbase / claim) that is still maturing: counted in "utxo" but not yet spendable
            "immature":                    bc.get_immature(addr),
        }
        return jsonify({
            "address": addr,
            "balance": bal,
            "breakdown": breakdown,
            "nonce":   bc.account_nonces.get(addr, 0),     # .get: a defaultdict lookup would create a record for every address ever asked about        # confirmed
            "next_nonce": bc.next_nonce(addr),         # confirmed + still in the mempool
            "nft_count": len(owned),
            "nfts":    nfts,
            "tx_count": len(refs),
            "txs":     txs,
            "first_seen": {"block_idx": first_tx["block_idx"], "timestamp": first_tx["timestamp"]} if first_tx else None,
            "last_seen":  {"block_idx": last_tx["block_idx"],  "timestamp": last_tx["timestamp"]}  if last_tx  else None,
            "pending_rewards": bc.get_pending_rewards(addr),
            "validator": (v.to_dict() if v else None),
            "chain_id": getattr(bc, "chain_id", ""),
            "primary_name": _primary_name(bc, addr),
        })

    @app.route("/address/<addr>/txs")
    def address_txs(addr):
        """An address' transactions, newest first, a page at a time and by kind (the explorer's address page).
        ?type=all|art|token|nft|names|validator|mining|other  ?limit=1..100 (default 25)  ?offset=N
        Answers the total for the chosen kind, the count of every kind, and the page; each row carries its kind,
        its direction for this address (in / out / self) and the parsed action payload when it is small."""
        bc    = chain_ref[0]
        kind  = request.args.get("type", "all")
        if kind not in TX_KINDS:
            return jsonify({"error": "type must be one of " + ", ".join(TX_KINDS)}), 400
        limit  = _int_arg("limit", 25, 1, 100)
        offset = _int_arg("offset", 0, 0, 10**9)
        rows   = bc.address_tx_refs(addr)
        counts = dict.fromkeys(TX_KINDS, 0)
        picked = []
        for ref in rows:
            bt = bc.tx_ref(ref)
            if bt is None:
                continue
            k = tx_kind(bt[1].tx_type)
            counts[k] += 1
            if kind == "all" or k == kind:
                picked.append(ref)
        counts["all"] = sum(v for k, v in counts.items() if k != "all")
        page = picked[::-1][offset:offset + limit]
        out = []
        for ref in page:
            e = bc.tx_ref_entry(ref)
            if e is None:
                continue
            r = dict(e)
            r["kind"] = tx_kind(e["tx_type"])
            r["direction"] = ("self" if e["sender"] == addr and e["recipient"] == addr else
                              "out" if e["sender"] == addr else "in")
            r["confirmations"] = bc.height - e["block_idx"] + 1
            if e["tx_type"] == "claim":
                ca = bc.claimed_amount(e["tx_hash"])
                if ca is not None:
                    r["claimed_amount"] = ca
            if e["tx_type"] in ACTION_TYPES or e["tx_type"] == "transfer":
                tx = bc.tx_ref(ref)[1]
                if tx is not None and tx.memo:
                    if tx.memo[:1] == "{" and len(tx.memo) <= 2000:
                        try:
                            r["payload"] = json.loads(tx.memo)
                        except ValueError:
                            pass
                    elif e["tx_type"] == "transfer" and len(tx.memo) <= 256:
                        r["memo"] = tx.memo
                    elif e["tx_type"] == "nft_transfer":
                        r["nft_id"] = tx.memo
            out.append(r)
        pending = [{"tx_hash": t.tx_hash(), "tx_type": t.tx_type, "kind": tx_kind(t.tx_type), "amount": t.amount,
                    "fee": t.fee, "sender": t.sender, "recipient": t.recipient, "timestamp": t.timestamp,
                    "instant_locked": bool(bc.is_ilocked(t)) if hasattr(bc, "is_ilocked") else False,
                    # a payment request's reference travels as the transfer memo: the receiver matches it before the block
                    **({"memo": t.memo} if t.tx_type == "transfer" and t.memo and len(t.memo) <= 256 else {})}
                   for t in bc.pending_tx if t.sender == addr or t.recipient == addr][:50]
        return jsonify({"address": addr, "type": kind, "total": len(picked), "counts": counts,
                        "limit": limit, "offset": offset, "height": bc.height, "txs": out, "pending": pending})

    @app.route("/address/<addr>/nfts")
    def address_nfts(addr):
        """An address' ArtNFTs a page at a time (the explorer's gallery). ?rarity=Mythic|...|Common|locked  ?limit=1..96
        (default 24)  ?offset=N. Rarest and best-scored first. Answers the count of every rarity and of the locked ones
        (locked by a validator, they give its boost), and each NFT's pixel grid."""
        from ..core.poaw import hash_to_grid
        from ..core.nft import RARITY_ORDER
        bc     = chain_ref[0]
        rarity = request.args.get("rarity", "")
        if rarity and rarity != "locked" and rarity not in RARITY_ORDER:
            return jsonify({"error": "rarity must be one of " + ", ".join(RARITY_ORDER) + " or locked"}), 400
        limit  = _int_arg("limit", 24, 1, 96)
        offset = _int_arg("offset", 0, 0, 10**9)
        owned  = bc.get_nfts(addr)
        counts = {r: 0 for r in RARITY_ORDER}
        locked = 0
        for n in owned:
            counts[n.rarity] = counts.get(n.rarity, 0) + 1
            locked += bool(n.staked_to)
        rank = {r: i for i, r in enumerate(RARITY_ORDER)}
        sel = [n for n in owned if (not rarity or (n.staked_to if rarity == "locked" else n.rarity == rarity))]
        sel.sort(key=lambda n: (-rank.get(n.rarity, -1), -n.art_score, n.nft_id))
        page = []
        for n in sel[offset:offset + limit]:
            d = n.to_dict()
            try:
                d["grid"] = hash_to_grid(n.art_hash)
            except (ValueError, IndexError, TypeError):
                d["grid"] = None
            page.append(d)
        return jsonify({"address": addr, "rarity": rarity or "all", "total": len(sel), "all": len(owned),
                        "counts": counts, "locked": locked, "limit": limit, "offset": offset, "nfts": page})

    @app.route("/address/<addr>/validator")
    def address_validator(addr):
        """What an address does in staking (the explorer's validator section): its validator record, if it runs one
        (status, weight share, own and delegated stake, locked NFTs, uptime in the current epoch, delegators), the
        validators it stakes to, its unbonding stake and its unclaimed rewards."""
        from ..validator.registry import MIN_ACTIVE_BLOCKS
        bc  = chain_ref[0]
        reg = bc.registry
        out = {"address": addr, "height": bc.height, "validator": None,
               "stakes": [], "unbonding": [], "rewards": bc.get_pending_rewards(addr)}
        v = reg.get_info(addr)
        if v:
            d = v.to_dict()
            active = reg.get_active(bc.height)
            tot = sum(x.weight_int() for x in active) or 0
            ep_no = bc.height // C.EPOCH_BLOCKS
            ep = reg.epochs.get(ep_no) or {}
            blocks, att = int(ep.get("heights", 0)), int(ep.get("attested", {}).get(addr, 0))
            dels = sorted(((s, a) for s, a in reg.staker_balances.get(addr, {}).items() if s != addr and a > 0),
                          key=lambda x: -x[1])
            d.update({
                "is_active": v.is_active(bc.height),
                "active_from": v.registered_at + MIN_ACTIVE_BLOCKS,
                "self_stake": reg.self_stake(v), "delegated_stake": reg.external_stake(addr),
                "weight_pct": round(100 * v.weight_int() / tot, 2) if tot and v.is_active(bc.height) else 0.0,
                "active_validators": len(active),
                "locked_nfts": [{"nft_id": i, "rarity": bc.nfts[i].rarity, "boost_pct": bc.nfts[i].boost_pct}
                                for i in v.nft_ids if i in bc.nfts],
                "epoch": {"number": ep_no, "first_block": ep_no * C.EPOCH_BLOCKS,
                          "last_block": ep_no * C.EPOCH_BLOCKS + C.EPOCH_BLOCKS - 1, "blocks": blocks, "attested": att,
                          "uptime_pct": round(100 * att / blocks, 1) if blocks else None,
                          "threshold_pct": round(100 * C.UPTIME_THRESHOLD)},
                "delegators": [{"staker": s, "amount": a} for s, a in dels[:100]], "delegator_count": len(dels),
            })
            out["validator"] = d
        for val, bals in reg.staker_balances.items():
            a = bals.get(addr, 0)
            if a > 0 and val != addr:
                vi = reg.get_info(val)
                out["stakes"].append({"validator": val, "name": vi.name if vi else "", "amount": a,
                                      "active": bool(vi and vi.is_active(bc.height))})
        out["stakes"].sort(key=lambda x: -x["amount"])
        out["unbonding"] = [u for u in reg.unbonding_queue if u.get("staker") == addr]
        return jsonify(out)

    @app.route("/nfts")
    def nfts():
        from ..core.poaw import hash_to_grid
        bc    = chain_ref[0]
        limit = _int_arg("limit", 20, 1, 200)
        owner = request.args.get("owner")
        rarity = request.args.get("rarity")
        all_nfts = list(bc.nfts.values())
        if owner:
            all_nfts = [n for n in all_nfts if n.owner == owner]
        # Filter BEFORE applying the limit. Otherwise a rare tier (Mythic,
        # Legendary) that has no NFT among the newest `limit` looks empty.
        if rarity:
            all_nfts = [n for n in all_nfts if n.rarity == rarity]
        # Most recently minted first
        all_nfts.sort(key=lambda n: n.block_height, reverse=True)
        result = []
        for n in all_nfts[:limit]:
            d = n.to_dict()
            # compute the grid on the server once and send it
            # directly -- if the explorer HTML's JS recomputes the grid
            # itself from the hash (with a different algorithm), it can
            # silently drift, risking the on-screen image not matching the
            # real on-chain art.
            d["grid"] = hash_to_grid(n.art_hash)
            result.append(d)
        return jsonify({
            "total": len(bc.nfts),
            "matched": len(all_nfts),
            "nfts":  result,
        })

    @app.route("/nft/<nft_id>")
    def nft_detail(nft_id):
        from ..core.poaw import hash_to_grid
        bc  = chain_ref[0]
        nft = bc.nfts.get(nft_id)
        if not nft:
            return jsonify({"error": "NFT not found"}), 404
        d = nft.to_dict()
        d["grid"] = hash_to_grid(nft.art_hash)
        return jsonify(d)

    @app.route("/mempool")
    def mempool():
        bc = chain_ref[0]
        return jsonify({
            **bc.mempool_stats(),
            "txs": [tx.to_dict() for tx in bc.pending_tx[:50]],
        })

    @app.route("/search")
    def search():
        q  = request.args.get("q", "").strip()
        bc = chain_ref[0]
        if not q:
            return jsonify({"error": "query is required"}), 400

        # Block number
        if q.isdigit():
            idx = int(q)
            if 0 <= idx < len(bc.chain):
                b = bc.chain[idx]
                return jsonify({"type": "block", "data": b.to_dict()})

        # Block hash (an address is never a hash: skip the scans for it)
        if len(q) >= 8 and not q.startswith("ART1"):
            for b in reversed(bc.chain):
                if b.hash.startswith(q):
                    return jsonify({"type": "block", "data": b.to_dict()})
            # TX hash (a full hash is an index lookup)
            found = bc.find_tx(q)
            if found:
                b, tx = found
                return jsonify({"type": "tx", "data": {**tx.to_dict(), "block_idx": b.index}})
            # Pending TX
            for tx in bc.pending_tx:
                if tx.tx_hash().startswith(q):
                    return jsonify({"type": "tx", "data": {
                        **tx.to_dict(), "status": "pending"}})

        # Address
        if q.startswith("ART1"):
            bal  = bc.get_balance(q)
            nfts = bc.get_nfts(q)
            nft_limit = _int_arg("nft_limit", 0, 0, 10**7)       # see /address: nft_count still counts all
            refs = bc.address_tx_refs(q)
            txs  = bc.get_address_txs(q, last=20)
            first_tx = bc.tx_ref_entry(refs[0]) if refs else None
            last_tx  = txs[-1] if txs else None
            return jsonify({"type": "address", "data": {
                "address": q, "balance": bal,
                "nfts": [n.to_dict() for n in (nfts[:nft_limit] if nft_limit else nfts)],
                "nft_count": len(nfts),
                "tx_count": len(refs),
                "txs": txs,
                "first_seen": {"block_idx": first_tx["block_idx"], "timestamp": first_tx["timestamp"]} if first_tx else None,
                "last_seen":  {"block_idx": last_tx["block_idx"],  "timestamp": last_tx["timestamp"]}  if last_tx  else None,
            }})

        # NFT ID
        nft = bc.nfts.get(q)
        if nft:
            from ..core.poaw import hash_to_grid
            d = nft.to_dict()
            d["grid"] = hash_to_grid(nft.art_hash)
            return jsonify({"type": "nft", "data": d})

        return jsonify({"error": "Not found"})

    @app.route("/holders")
    def holders():
        from ..core.units import art_to_artoshi
        bc = chain_ref[0]
        limit = _int_arg("limit", 100, 1, 1000)
        # the ranking changes only with a block: computed once per tip (it reads every address and NFT)
        key = (bc.chain[-1].hash, limit)
        if _holders_cache.get("key") == key:
            return jsonify(_holders_cache["body"])
        # A holder is anyone who owns ART (spendable OR staked) or any NFT.
        # Using only utxo.owners() with a spendable balance > 0 hid addresses
        # whose ART is all staked and addresses that only hold NFTs.
        nft_count = {}
        for n in bc.nfts.values():
            nft_count[n.owner] = nft_count.get(n.owner, 0) + 1
        addrs = set(bc.utxo.owners()) | set(nft_count) | set(bc.registry.validators)
        rows = []
        for addr in addrs:
            spendable = max(0, bc.get_balance(addr))
            v = bc.registry.get_info(addr)
            active = bool(v and v.is_active(bc.height))
            staked = bc.registry.locked_of(addr)       # validator stake + delegations + unbonding
            total = spendable + staked
            if total <= 0 and not nft_count.get(addr):
                continue
            rows.append({
                "address": addr,
                "balance": spendable,
                "staked": staked,
                "total": total,
                "nft_count": nft_count.get(addr, 0),
                "is_validator": active,
            })
        rows.sort(key=lambda r: (r["total"], r["nft_count"]), reverse=True)
        total = sum(r["total"] for r in rows) or 1
        for i, r in enumerate(rows[:limit]):
            r["rank"] = i + 1
            r["pct"]  = round(100 * r["total"] / total, 4)
        body = {"holders": rows[:limit], "total_holders": len(rows)}
        _holders_cache.clear(); _holders_cache.update(key=key, body=body)
        return jsonify(body)

    @app.route("/fee")
    def fee_recommend():
        bc   = chain_ref[0]
        size = _int_arg("size", 250, 1, 1_000_000)
        rec  = bc.fee_market.recommend(len(bc.pending_tx), max_mempool=C.MAX_MEMPOOL_SIZE, tx_size_bytes=size,
                                        min_mult=bc.mempool_fee_multiplier())
        rec["mempool_size"], rec["mempool_max"] = len(bc.pending_tx), C.MAX_MEMPOOL_SIZE
        return jsonify(rec)

    @app.route("/chainlock")
    def chainlock():
        """ the highest ChainLocked block this node holds and the lock set (docs/27-chainlocks.md)."""
        return jsonify(chain_ref[0].chainlock_status())

    @app.route("/validators")
    def validators():
        bc = chain_ref[0]
        active_set = {v.address for v in bc.registry.get_active(bc.height)}
        return jsonify({
            "active_count": len(active_set),
            "total_count":  len(bc.registry.validators),
            "validators": [
                {
                    "address":      v.address,
                    "name":         v.name,
                    "commission":   v.commission,
                    "stake":        v.stake,
                    "effective":    v.effective_stake(),
                    "nft_boost":    v.nft_boost,
                    "ema_bond":     v.ema_bond,
                    "reputation":   v.reputation,
                    "total_earned": v.total_earned,
                    "slash_count":  v.slash_count,
                    "registered_at":v.registered_at,
                    "is_active":    v.address in active_set,
                    "exited":       v.exited,
                    # artoshi it may still take before the 15% cap (None: no cap yet / exited); wallets show "full"
                    "stake_room":   (None if v.exited or bc.registry._stake_room_sat(v.address) is None
                                     else max(0, bc.registry._stake_room_sat(v.address))),
                }
                # this used to return only ACTIVE validators, so a
                # validator that had unbonded/been slashed NEVER appeared in
                # this list at all -- now everything is returned, and the
                # viewer distinguishes via is_active/exited.
                for v in bc.registry.validators.values()
            ],
        })

    from .assets_api import register as _register_assets_api
    _register_assets_api(app, chain_ref, _int_arg)

    return app
