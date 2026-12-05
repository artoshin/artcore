"""ArtCoin — Web Explorer (Flask)"""

import os
from flask import Flask, jsonify, request, render_template_string, g
from flask_cors import CORS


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
    network first and only try_replace_chain() itself takes the lock."""
    if app.config.get("_chain_lock_installed"):
        return
    app.config["_chain_lock_installed"] = True

    @app.before_request
    def _chain_lock_acquire():
        if request.path == "/node/sync":
            return None
        lk = chain_ref[0]._lock
        lk.acquire()
        g._chain_lock = lk
        return None

    @app.teardown_request
    def _chain_lock_release(exc=None):
        lk = g.pop("_chain_lock", None)
        if lk is not None:
            lk.release()


# ── HTML template ─────────────────────────────────────────────────
# this used to be a ~8KB HTML string EMBEDDED directly here
# (older/simpler design -- no NFT gallery, no validators tab, no search,
# no canvas pixel-art rendering). Meanwhile explorer/templates/index.html
# held a much richer, actively-maintained version of the explorer that
# was NEVER referenced anywhere in the codebase -- every fix made to that
# file (the PoAW grid/hash-drift fix, the Governance card, the esc()
# XSS-escaping helper) was silently applied to a file nothing ever
# served. Load the real template from disk so there is exactly one copy.
_TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "templates", "index.html")

def _load_html() -> str:
    with open(_TEMPLATE_PATH, encoding="utf-8") as f:
        return f.read()


# ── REST endpoints ────────────────────────────────────────────────

def create_explorer(chain_ref: list, install_lock: bool = True) -> Flask:
    """
    Create the Flask app and bind it to chain_ref.
    node.py adds further routes on top of these.
    """
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False
    # CORS: lets the explorer HTML call the API from a different origin
    CORS(app, resources={r"/api/*": {"origins": "*"},
                         r"/stats": {"origins": "*"},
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
                         r"/item/*":       {"origins": "*"},
                         r"/market/*":     {"origins": "*"},
                         r"/amm/*":        {"origins": "*"},
                         r"/shield/*":     {"origins": "*"},
                         r"/spool/*":      {"origins": "*"}})

    if install_lock:
        install_chain_lock(app, chain_ref)

    @app.route("/")
    def index():
        return render_template_string(_load_html())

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

    # ArtStats: the analytics explorer (templates/artstats.html). Served by the node it reads from, so the default API is this very origin
    # (connect-src 'self'); opened from a file or another host it uses `?api=http://HOST:PORT` and its own page rules.
    ARTSTATS_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

    @app.route("/artstats")
    def artstats():
        import os
        from flask import Response
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "artstats.html")
        with open(path, "rb") as f:
            body = f.read()
        return Response(body, mimetype="text/html", headers={"Content-Security-Policy": ARTSTATS_CSP, "X-Frame-Options": "DENY",
                                                             "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})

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
        for b in reversed(bc.chain):
            for tx in b.transactions:
                if tx.tx_hash().startswith(tx_hash):
                    return jsonify({
                        **tx.to_dict(),
                        "block_idx":    b.index,
                        "block_hash":   b.hash,
                        "confirmations": bc.height - b.index + 1,
                    })
        for tx in bc.pending_tx:
            if tx.tx_hash().startswith(tx_hash):
                return jsonify({**tx.to_dict(), "status": "pending"})
        return jsonify({"error": "TX not found"}), 404

    @app.route("/address/<addr>")
    def address_detail(addr):
        bc  = chain_ref[0]
        bal = bc.get_balance(addr)
        nfts = [n.to_dict() for n in bc.get_nfts(addr)]
        txs  = bc.get_address_txs(addr)
        v = bc.registry.get_info(addr)
        first_tx = txs[0] if txs else None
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
            "nft_count": len(nfts),
            "nfts":    nfts,
            "tx_count": len(txs),
            "txs":     txs[-20:],
            "first_seen": {"block_idx": first_tx["block_idx"], "timestamp": first_tx["timestamp"]} if first_tx else None,
            "last_seen":  {"block_idx": last_tx["block_idx"],  "timestamp": last_tx["timestamp"]}  if last_tx  else None,
            "pending_rewards": bc.get_pending_rewards(addr),
            "validator": (v.to_dict() if v else None),
            "chain_id": getattr(bc, "chain_id", ""),
        })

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

        # Block hash
        if len(q) >= 8:
            for b in reversed(bc.chain):
                if b.hash.startswith(q):
                    return jsonify({"type": "block", "data": b.to_dict()})
            # TX hash
            for b in reversed(bc.chain):
                for tx in b.transactions:
                    if tx.tx_hash().startswith(q):
                        return jsonify({"type": "tx", "data": {
                            **tx.to_dict(), "block_idx": b.index}})
            # Pending TX
            for tx in bc.pending_tx:
                if tx.tx_hash().startswith(q):
                    return jsonify({"type": "tx", "data": {
                        **tx.to_dict(), "status": "pending"}})

        # Address
        if q.startswith("ART1"):
            bal  = bc.get_balance(q)
            nfts = bc.get_nfts(q)
            txs  = bc.get_address_txs(q)
            first_tx = txs[0] if txs else None
            last_tx  = txs[-1] if txs else None
            return jsonify({"type": "address", "data": {
                "address": q, "balance": bal,
                "nfts": [n.to_dict() for n in nfts],
                "nft_count": len(nfts),
                "tx_count": len(txs),
                "txs": txs[-20:],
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
        return jsonify({"holders": rows[:limit], "total_holders": len(rows)})

    @app.route("/fee")
    def fee_recommend():
        bc   = chain_ref[0]
        size = _int_arg("size", 250, 1, 1_000_000)
        rec  = bc.fee_market.recommend(len(bc.pending_tx), tx_size_bytes=size)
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
