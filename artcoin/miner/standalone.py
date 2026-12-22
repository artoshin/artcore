#!/usr/bin/env python3
"""
ArtCoin -- Standalone Miner
══════════════════════════
Only this one file is needed! (+ pip install ecdsa mnemonic requests)

Usage:
  python miner_standalone.py                        # create a new wallet and mine
  python miner_standalone.py --wallet wallet.json   # use an existing wallet
  python miner_standalone.py --node http://localhost:5000
  python miner_standalone.py --restore              # restore from a seed phrase
"""

import sys, os, hashlib, hmac, math, time, json, argparse, threading, itertools

# Run as a script (`python3 artcoin/validator/standalone.py ...`) only this folder is on sys.path: put the project root on it,
# so that `import artcoin.*` (the banner, the shared constants) works from any working directory.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

ARTOSHI = 100_000_000  # 1 ART = 10^8 artoshi (matches core/units.py)

# ── PoAW inline (in case the dependency is unavailable) ──────────
# these next 3 functions did NOT EXACTLY MATCH core/poaw.py (a
# different algorithm, different weights), so this standalone miner's
# local scoring had NO RELATION WHATSOEVER to the real node's acceptance
# decision -- it was purely a screen preview with zero effect on the real
# network. Now the algorithm and weights EXACTLY MATCH core/poaw.py.
GRID = 16
CHARS = " ·:;+*?%$@█"

def pixel_char(v): return CHARS[int(v/15*(len(CHARS)-1))]

def _extend_hash(h, length=256):
    ext = h
    while len(ext) < length:
        ext += hashlib.sha256(ext.encode()).hexdigest()
    return ext[:length]

def hash_to_grid(h):
    ext = _extend_hash(h.ljust(64, "0"), GRID*GRID)
    return [[int(ext[r*GRID+c], 16) for c in range(GRID)] for r in range(GRID)]

def _round_div(num, den):
    return (2 * num + den) // (2 * den)

def aesthetic_score(h):
    """EXACT integer twin of core/poaw.py (ten-thousandths, half-up) -- see docs/poaw_vectors.json."""
    g = hash_to_grid(h)
    n = GRID; cells = n * n; S = 10000
    hit = 0
    for r in range(n):
        for c in range(n//2):
            if g[r][c] == g[r][n-1-c]: hit += 1
    for r in range(n//2):
        for c in range(n):
            if g[r][c] == g[n-1-r][c]: hit += 1
    sym = _round_div(hit * S, cells)
    seen = set()
    for row in g: seen.update(row)
    ent = len(seen) * S // 16
    tot = sum(sum(row) for row in g)
    bden = 15 * cells
    bal = _round_div((bden - abs(2 * tot - bden)) * S, bden)
    td = 0
    for r in range(n):
        for c in range(n):
            if c+1 < n: td += abs(g[r][c]-g[r][c+1])
            if r+1 < n: td += abs(g[r][c]-g[r+1][c])
    hden = 15 * 2 * n * (n - 1)
    har = _round_div((hden - td) * S, hden)
    total = _round_div(3*sym + 3*ent + 2*bal + 2*har, 10)
    return {"symmetry":sym/S, "entropy":ent/S, "harmony":har/S, "balance":bal/S,
            "total":total/S, "symmetry_q":sym, "entropy_q":ent, "balance_q":bal,
            "harmony_q":har, "total_q":total, "grid":g}

def compact_to_target(compact):
    """EXACTLY matches core/difficulty.py.compact_to_target() (Bitcoin nBits)."""
    compact = int(compact)
    if compact <= 0: return 0
    size = compact >> 24
    mantissa = compact & 0x007FFFFF
    if compact & 0x00800000: return 0
    if size <= 3: return mantissa >> (8 * (3 - size))
    return mantissa << (8 * (size - 3))

def difficulty_bits(compact):
    """Display only: bits of work a compact target represents."""
    t = compact_to_target(compact)
    return round(256 - math.log2(t), 2) if t > 0 else 0.0

def meets_difficulty(h, diff):
    """EXACTLY matches core/poaw.py.meets_difficulty(): `diff` is the block
    header's compact target (0 = PoW disabled); the hash, read as an integer,
    must be <= that target. The aesthetic score is NOT part of this check
    (it only decides NFT rarity)."""
    if diff <= 0: return True
    try:
        return int(h, 16) <= compact_to_target(diff)
    except (ValueError, TypeError):
        return False

# ── Wallet inline ────────────────────────────────────────────────
try:
    from ecdsa import SigningKey, SECP256k1
    ECDSA_OK=True
except ImportError:
    ECDSA_OK=False
try:
    from mnemonic import Mnemonic
    MNEMONIC_OK=True
except ImportError:
    MNEMONIC_OK=False

ADDRESS_PREFIX = "ART1"

def pub_to_address(spend_key_hex):
    """Matches core/security.py derive_address() exactly: the spend key is the 64-byte ECDSA public key followed by the
    32-byte rescue commitment, address = "ART1" + hex(SHA-256("artcoin-addr-v1" || spend key)) + 4-byte checksum."""
    key = bytes.fromhex(spend_key_hex)
    if len(key) != 96:
        raise ValueError("a spend key has 96 bytes")
    h = hashlib.sha256(b"artcoin-addr-v1" + key).digest()
    cs = hashlib.sha256(hashlib.sha256(h).digest()).digest()[:4]
    return ADDRESS_PREFIX + (h + cs).hex()


def rescue_commitment(entropy, account=0):
    """Self-contained copy of core/rescue.py commitment(): SHA-256 of the LM-OTS (RFC 8554, SHA256_N32_W4) public key of the
    rescue key that the seed phrase derives. Kept here so this one file can still create a complete wallet."""
    H = lambda *p: hashlib.sha256(b"".join(p)).digest()
    m = H(entropy, b"ARTCOIN-V2-RESCUE", account.to_bytes(4, "big"))
    I, q, sd = H(m, b"I")[:16], (0).to_bytes(4, "big"), H(m, b"SEED")
    ys = []
    for i in range(67):
        t = H(I, q, i.to_bytes(2, "big"), b"\xff", sd)
        for j in range(15):
            t = H(I, q, i.to_bytes(2, "big"), bytes([j]), t)
        ys.append(t)
    return H((3).to_bytes(4, "big") + I + q + H(I, q, b"\x80\x80", *ys))

SEED_TAG = b"ARTCOIN-V2-SEED"          # phrases made before the standard derivation ("v2")


def phrase_keys(phrase):
    """Self-contained copy of artcoin/wallet/hd.py phrase_keys() for account 0: (spend private key, rescue secret) by
    BIP39 / BIP32 / BIP44, m/44'/4280916'/0'/0/0 and m/8554'/4280916'/0'."""
    H, N = 0x80000000, SECP256k1.order
    def child(chain, data, parent):
        i = hmac.new(chain, data, hashlib.sha512).digest()
        il = int.from_bytes(i[:32], "big"); k = (il + parent) % N
        if il >= N or k == 0: raise ValueError("this seed phrase gives an invalid key: use another one")
        return k, i[32:]
    seed = hashlib.pbkdf2_hmac("sha512", " ".join(phrase.split()).encode(), b"mnemonic", 2048, 64)
    out = []
    for path in ((44 + H, 4280916 + H, H, 0, 0), (8554 + H, 4280916 + H, H)):
        k, c = child(b"Bitcoin seed", seed, 0)
        for n in path:
            raw = k.to_bytes(32, "big")
            head = b"\x00" + raw if n >= H else SigningKey.from_string(raw, curve=SECP256k1).get_verifying_key().to_string("compressed")
            k, c = child(c, head + n.to_bytes(4, "big"), k)
        out.append(k.to_bytes(32, "big"))
    return tuple(out)


def _wallet_from_seed(name, phrase, seed, rescue_secret, derivation=None):
    """Build the wallet dict from a 32-byte private key. Besides the original keys it carries the
    field names cli.py / the web wallet use (label, private_key_hex, public_key_hex), so the SAME
    file can be loaded by `cli.py` or imported into the web wallet."""
    if ECDSA_OK:
        sk=SigningKey.from_string(seed,curve=SECP256k1); vk=sk.get_verifying_key()
        priv=sk.to_string().hex(); pub=vk.to_string().hex() + rescue_commitment(rescue_secret).hex()
    else:
        raise SystemExit("The 'ecdsa' package is missing: pip install -r requirements.txt   (no wallet was created)")
    return {"name":name,"label":name,"seed_phrase":phrase,**({"derivation":derivation} if derivation else {}),
            "private_key":priv,"public_key":pub,
            "private_key_hex":priv,"public_key_hex":pub,
            "address":pub_to_address(pub)}


def generate_wallet(name="miner"):
    # Same scheme as artcoin/wallet/wallet.py (cli.py wallet, web wallet v5):
    # 16 random bytes -> 12-word BIP39 phrase; keys by BIP32 / BIP44 (docs/33-seed-derivation.md).
    # Without the mnemonic package there is no 12-word phrase, and a wallet without one cannot be restored
    # in any other ArtCoin wallet: refuse instead of writing such a file.
    if not MNEMONIC_OK:
        raise SystemExit("The 'mnemonic' package is missing. Activate your virtual environment or run: "
                         "pip install -r requirements.txt   (no wallet was created)")
    entropy=os.urandom(16)
    return restore_wallet(Mnemonic("english").to_mnemonic(entropy), name)


def restore_wallet(phrase, name="miner", legacy=False, scheme="bip44"):
    """scheme="v2" restores a phrase made before the standard derivation (release 73 and earlier); legacy=True one made
    by a miner older than that (the first 32 bytes of the BIP39 seed as the key)."""
    if not MNEMONIC_OK: raise RuntimeError("pip install mnemonic")
    if not ECDSA_OK:
        raise SystemExit("The 'ecdsa' package is missing: pip install -r requirements.txt   (no wallet was created)")
    mn=Mnemonic("english")
    entropy=bytes(mn.to_entropy(phrase))                      # raises on a mistyped phrase
    if legacy:
        return _wallet_from_seed(name, phrase, mn.to_seed(phrase)[:32], entropy)
    if scheme == "v2":
        return _wallet_from_seed(name, phrase, hashlib.sha256(entropy+SEED_TAG).digest(), entropy)
    key, rescue_secret = phrase_keys(phrase)
    return _wallet_from_seed(name, phrase, key, rescue_secret, "bip44")

def save_wallet(w, path):
    """Write a wallet file readable by its owner only (0600): it holds the seed phrase in clear. A miner's wallet only
    receives; keep large amounts in an encrypted wallet (`cli.py wallet`) and the seed phrase written down offline."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({**w,"WARNING":"NEVER SHARE YOUR SEED PHRASE WITH ANYONE!"},f,indent=2)
    try:
        os.chmod(path, 0o600)                     # an existing file keeps its old mode through O_TRUNC
    except OSError:
        pass

def load_wallet(path):
    with open(path) as f: return json.load(f)

# ── Node API client ──────────────────────────────────────────────
try:
    import requests as hr
    REQUESTS_OK=True
except ImportError:
    REQUESTS_OK=False

def _reply(r):
    """JSON body of a node reply. A rate-limited (429) or otherwise odd reply
    becomes a dict the mining loop understands instead of a KeyError."""
    try:
        data = r.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if r.status_code == 429:
        data.setdefault("error", "Rate limit exceeded")
        data.setdefault("msg",   "Rate limited by the node -- slowing down")
        data["_retry"] = 5
    return data

_PREFERRED = {}     # node list string -> index of the node that answered last


def node_urls(node_url):
    """`--node` may be ONE url or several separated by commas: 'http://a:5001,http://b:5001'."""
    return [u.strip().rstrip("/") for u in str(node_url).split(",") if u.strip()]


def _failover(node_url, call):
    """call(url) on the node that answered last, then on the others; raises only if ALL fail.
    A miner therefore keeps mining (and its found blocks are not lost) when one node dies."""
    urls = node_urls(node_url)
    start = _PREFERRED.get(node_url, 0) % len(urls)
    last = None
    for k in range(len(urls)):
        i = (start + k) % len(urls)
        try:
            res = call(urls[i])
            if _PREFERRED.get(node_url, 0) != i and len(urls) > 1:
                print(f"  {YL}switched to node {urls[i]}{RS}")
            _PREFERRED[node_url] = i
            return res
        except Exception as e:
            last = e
    raise last


def get_candidate(node_url, miner_addr):
    # v5 governance: ARTCOIN_SIGNAL=<id16>[,<id16>...] makes the node write `gov:<id16>` signals into this miner's coinbase
    params = {"miner": miner_addr}
    sig = os.environ.get("ARTCOIN_SIGNAL", "").strip()
    if sig:
        params["signal"] = sig
    return _failover(node_url, lambda u: _reply(hr.get(f"{u}/mine/candidate", params=params, timeout=10)))

def submit_block(node_url, block_data):
    return _failover(node_url, lambda u: _reply(hr.post(f"{u}/blocks/receive", json=block_data, timeout=10)))

def get_stats(node_url):
    return _failover(node_url, lambda u: hr.get(f"{u}/stats", timeout=5).json())

def get_balance(node_url, address):
    # /balance/<address> endpoint never existed on the real node --
    # the actual explorer/node endpoint is /address/<addr>, returning a
    # dict with a "balance" key (int artoshi).
    return _failover(node_url, lambda u: hr.get(f"{u}/address/{address}", timeout=5).json())

# ── Mining loop ──────────────────────────────────────────────────
RS="\033[0m"; BD="\033[1m"; CY="\033[96m"; GR="\033[92m"
YL="\033[93m"; MG="\033[95m"; DM="\033[2m"; RD="\033[91m"

# ---- proof-of-work search ---------------------------------------------------------------
# The hot loop does ONLY what consensus needs: one sha256 per nonce and one integer compare.
# (Older versions rebuilt the JSON header with json.dumps and computed the full aesthetic score
#  -- a pixel grid + 4 scores -- for EVERY nonce just to print "Best:", which made this miner ~16x
#  slower than the node's own built-in miner.)
CHUNK = 20_000          # nonces between progress / stale-tip checks
PROGRESS_SECS = 5.0


def header_parts(candidate, difficulty):
    """Split the block header JSON around the nonce. The header is hashed as
    sha256(json.dumps(header, sort_keys=True, separators=(",", ":"))) -- exactly
    core/models.py Block.compute_hash() -- so hash(nonce) = sha256(prefix + str(nonce) + suffix)."""
    ts = int(candidate.get("timestamp", time.time()))
    header = {"index": candidate["index"], "previous_hash": candidate["previous_hash"],
              "merkle_root": candidate["merkle_root"], "timestamp": ts, "nonce": 0,
              "miner": candidate["miner"], "difficulty": difficulty}
    raw = json.dumps(header, sort_keys=True, separators=(",", ":"))
    i = raw.index('"nonce":0')                       # JSON-escaped strings cannot contain a bare '"nonce":0'
    return raw[:i + 8].encode(), raw[i + 9:].encode(), ts


def target_of(difficulty):
    """Integer target for a compact difficulty (None = PoW disabled: every hash is valid)."""
    return None if difficulty <= 0 else compact_to_target(difficulty)


def search_range(prefix, suffix, target, start, stop, step=1):
    """First (nonce, hash_hex) in range(start, stop, step) that meets the target, else None."""
    base = hashlib.sha256(prefix)
    for nonce in range(start, stop, step):
        h = base.copy()
        h.update(b"%d" % nonce + suffix)
        d = h.digest()
        if target is None or int.from_bytes(d, "big") <= target:
            return nonce, d.hex()
    return None


def _sample_hash(prefix, suffix, nonce):
    return hashlib.sha256(prefix + b"%d" % nonce + suffix).hexdigest()


def _mp_worker(prefix, suffix, target, start, stop, step, counter, found_q, stop_ev):
    for c0 in range(start, stop, CHUNK * step):
        if stop_ev.is_set():
            return
        res = search_range(prefix, suffix, target, c0, min(c0 + CHUNK * step, stop), step)
        with counter.get_lock():
            counter.value += CHUNK
        if res:
            found_q.put(res)
            return


def _art_seed(h):
    """The block's art is drawn from sha256 of its hash (rules v14, core/poaw.art_seed; testnet blocks before 47,000 used
    the hash itself -- this display does not tell them apart)."""
    try:
        return hashlib.sha256(bytes.fromhex(h)).hexdigest()
    except ValueError:
        return h


def _found(candidate, nonce, h, ts, started, hashes, index):
    art = _art_seed(h)
    score = aesthetic_score(art)
    elapsed = time.time() - started
    print(f"\n  {BD}{GR}🎉 BLOCK #{index} FOUND!{RS}")
    print(f"  Hash     : {h[:24]}...")
    print(f"  Art Score: {score['total']:.4f}")
    print(f"  Nonce    : {nonce:,} | {elapsed:.2f}s | {hashes/max(elapsed,1e-9):,.0f} H/s")
    grid = hash_to_grid(art)
    for row in grid[::2]:  # compressed view
        ln = ""
        for v in row: ch = pixel_char(v); ln += f"{CY if v >= 8 else DM}{ch}{ch}{RS}"
        print("  " + ln)
    return {**candidate, "nonce": nonce, "timestamp": ts, "hash": h, "art_score": score}


def mine_block_local(candidate, difficulty, max_nonce=5_000_000, workers=1, stale_check=None):
    """Mine the candidate block received from the node.
    workers > 1 uses that many processes (nonce space split by stride).
    stale_check() -> True when the node's tip has moved on: the search is abandoned at once
    instead of grinding for minutes on a block that can no longer be accepted."""
    index = candidate["index"]
    # The header MUST carry exactly the compact target the node put in the candidate
    # (it already includes the stall-rule easing for this timestamp).
    difficulty = candidate.get("difficulty", difficulty)
    prefix, suffix, ts = header_parts(candidate, difficulty)
    target = target_of(difficulty)
    started = time.time(); last = started; best = 0.0

    def tick(hashes, sample_nonce):
        nonlocal last, best
        sc = aesthetic_score(_sample_hash(prefix, suffix, sample_nonce))["total"]   # cosmetic, 1 per chunk
        best = max(best, sc)
        now = time.time()
        if now - last >= PROGRESS_SECS:
            print(f"  {DM}#{index} | Nonce:{hashes:>9,} | {hashes/max(now-started,1e-9):>8,.0f} H/s | Best:{best:.4f}{RS}")
            last = now
            if stale_check is not None and stale_check():
                print(f"  {YL}Node has a newer block -- dropping #{index}, fetching a fresh candidate{RS}")
                return True
        return False

    if workers <= 1:
        for c0 in range(0, max_nonce, CHUNK):
            c1 = min(c0 + CHUNK, max_nonce)
            res = search_range(prefix, suffix, target, c0, c1)
            if res:
                return _found(candidate, res[0], res[1], ts, started, res[0] + 1, index)
            if tick(c1, c1 - 1):
                return None
        return None

    import multiprocessing as mp
    counter = mp.Value("Q", 0)
    found_q, stop_ev = mp.Queue(), mp.Event()
    procs = [mp.Process(target=_mp_worker, daemon=True,
                        args=(prefix, suffix, target, k, max_nonce, workers, counter, found_q, stop_ev))
             for k in range(workers)]
    for p in procs: p.start()
    try:
        while True:
            try:
                nonce, h = found_q.get(timeout=0.25)
                return _found(candidate, nonce, h, ts, started, counter.value, index)
            except Exception:
                pass
            if not any(p.is_alive() for p in procs) and found_q.empty():
                return None                                   # nonce space exhausted
            if tick(counter.value, counter.value % max_nonce):
                return None
    finally:
        stop_ev.set()
        for p in procs:
            p.join(timeout=1)
            if p.is_alive(): p.terminate()


def _banner(role):
    """The branded banner when the full project is next to this file; a one-line mark when this file runs on its own."""
    try:
        from artcoin.branding import print_banner
        print_banner(role)
    except ImportError:
        print(f"\n  \u20b3 ArtCoin {role}\n")

def standalone_mine(node_url, wallet, verbose=True, workers=1):
    """Continuously mine, connected to a node"""
    addr = wallet["address"]
    _banner("Miner")
    print(f"  Wallet  : {addr}")
    print(f"  Node    : {node_url}\n")

    blocks_found = 0; total_hashes = 0; start = time.time()

    while True:
        try:
            # Get a candidate from the blockchain
            stats = get_stats(node_url)
            # Build a candidate block
            if REQUESTS_OK:
                try:
                    cand_data = get_candidate(node_url, addr)
                except Exception:      # (a bare `except:` also swallowed Ctrl+C here)
                    # If the /mine/candidate endpoint doesn't exist, build it ourselves
                    cand_data = build_candidate_local(node_url, addr, stats)
            else:
                cand_data = build_candidate_local(node_url, addr, stats)

            if not cand_data:
                time.sleep(5); continue
            if "index" not in cand_data:        # error / rate-limit reply, not a block
                print(f"  {YL}Node says: {cand_data.get('error') or cand_data} -- waiting{RS}")
                time.sleep(cand_data.get("_retry", 5)); continue

            phase = "genesis" if stats.get("height",0) < 1001 else "validator"
            # /stats reports miner_reward in ARTOSHI (it used to be printed as 2500000000 "ART")
            reward = (stats["miner_reward"] / ARTOSHI) if "miner_reward" in stats else stats.get("block_reward", 50)
            diff = difficulty_bits(cand_data.get("difficulty", 0))
            print(f"\n{YL}━━━ Block #{cand_data['index']} | diff:{diff} bits | reward:{reward:.4f} ART | {phase} ━━━{RS}")

            idx = cand_data["index"]
            def tip_moved(idx=idx):                    # another miner / node already found block #idx
                try: return get_stats(node_url).get("height", 0) >= idx
                except Exception: return False
            result = mine_block_local(cand_data, cand_data.get("difficulty", 0),
                                      workers=workers, stale_check=tip_moved)
            if result:
                resp = submit_with_retry(node_url, result)
                if resp is None:
                    print(f"  {RD}Could not deliver block #{idx}: no node answered, and the chain moved on.{RS}")
                    continue
                print(f"  Submit: {'✅' if resp.get('ok') else '❌'} {resp.get('msg','')}")
                if not resp.get("ok"):
                    # Rejected (typically "MTP requirement": at low difficulty blocks are
                    # found faster than the 1-second timestamp rule allows). Do NOT count
                    # it, and back off so the clock moves on / the rate limit resets.
                    time.sleep(resp.get("_retry", 1.5)); continue
                blocks_found += 1

                # Check balance (the /address API returns int artoshi, so convert to ART)
                try:
                    bal = get_balance(node_url, addr)
                    bal_art = bal.get('balance', 0) / ARTOSHI
                    print(f"  Wallet balance: {bal_art:.4f} ART")
                except Exception: pass

                # NFT notification
                if resp.get("nft"):
                    nft = resp["nft"]
                    print(f"  NFT found: {nft.get('rarity','?')} +{nft.get('boost_pct',0)}% boost")

                elapsed = time.time()-start
                print(f"\n  Total: {blocks_found} blocks | {elapsed/3600:.2f} hours")
            else:
                print(f"  No block found, retrying...")
                time.sleep(1)

        except KeyboardInterrupt:
            elapsed = time.time()-start
            print(f"\n{YL}Mining stopped.{RS}")
            print(f"  Blocks found: {blocks_found}")
            print(f"  Total time  : {elapsed/3600:.2f}h")
            break
        except Exception as ex:
            print(f"  {RD}Error: {ex}{RS} -- waiting 10s...")
            time.sleep(10)

def submit_with_retry(node_url, block, give_up_secs=90, pause=2.0, sleep=time.sleep):
    """Deliver a found block even if EVERY node is briefly unreachable: keep the block and retry
    (any of the listed nodes will do) until one takes it, or the chain has moved past this height
    -- then the block could no longer be accepted anyway and is dropped. Returns the node's reply,
    or None when given up."""
    deadline = time.time() + give_up_secs
    shown = False
    while True:
        try:
            return submit_block(node_url, block)
        except Exception as e:
            if not shown:
                print(f"  {YL}no node reachable ({e.__class__.__name__}) -- keeping block #{block['index']} and retrying{RS}")
                shown = True
        try:
            if get_stats(node_url).get("height", 0) >= block["index"]:
                return None
        except Exception:
            pass
        if time.time() >= deadline:
            return None
        sleep(pause)


def build_candidate_local(node_url, miner_addr, stats):
    """Fetch the chain from the node and build a candidate block"""
    try:
        data = _failover(node_url, lambda u: hr.get(f"{u}/chain?size=1", timeout=10).json())
        chain = data.get("chain",[])
        if not chain: return None
        last = chain[0]
        reward = stats.get("miner_reward", stats.get("block_reward", 50))
        coinbase_hash = hashlib.sha256(
            f"coinbase:{miner_addr}:{reward}".encode()).hexdigest()
        mr = hashlib.sha256((coinbase_hash).encode()).hexdigest()
        return {
            "index":         data["length"],
            "previous_hash": last["hash"],
            "miner":         miner_addr,
            "difficulty":    stats.get("difficulty_compact", 0),
            "merkle_root":   mr,
            "transactions":  [],
        }
    except Exception as e:
        print(f"  {RD}Failed to build candidate: {e}{RS}")
        return None

# ── Main ─────────────────────────────────────────────────────────
def pool_mine(host, port, address, rig="", workers=1, max_shares=None, quiet=False):
    """Mine for a pool (docs/30-mining-pool.md): the pool sends jobs (the header JSON around the nonce), this miner
    sends back every nonce whose hash is below the pool's share target. The ART reward is paid by the pool; the
    ArtNFT of a block this miner completes comes straight to `address`. Returns the number of accepted shares."""
    import socket, queue
    sock = socket.create_connection((host, port), timeout=30)
    sock.settimeout(None)
    rf = sock.makefile("r")
    lock = threading.Lock()
    msgs = queue.Queue()
    ids = itertools.count(1)

    def send(method, params):
        with lock:
            sock.sendall((json.dumps({"id": next(ids), "method": method, "params": params}) + "\n").encode())

    def reader():
        for line in rf:
            try:
                msgs.put(json.loads(line))
            except ValueError:
                pass
        msgs.put(None)
    threading.Thread(target=reader, daemon=True).start()
    send("mining.subscribe", ["artcoin-standalone/1"])
    send("mining.authorize", [address + (("." + rig) if rig else ""), "x"])
    target, job, start, nonce, accepted, step = None, None, 0, 0, 0, max(1, workers)
    sent, refused = 0, 0
    started, hashes = time.time(), 0
    while max_shares is None or accepted < max_shares:
        while True:                                       # handle everything the pool sent
            try:
                full = max_shares is not None and sent >= max_shares     # wait for the answers to what was sent
                m = msgs.get(timeout=30 if (full or not (job and target)) else 0)
            except queue.Empty:
                break
            if m is None:
                print(f"{RD}pool closed the connection{RS}")
                return accepted
            meth = m.get("method")
            if meth == "mining.set_target":
                target = int(m["params"][0], 16)
            elif meth == "mining.notify":
                jid, pre, suf, clean = m["params"]
                job = (jid, bytes.fromhex(pre), bytes.fromhex(suf))
                if clean or not nonce:
                    nonce = start
            elif isinstance(m.get("result"), dict) and "nonce_start" in m["result"]:
                start = nonce = m["result"]["nonce_start"]
            elif m.get("error"):
                refused += 1
                if max_shares is not None and sent >= max_shares:
                    sent -= 1                                       # a refused share does not count: mine another
                if not quiet:
                    print(f"{YL}pool: {m['error']}{RS}")
            elif m.get("result") is True and m.get("id", 0) > 2:
                accepted += 1
            if msgs.empty():
                break
        if not (job and target) or (max_shares is not None and sent >= max_shares):
            continue
        jid, pre, suf = job
        res = search_range(pre, suf, target, nonce, nonce + CHUNK)
        hashes += (res[0] - nonce + 1) if res else CHUNK
        nonce = (res[0] + 1) if res else nonce + CHUNK
        if res:
            send("mining.submit", [address, jid, res[0]])
            sent += 1
            if not quiet:
                print(f"  share {res[1][:16]}...  {hashes / max(time.time() - started, 1e-9):,.0f} H/s")
    sock.close()
    return accepted


def valid_address(addr) -> bool:
    """ART1 + 64 hex + 8 hex checksum (double SHA-256 of the payload): the node's own rule (core/security.py). A typo
    in a payout address would send every reward to an address nobody can spend from, so it is refused up front."""
    import re
    if not isinstance(addr, str) or not re.fullmatch(r"ART1[0-9a-f]{72}", addr):
        return False
    payload = bytes.fromhex(addr[4:68])
    return addr[68:] == hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4].hex()


def payout_wallet(addr):
    """--address: mine to an address whose key is NOT on this machine (a wallet extension, a hardware or paper
    wallet). Mining only needs the address: nothing secret is stored or loaded."""
    addr = (addr or "").strip()
    if not valid_address(addr):
        print(f"{RD}--address is not a valid ArtCoin address (ART1 + 72 hex characters, with a checksum): {addr}{RS}")
        sys.exit(1)
    return {"address": addr}


def main():
    parser = argparse.ArgumentParser(description="ArtCoin Standalone Miner")
    parser.add_argument("--address", "--payout", dest="address", default="",
                        help="mine to this ART1 address; no wallet file or key on this machine (recommended)")
    parser.add_argument("--pool", default="", help="mine for a pool: host:port (stratum); --node is then not used")
    parser.add_argument("--rig", default="", help="rig name shown by the pool (with --pool)")
    parser.add_argument("--wallet",  help="Wallet JSON file")
    parser.add_argument("--node",    default="http://localhost:5000",
                        help="Node URL; several separated by commas give failover (http://localhost:5001,http://other:5001)")
    parser.add_argument("--restore", action="store_true", help="Restore from seed phrase")
    parser.add_argument("--workers", type=int, default=1,
                        help="mining processes (CPU cores to use; default 1 -- e.g. --workers 4)")
    parser.add_argument("--legacy-seed", action="store_true",
                        help="With --restore: the phrase came from an OLD miner version ()")
    parser.add_argument("--seed-type", choices=["bip44", "v2"], default="bip44",
                        help="With --restore: v2 = the phrase was made by release 73 or earlier (default bip44)")
    parser.add_argument("--new",     action="store_true", help="Create a new wallet")
    args = parser.parse_args()

    print(f"{BD}{CY}ArtCoin Miner{RS}\n")

    # Resolve the wallet -- a wallet file is NEVER overwritten (it holds the only
    # copy of the private key: losing it loses the coins).
    wallet = None
    path = args.wallet or "miner_wallet.json"

    if args.address and (args.wallet or args.new or args.restore):
        print(f"{RD}--address mines without a wallet file: leave out --wallet, --new and --restore.{RS}"); sys.exit(1)

    if args.address:
        wallet = payout_wallet(args.address)
        print(f"Mining to {wallet['address']}  (no key on this machine)")

    elif args.restore:
        if os.path.exists(path):
            print(f"{RD}{path} already exists -- not overwriting. Use --wallet <new file>.{RS}"); sys.exit(1)
        print("Enter your seed phrase (12 words, space-separated):")
        phrase = input("> ").strip()
        wallet = restore_wallet(phrase, legacy=args.legacy_seed, scheme=args.seed_type)
        save_wallet(wallet, path)
        print(f"{GR}✅ Wallet restored: {wallet['address']}  (saved to {path}){RS}")
        if args.seed_type == "bip44" and not args.legacy_seed:
            print(f"   Not your address? A phrase made by release 73 or earlier gives "
                  f"{restore_wallet(phrase, scheme='v2')['address']}: restore it with --seed-type v2.")

    elif os.path.exists(path) and not args.new:
        wallet = load_wallet(path)
        print(f"Wallet loaded: {wallet['address']}  ({path})")

    elif args.new or not args.wallet:
        if os.path.exists(path):
            print(f"{RD}{path} already exists -- not overwriting it. "
                  f"Run without --new to use it, or --new --wallet <other file>.{RS}"); sys.exit(1)
        print("Creating a new wallet...")
        wallet = generate_wallet("miner")
        save_wallet(wallet, path)
        print(f"\n{BD}💳 New Miner Wallet:{RS}")
        print(f"  Address: {BD}{wallet['address']}{RS}")
        print(f"\n  {YL}╔══ SEED PHRASE -- BE SURE TO SAVE THIS! ══╗{RS}")
        words = wallet["seed_phrase"].split()
        for i in range(0, 12, 4):
            row = "  ".join(f"{i+j+1:2d}. {words[i+j]:<12}" for j in range(min(4,12-i)))
            print(f"  {YL}║{RS}  {row}")
        print(f"  {YL}╚{'═'*36}╝{RS}")
        print(f"\n  Saved to: {path}\n")

    else:
        print(f"{RD}Wallet file not found: {path}. Mine to an address you already have with --address ART1…, "
              f"or create a wallet with: --new --wallet {path}{RS}"); sys.exit(1)

    if not wallet:
        print(f"{RD}No wallet found{RS}"); sys.exit(1)

    if args.pool:
        host, _, port = args.pool.replace("stratum+tcp://", "").rpartition(":")
        print(f"Mining for the pool {host}:{port} as {wallet['address']}  (block ArtNFTs come to this address)")
        while True:
            try:
                pool_mine(host, int(port), wallet["address"], args.rig, args.workers)
            except (OSError, ValueError) as e:
                print(f"{YL}pool connection: {e}; reconnecting in 10 s{RS}")
            time.sleep(10)

    # Check the node connection
    if REQUESTS_OK:
        try:
            stats = get_stats(args.node)
            print(f"Connected to node: {args.node}")
            print(f"  Height: {stats.get('height',0)} | Diff: {stats.get('difficulty',0)} bits")
            _bal = get_balance(args.node, wallet['address']).get('balance', 0) / ARTOSHI
            print(f"  Wallet balance: {_bal:.4f} ART\n")
        except Exception as e:
            print(f"{YL}⚠ Could not connect to node ({e}). Local mining mode.{RS}\n")
    else:
        print(f"{YL}⚠ pip install requests -- cannot connect to node{RS}\n")

    standalone_mine(args.node, wallet, workers=max(1, args.workers))

if __name__ == "__main__":
    main()
