"""ArtCoin — Full Node (P2P + REST API + Explorer)"""

import time, threading, os, re, hashlib, ipaddress, functools
from typing import Set
from flask import Flask, request, jsonify, send_file
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from ..core.models import Block, Transaction
from ..core.blockchain import ATTEST_NEW
from ..core.security import derive_address, verify_signature
from ..explorer.server import create_explorer, install_chain_lock
from .p2p import P2PNetwork
from .sync import ChainSync, MiningGate
from ..core.constants import DEFAULT_PORT, TESTNET_PORT
from ..core.difficulty import difficulty_bits


# -- Public-exposure safety helpers --------------------------------------------
# The REST API is meant to be reachable from the internet (a central node that
# home miners / validators / delegators talk to). Two things protect it:
#  1. every state-changing route verifies an ECDSA signature (see below);
#  2. the node's own admin routes (/node/*) answer only to a process on the
#     node's machine.
_FORWARD_HEADERS = ("X-Forwarded-For", "X-Real-Ip", "Forwarded")


def _is_local_admin_request() -> bool:
    """True only if the request REALLY comes from this machine.

    We look at the original socket peer (werkzeug's ProxyFix keeps it in
    environ["werkzeug.proxy_fix.orig"]); a client-supplied X-Forwarded-For can
    therefore not impersonate localhost. A request that went through the local
    reverse proxy (Caddy/nginx) always carries X-Forwarded-For / X-Real-IP, so
    it is refused even though its socket peer is 127.0.0.1."""
    orig = request.environ.get("werkzeug.proxy_fix.orig") or {}
    peer = orig.get("REMOTE_ADDR") or request.environ.get("REMOTE_ADDR") or ""
    try:
        ip = ipaddress.ip_address(peer)
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_loopback:
            return False
    except ValueError:
        return False
    if any(request.headers.get(h) for h in _FORWARD_HEADERS):
        return False
    return _admin_origin_ok()


def _is_local_process_request() -> bool:
    """True for a request from a program on this machine talking to the node directly (its validator, miner, monitoring):
    the socket peer is loopback, no reverse proxy forwarded it, and no browser sent it (no Origin header). Such requests
    are not rate limited: the seed's own validator was refused (429) by its own node and stopped attesting in time."""
    orig = request.environ.get("werkzeug.proxy_fix.orig") or {}
    peer = orig.get("REMOTE_ADDR") or request.environ.get("REMOTE_ADDR") or ""
    try:
        ip = ipaddress.ip_address(peer)
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_loopback:
            return False
    except ValueError:
        return False
    return not any(request.headers.get(h) for h in _FORWARD_HEADERS) and not request.headers.get("Origin")


def _host_only(value: str) -> str:
    """hostname of a Host header value or of an Origin URL (port and brackets removed)."""
    value = (value or "").strip().lower()
    if "://" in value:
        value = value.split("://", 1)[1]
    value = value.split("/", 1)[0]
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _admin_origin_ok() -> bool:
    """CSRF / DNS-rebinding guard for the node's own admin routes. A browser on the node's machine reaches 127.0.0.1 too,
    so the socket address alone proves nothing: any web page can make it send a POST (even a plain <form>). So:
      * the Host header must be a loopback name (or one listed in ARTCOIN_ADMIN_HOSTS): a rebinding attack arrives with
        the attacker's domain in Host;
      * a browser-sent Origin must be that same host, and Sec-Fetch-Site (sent by every modern browser) must not say
        cross-site / same-site. curl, scripts and the CLI send neither header and pass."""
    allowed = {"localhost", "127.0.0.1", "::1"} | {h.strip().lower() for h in os.environ.get("ARTCOIN_ADMIN_HOSTS", "").split(",") if h.strip()}
    host = _host_only(request.headers.get("Host", ""))
    if host not in allowed:
        return False
    origin = request.headers.get("Origin")
    if origin is not None and _host_only(origin) != host:
        return False
    return request.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")


ADMIN_TOKEN_HEADER = "X-Admin-Token"


def _admin_token_ok() -> bool:
    """The admin token (cookie auth, like Bitcoin Core's .cookie): a request must also carry the token that only the node's
    operator can read (<data dir>/admin.token, mode 0600, or ARTCOIN_ADMIN_TOKEN). The loopback checks alone depended on the
    reverse proxy: nginx in its default setup sends neither X-Forwarded-For nor the public Host, so a request from the
    internet looked local and reached the admin routes (review of release67)."""
    import hmac
    from flask import current_app
    want = current_app.config.get("ADMIN_TOKEN") or os.environ.get("ARTCOIN_ADMIN_TOKEN", "").strip()
    got = request.headers.get(ADMIN_TOKEN_HEADER, "")
    return bool(want) and hmac.compare_digest(got.encode(), want.encode())


def _local_only(fn):
    @functools.wraps(fn)
    def wrapper(*a, **k):
        if not _is_local_admin_request():
            return jsonify({"ok": False,
                            "error": "Admin endpoint: only reachable from the node's own machine (use SSH)"}), 403
        if not _admin_token_ok():
            from flask import current_app
            return jsonify({"ok": False, "error": f"Admin endpoint: send the {ADMIN_TOKEN_HEADER} header "
                            f"(the token is in {current_app.config.get('ADMIN_TOKEN_FILE') or 'ARTCOIN_ADMIN_TOKEN'})"}), 403
        return fn(*a, **k)
    return wrapper


def admin_token_for(chain) -> tuple:
    """(token, file or None): ARTCOIN_ADMIN_TOKEN, else <data dir>/admin.token (created 0600 on first start), else a random
    token for this process only (a node without a database: tests, tools)."""
    import secrets
    env = os.environ.get("ARTCOIN_ADMIN_TOKEN", "").strip()
    if env:
        return env, None
    store = getattr(chain, "store", None)
    db = getattr(store, "db_path", None) if store is not None else None
    if db and db != ":memory:":
        path = os.path.join(os.path.dirname(os.path.abspath(db)), "admin.token")
        try:
            with open(path) as f:
                tok = f.read().strip()
            if len(tok) >= 32:
                return tok, path
        except OSError:
            pass
        tok = secrets.token_hex(32)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(tok + "\n")
            return tok, path
        except OSError:
            pass
    return secrets.token_hex(32), None


_ADDR_RE   = re.compile(r"ART1[0-9a-f]{72}")
_SEEN_SIGS = {}                       # sha256(signer, message) -> time first seen (replay guard)
_SIG_LOCK  = threading.Lock()
# (C) _SEEN_SIGS lives in memory, so a restart used to re-open the
# 10-minute replay window for every request captured before it. A request
# signed BEFORE this process started can only be a replay (or a very stale
# retry), so it is refused outright -- the client simply signs again.
_PROC_START = time.time()


def _gov_hash(*parts) -> str:
    """Short digest binding free-text fields (description, new_value) to a
    signature without putting them in the signed message verbatim."""
    return hashlib.sha256("|".join(str(x) for x in parts).encode()).hexdigest()[:16]


def _verify_request_signature(data: dict, signer: str, message: str):
    """Shared signature-verification helper for state-changing validator/NFT
    routes. Same pattern already used by /nft/transfer: pubkey -> address
    binding check, a replay-protection timestamp window, then ECDSA
    signature verification over a fixed message string built from the
    request's own (unmodified) field values.

    `signer` is the address the caller claims to be acting as (e.g. the
    staker, or the validator address). `message` must be built by the
    caller from the exact request fields, in a fixed "action:field:...:
    timestamp" format, so the client signs the identical string.

    Returns (ok: bool, error: str | None).
    """
    pubkey    = data.get("public_key", "")
    signature = data.get("signature", "")
    try:
        timestamp = int(data.get("timestamp", 0))
    except (TypeError, ValueError):
        return False, "Invalid timestamp"

    if not all([signer, pubkey, signature]):
        return False, "Missing required field(s): address/public_key/signature"

    now = time.time()
    if abs(now - timestamp) > 600:
        return False, "Timestamp too old/in the future (10 min window)"
    if timestamp < int(_PROC_START):
        return False, "Request was signed before the node (re)started -- sign it again"

    from ..core.sigscheme import verify_sender, FORMAT, MISMATCH, SCHEME
    ok, kind, msg = verify_sender(signer, pubkey, signature, message)
    if not ok:
        if kind == MISMATCH:
            return False, "Public key does not match the claimed address"
        if kind == FORMAT:
            return False, "Invalid public key format"
        if kind == SCHEME:
            return False, msg
        return False, f"Invalid signature: {msg}"

    # Replay guard: a captured request must not be re-submittable inside the 10-minute window. Keyed by WHAT was signed
    # and by whom (signer + sha256 of the message), not by the signature's bytes: one signature has several valid
    # encodings (DER and raw r||s both verify), so a captured request re-sent in the other encoding passed as new
    # (review of release67). The same signer signing the same message twice is the same request.
    key = hashlib.sha256(f"{signer}\x00{message}".encode()).hexdigest()
    with _SIG_LOCK:
        for sg in [k for k, v in _SEEN_SIGS.items() if now - v > 1200]:
            _SEEN_SIGS.pop(sg, None)
        if key in _SEEN_SIGS:
            return False, "Replay detected: this signed request was already used"
        _SEEN_SIGS[key] = now

    return True, None


def _flush_on_exit(chain_ref) -> None:
    """On a clean stop (systemctl stop/restart -> SIGTERM, Ctrl+C), write the chainstate snapshot, so the next start
    replays no blocks (the snapshot is otherwise written every SNAPSHOT_INTERVAL blocks). Waits at most 20 s for the chain
    lock: a stop must never hang on it."""
    try:
        bc = chain_ref[0]
        lock = getattr(bc, "_lock", None)
        if lock is not None and not lock.acquire(timeout=20):
            print("  shutdown: chain busy, chainstate snapshot not written (the next start replays the last blocks)", flush=True)
            return
        try:
            bc.flush_state()
            print(f"  shutdown: chainstate snapshot written at block #{bc.height}", flush=True)
        finally:
            if lock is not None:
                lock.release()
    except Exception as e:
        print(f"  shutdown: chainstate snapshot not written: {type(e).__name__}: {e}", flush=True)


def create_node(chain_ref: list, peers: Set[str],
                miner_w, miner_obj, mining_state: dict,
                testnet: bool = False, port: int = 0) -> tuple:

    # (regression re-fix) this previously ignored any --port CLI
    # argument entirely and always recomputed TESTNET_PORT/DEFAULT_PORT
    # here, so multiple nodes on one machine all tried to bind the same
    # P2P port. create_node() now takes the real `port` the caller resolved
    # (cli.py passes its `port` variable through) and only falls back to
    # the testnet/mainnet default when the caller didn't supply one.
    port     = port or (TESTNET_PORT if testnet else DEFAULT_PORT)
    p2p_port = port + 1000   # REST=5000, P2P=6000

    # Explorer/REST app
    app, _ = _build_rest(chain_ref, peers, miner_w,
                          miner_obj, mining_state, testnet)

    # P2P network
    p2p_net = P2PNetwork(
        host="0.0.0.0", port=p2p_port,
        chain_ref=chain_ref, testnet=testnet)

    # Chain sync
    syncer = ChainSync(chain_ref, p2p_net)
    app.config["ADMIN_TOKEN"], app.config["ADMIN_TOKEN_FILE"] = admin_token_for(chain_ref[0])
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024   # a 1 MB block fits; bigger bodies are refused before they are read
    app.config["TX_RELAY"] = p2p_net.broadcast_tx     # accepted transactions spread to every peer
    app.config["P2P"] = p2p_net
    _geo = app.config.get("GEO")
    if _geo is not None and _geo.enabled:
        p2p_net.geo_country = _geo.country      # report our peers' countries (codes only, network/geo.py) to our peers
    app.config["BLOCK_RELAY"]  = p2p_net.broadcast_block          # blocks posted to /blocks/receive (external miners)
    app.config["ATTEST_RELAY"] = p2p_net.broadcast_attestation    # attestations posted to /attest (validators)
    app.config["ILOCK_RELAY"]  = p2p_net.broadcast_ilock          # ilocks posted to /ilock (validators, InstantLock)

    # Peers learned in earlier runs survive a restart (testnet_data/peers.json): a node can rejoin the
    # network even when the peers it was started with are down.
    _store = getattr(chain_ref[0], "store", None)
    if _store is not None and getattr(_store, "db_path", None):
        p2p_net.peers_file = os.path.join(os.path.dirname(os.path.abspath(_store.db_path)), "peers.json")
        p2p_net.load_identity(os.path.join(os.path.dirname(os.path.abspath(_store.db_path)), "node_key.json"))
        p2p_net.load_peers()
        p2p_net.ilocks_file = os.path.join(os.path.dirname(os.path.abspath(_store.db_path)), "ilocks.json")
        try:
            _n = chain_ref[0].load_ilocks(p2p_net.ilocks_file)
            if _n:
                print(f"  InstantLock: {_n} ilocks from the last run (ilocks.json)", flush=True)
            p2p_net.locked_txs_file = os.path.join(os.path.dirname(p2p_net.ilocks_file), "locked_txs.json")
            _n = chain_ref[0].load_locked_txs(p2p_net.locked_txs_file)
            if _n:
                print(f"  InstantLock: {_n} locked payments are waiting again (locked_txs.json)", flush=True)
        except Exception as e:
            print(f"  InstantLock: ilocks.json not read: {type(e).__name__}: {e}", flush=True)
        import atexit as _atexit
        _atexit.register(lambda: p2p_net._save_locked_txs(time.time(), force=True))
        _atexit.register(lambda: p2p_net._save_ilocks(time.time(), force=True))   # a clean stop keeps the newest ones too
        _atexit.register(lambda: _flush_on_exit(chain_ref))

    def sync_fn():
        for peer_addr in list(peers):
            parts = peer_addr.split(":")
            if len(parts) == 2 and parts[1].isdigit():
                # a seed is redialled forever (with backoff): if it is down now or crashes later,
                # this node reconnects by itself the moment it is back
                p2p_net.add_seed(parts[0], int(parts[1]) + 1000)
                p2p_net.connect(parts[0], int(parts[1]) + 1000)
        syncer.start_sync()

    # Do not mine before this node has the network's chain (network/sync.py MiningGate). "Solo" = started without
    # any peer or seed: the first node of a new network may mine on its own.
    gate = MiningGate(chain_ref, p2p_net, solo=not peers)
    app.config["MINING_GATE"] = gate

    def mining_loop():
        last_reject = ["", 0.0]          # (message, time) -> log a repeated rejection at most every 30 s
        last_wait   = ["", 0.0]          # same for "mining paused: syncing ..."
        while mining_state["active"]:
            c    = chain_ref[0]
            ready, why = gate.check()
            if not ready:
                _now = time.time()
                if why.split(":")[0] != last_wait[0].split(":")[0] or _now - last_wait[1] > 30:
                    print(f"  ⏳ Mining paused: {why}")
                    last_wait[0], last_wait[1] = why, _now
                time.sleep(1)
                continue
            if last_wait[0]:
                print(f"  ⛏  Synced at block {c.height}: mining")
                last_wait[0] = ""

            # (design decision, resolved) mining license
            # requirement removed -- mining is permissionless at every
            # height now. See Blockchain.check_mining_license()'s
            # docstring in core/blockchain.py for the reasoning.

            cand = c.create_candidate(miner_w.address)
            # stop at once when mining is switched off (/node/mine/stop) or when the tip moved on
            # (another miner found this height): grinding a stale candidate is wasted work
            stale = lambda c=c, i=cand.index: (not mining_state["active"]) or c.height >= i
            res  = miner_obj.mine(cand, cand.difficulty, max_nonce=5_000_000, stale_check=stale)
            if res and mining_state["active"]:
                ok, msg = chain_ref[0].submit_block(res)
                if ok:
                    print(f"  ✅ Block #{res.index} | {res.nft['rarity'] if res.nft else '-'}")
                    p2p_net.broadcast_block(res)
                    # Persistence: with a SQLite store the block was already
                    # appended inside submit_block() (O(1)). Only the legacy
                    # JSON mode rewrites the whole chain after every block.
                    if not chain_ref[0].store:
                        try:
                            chain_ref[0].save(
                                os.path.join("data", "chain.json"))
                        except Exception:
                            pass
                else:
                    _now = time.time()
                    if msg != last_reject[0] or _now - last_reject[1] > 30:
                        print(f"  ⚠️ mining: block #{res.index} rejected by own node: {msg}", flush=True)
                        last_reject[0], last_reject[1] = msg, _now
                    import re as _re
                    _m = _re.match(r"Invalid transaction ([0-9a-f]{6,64})", msg or "")
                    if _m:
                        _n = chain_ref[0].evict_pending(_m.group(1))
                        if _n:
                            print(f"  🧹 mining: dropped {_n} pending item(s) {_m.group(1)} that made our blocks invalid", flush=True)
                    time.sleep(1.0)
            time.sleep(0.1)

    def start_mining():
        """Switch mining on and make sure the mining thread runs (a node started with --no-mine has none yet)."""
        mining_state["active"] = True
        t = mining_state.get("_thread")
        if t is None or not t.is_alive():
            t = threading.Thread(target=mining_loop, daemon=True)
            mining_state["_thread"] = t
            t.start()
    mining_state["_start"] = start_mining

    return app, p2p_net, syncer, sync_fn, mining_loop


def run_attest_loop(chain_ref, wallets, state: dict, interval: float = 1.0, relay=None, guard=None):
    """Validator node loop: sign every block of the window that these validator
    wallets have not attested yet and hand the attestation to the node. Meant
    for the operator's own node (`cli.py node --attest-wallet ...`); remote
    validators run `validator/standalone.py attest` against a node's REST API.
    every signature goes through the double-signing guard (validator/guard.py); without one given, an in-memory guard is
    used (it forgets on restart: pass a file-backed one in production)."""
    from ..validator.guard import AttestGuard
    guard = guard or AttestGuard()
    while state.get("active", True):
        try:
            c = chain_ref[0]
            for w in wallets:
                promises = guard.locked_by(w.address) if hasattr(guard, "locked_by") else {}
                for item in c.attest_todo(w.address):
                    if promises and _attest_contradicts(c, item["height"], item["hash"], promises, guard, w.address):
                        continue                         # InstantLock: never attest a block against our own lock (slashable)
                    if not guard.record(w.address, item["height"], item["hash"]):
                        continue                         # a different block was signed at this height: never sign twice
                    tx = w.create_attestation(c.chain_id, item["height"], item["hash"])
                    ok, msg = c.add_attestation(tx)
                    if ok and msg == ATTEST_NEW and relay:      # tell the other nodes too: whoever finds the
                        relay(tx)                                # next block must be able to include it
        except Exception as e:                       # never let the loop die
            print(f"  ⚠️ attest loop: {e}")
        time.sleep(interval)


def _attest_contradicts(c, height: int, block_hash: str, promises: dict, guard=None, validator=None) -> bool:
    """Does the block (height, hash) of our chain, or an ancestor since our oldest ilock promise, contradict a promise that
    still binds us? A promise binds no more once it can no longer have become a lock (promise_void; rules v13)."""
    from ..core.instantlock import attest_conflict
    if height >= len(c.chain) or c.chain[height].hash != block_hash:
        return True                                      # not on our chain: do not sign what we cannot check
    from ..core import constants as C
    promises = dict(promises)
    while promises:
        lo = max(0, min(p["h"] for p in promises.values()) - 2, height - C.MAX_REORG_DEPTH)
        k = attest_conflict(c.chain[lo:height + 1], promises, height)
        if k is None:
            return False
        if not promise_void(c.ilock_votes(k[0], k[1], promises[k]["h"]), promises[k]["tx"]):
            return True
        promises.pop(k)
        if guard is not None and validator and hasattr(guard, "mark_void"):
            guard.mark_void(validator, k[0], k[1])
    return False


def promise_void(votes: dict, txh: str) -> bool:
    """From Blockchain.ilock_votes: True if the promise for `txh` can no longer have become a lock -- the ilocks of the
    other transactions for that nonce hold >= 1/3 of the lock weight at the promise's height (no validator signs two),
    and the slashing rule that needs a formed lock (C.ILOCK_PROOF_HEIGHT) applies from the next block on."""
    if not votes.get("proof_rule") or not votes.get("weights_known"):
        return False
    total = int(votes.get("total") or 0)
    other = sum(int(w) for t, w in (votes.get("txs") or {}).items() if t != txh)
    return total > 0 and 3 * other >= total


def run_ilock_loop(chain_ref, wallets, state: dict, interval: float = 0.2, relay=None, guard=None):
    """Validator node loop for InstantLock (docs/31-instant-lock.md): lock every mempool transaction that qualifies, at most
    one transaction per (sender, nonce) ever (the guard records the promise on disk before the signature leaves)."""
    from ..validator.guard import AttestGuard
    from ..core.instantlock import sign_ilock
    guard = guard or AttestGuard()
    while state.get("active", True):
        try:
            c = chain_ref[0]
            for w in wallets:
                todo, h = c.ilock_todo(w.address), c.height
                items = [(i["from"], i["nonce"], i["tx"]) for i in todo]
                allowed = guard.record_ilocks(w.address, items, h) if hasattr(guard, "record_ilocks") else \
                    [x for x in items if guard.record_ilock(w.address, *x, h)]
                for sender, nonce, txh in allowed:       # (a nonce locked for another transaction is never signed twice)
                    m = sign_ilock(w, c.chain_id, h, sender, nonce, txh)
                    ok, msg = c.add_ilock(m)
                    if ok and msg == "new" and relay:
                        relay(m)
                # offered another transaction for a nonce it already promised: the store lost its ilock -- add it again
                promises = getattr(guard, "ilocks", {}).get(w.address, {})
                for sender, nonce, txh in [x for x in items if x not in allowed]:
                    e = promises.get(f"{sender}:{int(nonce)}")
                    if e is None:
                        continue
                    m = sign_ilock(w, c.chain_id, int(e["h"]), sender, nonce, e["tx"])
                    ok, msg = c.add_ilock(m)
                    if ok and msg == "new" and relay:
                        relay(m)
        except Exception as e:
            print(f"  ⚠️ ilock loop: {e}")
        time.sleep(interval)


def _build_rest(chain_ref, peers, miner_w, miner_obj,
                mining_state, testnet):
    """REST API + Explorer"""
    try:
        import requests as hr
    except ImportError:
        hr = None

    app = create_explorer(chain_ref, install_lock=False)   # the lock is installed AFTER the rate limiter

    # (production infra) behind the Caddy/nginx reverse proxy in
    # deploy/Caddyfile, every request would otherwise arrive from
    # 127.0.0.1 as far as Flask/flask-limiter can tell, so
    # get_remote_address()-based rate limiting below would lump every
    # visitor into one shared bucket instead of limiting them individually.
    # ProxyFix makes Flask trust the proxy's X-Forwarded-For/-Proto headers
    # (which the Caddyfile explicitly sets) for exactly one hop -- i.e.
    # only trust our own reverse proxy, not arbitrary client-supplied
    # headers. Harmless when run without a proxy (dev server / direct
    # exposure) since nothing sets those headers in that case.
    # Opt-in (ARTCOIN_TRUST_PROXY=1): set by the shipped systemd units, which bind
    # the node to 127.0.0.1 behind Caddy. Set it ONLY when every request reaches
    # the node through your own proxy: docker-compose.yml publishes the node port
    # directly and must NOT set it. It used to be unconditional, which let anyone
    # who reaches the node port DIRECTLY spoof X-Forwarded-For and so bypass the
    # per-IP rate limits.
    if os.environ.get("ARTCOIN_TRUST_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    # ── Rate limiting ──────────────────────────────────────────
    from . import ratelimit_storage as _rls      # noqa: F401  registers the "artmem://" store
    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        default_limits=[os.environ.get("ARTCOIN_READ_RATE", "200 per minute")],
        storage_uri="artmem://",            # artcoin/network/ratelimit_storage.py: one sweeper thread, no KeyError
    )
    if os.environ.get("ARTCOIN_LIMIT_LOCAL") != "1":
        limiter.request_filter(_is_local_process_request)
    install_chain_lock(app, chain_ref)      # after the limiter: rejected requests never wait for the lock

    def broadcast(ep, data):
        if not hr: return
        for p in list(peers):
            try: hr.post(f"http://{p}{ep}", json=data, timeout=3)
            except: pass

    # ── Node info ─────────────────────────────────────────────
    @app.route("/node/info")
    @_local_only
    def node_info():
        c = chain_ref[0]
        return jsonify({
            "node":            "ArtCoin",
            "version":         2,
            "testnet":         testnet,
            "chain_id":        c.chain_id,
            "address":         miner_w.address,
            "height":          c.height,
            "difficulty":      difficulty_bits(c.difficulty),
            "difficulty_compact": c.difficulty,
            "mining":          mining_state["active"],
            "peers":           list(peers),
            "validator_phase": c.validator_active(),
        })

    @app.route("/node/peers", methods=["GET"])
    @_local_only
    def node_peers():
        return jsonify({"peers": list(peers)})

    @app.route("/node/peers/add", methods=["POST"])
    @_local_only
    def node_add_peer():
        p = (request.json or {}).get("peer", "").strip()
        if not p: return jsonify({"error": "peer required"}), 400
        peers.add(p)
        net = app.config.get("P2P")
        parts = p.split(":")
        if net is not None and len(parts) == 2 and parts[1].isdigit():
            net.add_seed(parts[0], int(parts[1]) + 1000)       # connect now, and stay connected
        return jsonify({"ok": True, "peers": list(peers)})

    from .geo import GeoTracker
    geo = app.config.setdefault("GEO", GeoTracker())

    @app.route("/network/map", methods=["GET"])
    @limiter.limit("60 per minute")
    def network_map():
        """Public, coarse network map: per-country counts of connected P2P nodes, and of miners / validators that used this
        node's API in the last hour. No IP address is stored or returned, and nothing at all while there are only a few of
        them ({"few": true}; the operator sees it with ?key=, ARTCOIN_MAP_KEY). See network/geo.py."""
        net = app.config.get("P2P")
        ips = []
        if net is not None:
            for i in net.get_peer_info():
                if i.get("connected"):
                    ips.append(str(i.get("addr", "")).rsplit(":", 1)[0])
        snap = geo.snapshot(ips)
        snap["edges"] = net.country_edges() if net is not None else []     # country pairs reported by peers, no addresses
        from .geo import public_view
        return jsonify(public_view(snap, request.args.get("key", "")))

    @app.route("/node/p2p", methods=["GET"])
    @_local_only
    def node_p2p():
        """The REAL peer-to-peer state (the /node/peers list is only what was configured)."""
        net = app.config.get("P2P")
        if net is None:
            return jsonify({"connected": [], "seeds": [], "known": []})
        info = [i for i in net.get_peer_info() if i["connected"]]
        bc = chain_ref[0]
        return jsonify({"node_id": net.node_id, "connected": info, "connected_count": len(info),
                        "seeds": sorted(net.seeds), "known": sorted(net.known_peers)[:200],
                        "last_reorg_error": bc.__dict__.get("last_reorg_error"),
                        "side_blocks": len(bc.side_blocks), "bad_blocks": len(bc.__dict__.get("_bad_blocks", ()))})

    @app.route("/node/mine/start", methods=["POST"])  # POST: a GET could be fired by any web page (CSRF)
    @_local_only
    def mine_start():
        t = mining_state.get("_thread")
        if mining_state["active"] and (t is None or t.is_alive()):
            return jsonify({"msg": "Mining already running"})
        start = mining_state.get("_start")
        if start is not None:
            start()                      # also starts the mining thread of a node launched with --no-mine
        else:
            mining_state["active"] = True
        return jsonify({"ok": True, "msg": "Mining started"})

    @app.route("/node/mine/stop", methods=["POST"])  # POST: a GET could be fired by any web page (CSRF)
    @_local_only
    def mine_stop():
        mining_state["active"] = False
        return jsonify({"ok": True, "msg": "Mining stopped"})

    @app.route("/node/stats")
    @_local_only
    def node_stats():
        s = chain_ref[0].stats()
        if miner_obj is not None:                    # a node started without a miner (a seed, a validator's node)
            s.update(miner_obj.get_stats())
        s["peers"]  = list(peers)
        s["mining"] = mining_state["active"]
        s["testnet"]= testnet
        return jsonify(s)

    @app.route("/node/state_hash")
    @_local_only
    def node_state_hash():
        """Digest of the whole consensus state at the tip. Two implementations
        (Python reference / Rust core) or two nodes that agree on the chain must
        return the same value for the same height."""
        from ..core.state_hash import state_hash
        bc = chain_ref[0]
        with bc._lock:
            return jsonify({"height": bc.height, "tip": bc.last_block.hash, "chain_id": bc.chain_id,
                            "state_hash": state_hash(bc)})

    @app.route("/node/sync", methods=["POST"])
    @_local_only
    def node_sync():
        """
        Checks peers for a longer chain and only replaces after FULLY
        VALIDATING it (-- there used to be no sync route at all,
        only an unvalidated standalone `resync()` helper).
        """
        from ..core.blockchain import Blockchain
        c = chain_ref[0]
        candidate = Blockchain.resync(list(peers), testnet=testnet)
        if not candidate:
            return jsonify({"ok": False, "msg": "Could not fetch data from peers"})
        # M2: {"force_deep": true} = the operator accepts a heavier chain that forks deeper than the finality depth (after a
        # long network partition); ChainLocks and hardcoded checkpoints still apply
        force = bool((request.get_json(silent=True) or {}).get("force_deep"))
        ok, msg = c.try_replace_chain(candidate, force_deep=force)
        return jsonify({"ok": ok, "msg": msg, "height": c.height})

    @app.route("/node/save", methods=["POST"])  # POST: a GET could be fired by any web page (CSRF)
    @_local_only
    def node_save():
        try:
            os.makedirs("data", exist_ok=True)
            chain_ref[0].save(os.path.join("data", "chain.json"))
            return jsonify({"ok": True})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)})

    # ── State-changing operations are NOT routes ───────────────
    # NFT transfers/merges, validator registration/exit/commission/name, staking,
    # claims and governance are signed transactions (core/actions.py): POST them
    # to /tx/receive (any node; they spread to every node and every node applies
    # them identically when a block confirms them). Only read-only views live here.
    @app.route("/nft/merge/options/<addr>")
    def nft_merge_options(addr):
        from ..core.nft_ops import get_merge_options
        opts = get_merge_options(addr, chain_ref[0].nfts)
        return jsonify({"address": addr, "options": opts})

    @app.route("/nft/license/<addr>")
    def nft_license(addr):
        """Informational only -- NOT a mining gate (that requirement was
        removed, see Blockchain.check_mining_license()'s docstring).
        Reports whether `addr` currently holds an unstaked NFT, for UI
        display purposes only."""
        from ..core.nft_ops import check_mining_license
        owns_nft, msg = check_mining_license(addr, chain_ref[0].nfts)
        return jsonify({"address": addr, "owns_unstaked_nft": owns_nft,
                         "msg": msg, "mining_requires_license": False})

    # ── Validator (existed at the Blockchain level with full test
    #    coverage, but was never reachable via the REST API at all) ────────
    @app.route("/staker/<addr>")
    def staker_info(addr):
        """Lists every stake `addr` has with ANY validator (regardless of
        which one) -- used by the wallet UI to show "my stakes"."""
        c = chain_ref[0]
        reg = c.registry
        stakes = []
        for validator_addr, stakers in reg.staker_balances.items():
            amt = stakers.get(addr, 0.0)
            if amt > 0:
                stakes.append({"validator": validator_addr, "amount": amt})
        return jsonify({
            "address": addr,
            "stakes": stakes,
            "pending_rewards": c.get_pending_rewards(addr),
        })

    @app.route("/validator/<addr>")
    def validator_info(addr):
        c = chain_ref[0]
        v = c.registry.get_info(addr)
        if not v:
            return jsonify({"error": "Validator not found"}), 404
        info = v.to_dict()
        info["is_active"] = v.is_active(c.height)
        info["pending_rewards"] = c.get_pending_rewards(addr)
        # by registry.py's design, v.stake is the validator's own
        # stake PLUS all delegated stake COMBINED -- exposing it again under
        # the separate name "total_staked" lets standalone CLI tools' APY
        # calculations get a real value instead of 0.
        info["total_staked"] = v.stake
        # commission is now a real, per-validator value, so
        # info["commission"] no longer overwrites the real value already
        # coming from v.to_dict() -- just removed the legacy stub.
        return jsonify(info)

    @app.route("/validator/requirements")
    def validator_requirements_ep():
        return jsonify(chain_ref[0].validator_requirements())

    # ── Governance (same reachability gap as validator above) ──────
    @app.route("/governance")
    def governance_status():
        return jsonify(chain_ref[0].governance_status())

    @app.route("/governance/proposals")
    def governance_proposals():
        active_only = request.args.get("active", "0") == "1"
        return jsonify({"proposals": chain_ref[0].get_proposals(active_only)})

    # ── Mining pool (every state change must be signed by the address it acts for)
    def _pool_auth(d, who_key, action, *fields):
        who = d.get(who_key, "")
        message = ":".join([f"pool_{action}", who] + [str(d.get(f, dflt)) for f, dflt in fields]
                           + [str(d.get("timestamp", 0))])
        ok, err = _verify_request_signature(d, who, message)
        return who, (None if ok else (jsonify({"ok": False, "msg": err}), 401))

    @app.route("/pool/start", methods=["POST"])
    def pool_start():
        d = request.json or {}
        who, bad = _pool_auth(d, "pool_address", "start", ("fee_pct", 0.01))
        if bad: return bad
        ok, msg = chain_ref[0].start_mining_pool(who, float(d.get("fee_pct", 0.01)))
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/pool/join", methods=["POST"])
    def pool_join_ep():
        d = request.json or {}
        who, bad = _pool_auth(d, "address", "join")
        if bad: return bad
        ok, msg = chain_ref[0].pool_join(who)
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/pool/leave", methods=["POST"])
    def pool_leave_ep():
        d = request.json or {}
        who, bad = _pool_auth(d, "address", "leave")
        if bad: return bad
        ok, msg = chain_ref[0].pool_leave(who)
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/pool/share", methods=["POST"])
    def pool_share_ep():
        d = request.json or {}
        who, bad = _pool_auth(d, "address", "share", ("share_hash", ""), ("weight", 1.0))
        if bad: return bad
        ok, msg = chain_ref[0].pool_submit_share(
            who, d.get("share_hash", ""), float(d.get("weight", 1.0)))
        return jsonify({"ok": ok, "msg": msg})

    @app.route("/pool/info")
    def pool_info_ep():
        c = chain_ref[0]
        if not c.mining_pool:
            return jsonify({"active": False})
        return jsonify({"active": True, **c.mining_pool.stats()})

    # ── P2P relay ─────────────────────────────────────────────
    @app.route("/mine/candidate")
    @limiter.limit("120 per minute")
    def mine_candidate():
        """
        Provides an unmined candidate block for external (standalone)
        miners. this endpoint did not exist at all, so
        miner/standalone.py's "fetch candidate -> mine -> submit back"
        model had no server side to talk to.
        """
        miner_addr = request.args.get("miner", "")
        if not miner_addr:
            return jsonify({"error": "?miner=<address> parameter required"}), 400
        if not _ADDR_RE.fullmatch(miner_addr):
            return jsonify({"error": "?miner= must be a valid ART address (ART1 + 72 hex)"}), 400
        payout = request.args.get("payout") or None      # coinbase address when it differs from the NFT receiver (pools)
        if payout is not None and not _ADDR_RE.fullmatch(payout):
            return jsonify({"error": "?payout= must be a valid ART address (ART1 + 72 hex)"}), 400
        sig = request.args.get("signal")                 # governance ids this miner signals for (else the node's ARTCOIN_SIGNAL)
        if sig is not None and (len(sig) > 1100 or not all(c in "0123456789abcdefABCDEF," for c in sig)):
            return jsonify({"error": "?signal= must be comma separated hex proposal ids"}), 400
        gate = app.config.get("MINING_GATE")
        if gate is not None:
            early = gate.opens_in() if hasattr(gate, "opens_in") else 0
            if early:
                return jsonify({"error": gate.opens_text(early), "_retry": min(30, early + 1)}), 503
            ready, why = gate.check()
            if not ready:            # a candidate on a stale tip would only make the miner fork off the network
                return jsonify({"error": f"Node is not synced yet ({why}); try again shortly", "_retry": 10}), 503
        cand = chain_ref[0].create_candidate(miner_addr, signal=sig, payout=payout)
        geo.seen("miner", request.remote_addr)       # (somebody who really gets a block to work on)
        return jsonify(cand.to_dict())

    # ── Validator attestations ────────────────────────────────
    # A validator node proves it is online by signing the blocks it sees. It is
    # paid for block N only if its attestation lands in one of the next
    # ATTEST_WINDOW blocks (see docs/12-validator-nodes.md).
    @app.route("/attest/todo/<addr>")
    @limiter.limit("120 per minute")
    def attest_todo(addr):
        if not _ADDR_RE.fullmatch(addr):
            return jsonify({"ok": False, "error": "Invalid address"}), 400
        if addr in chain_ref[0].registry.validators:
            geo.seen("validator", request.remote_addr)
        c = chain_ref[0]
        return jsonify({"ok": True, "validator": addr, "chain_id": c.chain_id,
                        "height": c.height, "todo": c.attest_todo(addr)})

    @app.route("/attest", methods=["POST"])
    @limiter.limit("120 per minute")
    def attest_submit():
        data = request.json
        if not data or not isinstance(data, dict):
            return jsonify({"ok": False, "error": "Invalid JSON"}), 400
        if len(str(data)) > 4_000:
            return jsonify({"ok": False, "error": "Payload too large"}), 413
        try:
            tx = Transaction.from_dict(data)
            ok, msg = chain_ref[0].add_attestation(tx)
            relay = app.config.get("ATTEST_RELAY")
            if ok and msg == ATTEST_NEW and relay:
                try: relay(tx)                       # every node can include it, whoever finds the next block
                except Exception: pass
            return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)
        except (KeyError, ValueError, TypeError) as e:
            return jsonify({"ok": False, "error": f"Bad attestation: {e}"}), 400

    # ── InstantLock (rules v12, docs/31-instant-lock.md) ──────
    @app.route("/ilock", methods=["POST"])
    @limiter.limit("1200 per minute")
    def ilock_submit():
        """An ilock signed by a validator (remote validators: standalone.py). Spread to every node over P2P."""
        data = request.json
        if not isinstance(data, dict) or len(str(data)) > 4_000:
            return jsonify({"ok": False, "error": "Invalid ilock"}), 400
        ok, msg = chain_ref[0].add_ilock(data)
        relay = app.config.get("ILOCK_RELAY")
        if ok and msg == "new" and relay:
            try: relay({k: data[k] for k in ("validator", "pk", "height", "from", "nonce", "tx", "sig")})
            except Exception: pass
        return jsonify({"ok": ok, "msg": msg}), (200 if ok else 400)

    LONG_POLLS, LONG_POLLS_PER_IP = 16, 5            # requests that may wait at the same time (gunicorn runs 32 threads)
    _polls, _polls_lock = {}, threading.Lock()

    def _is_loopback(ip):
        return ip in ("127.0.0.1", "::1")

    @app.route("/ilock/todo/<addr>")
    @limiter.limit("600 per minute")
    def ilock_todo(addr):
        """Transactions validator `addr` may lock now. ?wait=N (seconds, at most 20): long-poll until there is something."""
        if not _ADDR_RE.fullmatch(addr):
            return jsonify({"ok": False, "error": "Invalid address"}), 400
        try:
            wait = max(0.0, min(20.0, float(request.args.get("wait", 0))))
        except ValueError:
            wait = 0.0
        # A waiting request occupies one of the server's threads: eight of them, sent by anybody for any validator's address,
        # stopped the whole REST API. Over the limits the answer comes at once ("busy"; a validator asks again in 2 s).
        ip, slot = request.remote_addr or "", False
        if wait > 0:
            with _polls_lock:
                own = _is_loopback(ip)
                if own or (sum(_polls.values()) < LONG_POLLS and _polls.get(ip, 0) < LONG_POLLS_PER_IP):
                    slot = not own
                    if slot: _polls[ip] = _polls.get(ip, 0) + 1
                else:
                    wait = 0.0
        try:
            return _ilock_todo(addr, wait, busy=(wait == 0.0 and not slot))
        finally:
            if slot:
                with _polls_lock:
                    _polls[ip] -= 1
                    if not _polls[ip]: del _polls[ip]

    def _ilock_todo(addr, wait, busy):
        c, end = chain_ref[0], time.time() + wait
        with c._lock:                    # this route runs without the request-wide chain lock (it long-polls)
            active, height, cid = addr in c.ilock_weights(), c.height, c.chain_id
        if not active:
            # InstantLock not active (before its height, too few validators) or `addr` not in the lock set: answer at once
            return jsonify({"ok": True, "validator": addr, "chain_id": cid, "height": height, "todo": [], "active": False})
        todo = c.ilock_todo(addr)        # takes the chain lock briefly
        while not todo and time.time() < end:
            time.sleep(0.1)              # waits WITHOUT the lock: blocks, transactions and other requests go on
            c = chain_ref[0]
            todo = c.ilock_todo(addr)
        with c._lock:
            height, cid = c.height, c.chain_id
        return jsonify({"ok": True, "validator": addr, "chain_id": cid, "height": height, "todo": todo, "active": True, "busy": busy})

    @app.route("/ilock/votes/<sender>/<int:nonce>")
    @limiter.limit("600 per minute")
    def ilock_votes(sender, nonce):
        """The ilocks this node holds for (sender, nonce), weighed at ?h= (a validator's promise height): lets a validator see
        that a promise it made can no longer become a lock (docs/31-instant-lock.md, rules v13)."""
        if not re.fullmatch(r"[A-Za-z0-9]{1,128}", sender or ""):
            return jsonify({"ok": False, "error": "Invalid sender"}), 400
        try:
            h = int(request.args.get("h", ""))
        except ValueError:
            return jsonify({"ok": False, "error": "h (the promise's height) is required"}), 400
        return jsonify({"ok": True, **chain_ref[0].ilock_votes(sender, nonce, h)})

    @app.route("/ilock/<txh>")
    def ilock_get(txh):
        """InstantLock status of an unmined transaction and the signatures this node holds."""
        if not re.fullmatch(r"[0-9a-f]{64}", txh or ""):
            return jsonify({"ok": False, "error": "Invalid transaction hash"}), 400
        c = chain_ref[0]
        sigs = []
        for per_tx in list(c.ilocks.by_key.values()):
            sigs.extend(per_tx.get(txh, {}).values())
        return jsonify({"ok": True, "tx": txh, **c.ilock_status(txh), "ilocks": sigs})

    @app.route("/blocks/receive", methods=["POST"])
    @limiter.limit(os.environ.get("ARTCOIN_BLOCK_RATE", "20 per minute"))   # DoS protection (tunable for very fast block times)
    def rx_block():
        data = request.json
        if not data or not isinstance(data, dict):
            return jsonify({"ok": False, "msg": "Invalid JSON"}), 400
        if len(str(data)) > 2_000_000:        # 2MB max
            return jsonify({"ok": False, "msg": "Payload too large"}), 413
        try:
            b = Block.from_dict(data)
            ok, msg = chain_ref[0].submit_block(b)
            relay = app.config.get("BLOCK_RELAY")
            if ok and relay:
                try: relay(b)                        # a block an external miner posted here must reach the whole network,
                except Exception: pass               # not only this node (it used to be broadcast only for the node's OWN mining)
            return jsonify({"ok": ok, "msg": msg})
        except (KeyError, ValueError, TypeError, UnicodeError) as e:
            return jsonify({"ok": False, "msg": f"Bad block: {e}"}), 400
        except Exception as e:
            return jsonify({"ok": False, "msg": str(e)}), 500

    @app.route("/tx/receive", methods=["POST"])
    @limiter.limit(lambda: os.environ.get("ARTCOIN_TX_RATE", "100 per minute"))   # an operator may raise it on its own node
    def rx_tx():
        """Every user transaction -- transfers AND actions (NFT transfer/merge,
        validator registration, stake, claim, governance...) -- arrives here,
        signed by its owner. Actions are dry-run against the current tip, so a
        refusal is reported immediately."""
        data = request.json
        if not data or not isinstance(data, dict):
            return jsonify({"ok": False, "error": "Invalid JSON"}), 400
        if len(str(data)) > 20_000:           # 20KB max per TX
            return jsonify({"ok": False, "error": "Payload too large"}), 413
        try:
            tx = Transaction.from_dict(data)
            ok, msg = chain_ref[0].add_transaction(tx)  # calls validate_tx
            relay = app.config.get("TX_RELAY")
            if ok and relay:
                try: relay(tx)
                except Exception: pass
            return jsonify({"ok": ok, "msg": msg})
        except (KeyError, ValueError, TypeError, UnicodeError) as e:
            return jsonify({"ok": False, "error": f"Bad tx: {e}"}), 400
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    # 429 handler
    @app.errorhandler(429)
    def rate_limit_handler(e):
        return jsonify({"ok": False, "error": "Rate limit exceeded", "retry_after": str(e.retry_after)}), 429

    return app, broadcast
