#!/usr/bin/env python3
"""
ArtCoin -- Standalone Validator Tool
════════════════════════════════════
Usage:
  python validator_standalone.py status              # view validator status
  python validator_standalone.py register            # become a validator
  python validator_standalone.py stake <validator>   # stake
  python validator_standalone.py unstake <validator> # withdraw stake
  python validator_standalone.py rewards             # view rewards
  python validator_standalone.py claim               # claim rewards
  python validator_standalone.py apy                 # compute APY
"""

import sys, os, json, argparse, hashlib, math, time, threading

# Run as a script (`python3 artcoin/validator/standalone.py ...`) only this folder is on sys.path: put the project root on it,
# so that `import artcoin.*` (the banner, the shared constants) works from any working directory.
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

ARTOSHI = 100_000_000  # 1 ART = 10^8 artoshi (matches core/units.py)
RS="\033[0m"; BD="\033[1m"; CY="\033[96m"; GR="\033[92m"
YL="\033[93m"; MG="\033[95m"; RD="\033[91m"; DM="\033[2m"

try:
    import requests as hr
    REQUESTS_OK=True
except ImportError:
    REQUESTS_OK=False
    print(f"{YL}pip install requests{RS}")

BLOCK_TIME     = 600
BLOCK_REWARD   = 50.0
VALIDATOR_SHARE= 0.50
STAKER_CUT     = 0.80   # matches core/apy.py's actual distribution (not 0.30)
VALIDATOR_MIN_STAKE = 1024.0
VALIDATOR_NFT_MIN   = 10     # NFTs burned at registration (constant, every era)
VALIDATOR_NFT_LOCK  = 10     # NFTs locked while the node runs (they give the boost)
FEE_PER_BYTE        = 10     # artoshi; matches core/constants.py
MIN_TX_FEE          = 1_000  # artoshi; matches core/constants.py
PROPOSAL_COST      = 100.0  # ART, burned (matches governance/proposals.py)
VALIDATOR_BURN      = 10.0  # matches core/constants.py (not 1.0)


_PREFERRED = {}     # node list string -> index of the node that answered last


def node_urls(node):
    """`--node` may be ONE url or several separated by commas: 'http://a:5001,http://b:5001'."""
    return [u.strip().rstrip("/") for u in str(node).split(",") if u.strip()]


def api(node, path, method="GET", data=None, timeout=10):
    """HTTP call with failover: the node that answered last is tried first, then the others.
    A validator therefore keeps working when the node it was started against goes down, as long
    as any of the listed nodes is up."""
    urls = node_urls(node)
    if not urls:
        print(f"{RD}API error ({path}): no node configured{RS}")
        return {}
    start = _PREFERRED.get(node, 0) % len(urls)
    last = None
    for k in range(len(urls)):
        i = (start + k) % len(urls)
        url = f"{urls[i]}{path}"
        try:
            if method == "GET":
                r = hr.get(url, timeout=timeout)
            else:
                r = hr.post(url, json=data, timeout=timeout)
            res = r.json()
            if _PREFERRED.get(node, 0) != i and len(urls) > 1:
                print(f"  {YL}switched to node {urls[i]}{RS}")
            _PREFERRED[node] = i
            return res
        except Exception as e:
            last = e
    print(f"{RD}API error ({path}): {last}" + (f" (all {len(urls)} nodes failed)" if len(urls) > 1 else "") + f"{RS}")
    return {}

def get_requirements(node):
    """The chain's CURRENT requirements for a new validator, read from the node
    (/validator/requirements). They change every era (NFT = 10*(era+1), stake
    doubles up to 16x) and differ on testnet, so they must not be hard-coded.
    Returns (requirements, from_node). Falls back to the built-in era-0 mainnet
    numbers only when the node does not report them (older node)."""
    r = api(node, "/validator/requirements")
    if isinstance(r, dict) and "nft_required" in r and "stake_required" in r:
        r.setdefault("burn_art", VALIDATOR_BURN)
        r.setdefault("nft_burn", VALIDATOR_NFT_MIN)
        r.setdefault("nft_lock", VALIDATOR_NFT_LOCK)
        return r, True
    return ({"nft_required": VALIDATOR_NFT_MIN + VALIDATOR_NFT_LOCK,
             "nft_burn": VALIDATOR_NFT_MIN, "nft_lock": VALIDATOR_NFT_LOCK,
             "stake_required": VALIDATOR_MIN_STAKE,
             "burn_art": VALIDATOR_BURN, "era": None}, False)

def load_wallet(path):
    """A wallet file as a dict with address, public_key_hex and private_key_hex. An encrypted file (what
    `cli.py wallet` writes by default) is opened with ARTCOIN_PASSPHRASE, or the passphrase is asked for."""
    with open(path) as f: data = json.load(f)
    if not data.get("encrypted"):
        # a file written by an older stand-alone miner names its keys public_key / private_key
        data.setdefault("public_key_hex", data.get("public_key", ""))
        data.setdefault("private_key_hex", data.get("private_key", ""))
        return data
    try:
        from artcoin.wallet.wallet import Wallet
    except ImportError:
        raise SystemExit("this wallet file is encrypted: run from the artcoin folder (python -m ...), or use a "
                         "plaintext wallet file")
    pw = os.environ.get("ARTCOIN_PASSPHRASE", "")
    if not pw:
        import getpass
        pw = getpass.getpass(f"Passphrase for {os.path.basename(path)}: ")
    try:
        w = Wallet.load(path, pw)
    except Exception:
        raise SystemExit("could not open the wallet: wrong passphrase?")
    return {"address": w.address, "public_key_hex": w.public_key_hex, "private_key_hex": w.private_key_hex,
            "label": data.get("label", "")}

def short(s, n=16): return s[:n]+"..." if s and len(s)>n else s

# ── Request signing ─────────────────────────────────────────────
# /validator/* routes now require a signature (see node.py).
# This is a self-contained copy of Wallet.sign() from artcoin/wallet/wallet.py
# so this CLI keeps working when run directly as a script (no package-relative
# import dependency).
def sign_message(private_key_hex: str, message: str) -> str:
    msg_bytes  = message.encode()
    priv_bytes = bytes.fromhex(private_key_hex)
    try:
        from coincurve import PrivateKey
        sk = PrivateKey(priv_bytes)
        sig_der = sk.sign(msg_bytes, hasher=lambda m: hashlib.sha256(m).digest())
        return sig_der.hex()
    except ImportError:
        # The pure-Python `ecdsa` fallback is not constant-time (Minerva, CVE-2024-23342): a validator or a pool signs
        # thousands of messages with ONE key, which is exactly what that attack needs. Refuse unless explicitly allowed.
        if os.environ.get("ARTCOIN_ALLOW_PURE_ECDSA") != "1":
            raise SystemExit("coincurve (libsecp256k1) is required to sign: pip install coincurve "
                             "(ARTCOIN_ALLOW_PURE_ECDSA=1 forces the slow, non-constant-time fallback)")
    from ecdsa import SigningKey, SECP256k1
    sk  = SigningKey.from_string(priv_bytes, curve=SECP256k1)
    sig = sk.sign(msg_bytes, hashfunc=hashlib.sha256)
    n   = SECP256k1.order
    r   = int.from_bytes(sig[:32], "big")
    s   = int.from_bytes(sig[32:], "big")
    if s > n // 2:
        s = n - s
    return (r.to_bytes(32, "big") + s.to_bytes(32, "big")).hex()

def tx_hash_of(t: dict) -> str:
    """docs/TX_HASH_SPEC.md -- same bytes as core/models.py Transaction.tx_hash()."""
    fields = ["artcoin-tx-v2", t["sender"], t["recipient"], int(t["amount"]),
              int(t["fee"]), int(t["nonce"]), int(t["timestamp"]), t["tx_type"],
              t["memo"], t["chain_id"]]
    raw = json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def build_action(w, chain_id, nonce, tx_type, recipient=None, amount=0, memo=""):
    """A signed on-chain action transaction (core/actions.py). Every node applies
    it identically; nothing here is "asked of" one particular node. `amount` is
    int artoshi (only the burn some actions need)."""
    pub = w.get("public_key_hex", "")
    size = 200 + len(memo.encode("utf-8")) + 72 + len(pub) // 2   # DER signature <= 72 bytes
    t = {"sender": w["address"], "recipient": recipient or ZERO_ADDR, "amount": int(amount),
         "fee": max((size + 4) * FEE_PER_BYTE, MIN_TX_FEE), "nonce": int(nonce),
         "timestamp": int(time.time()), "tx_type": tx_type, "memo": memo,
         "chain_id": chain_id, "public_key": pub}
    t["signature"] = sign_message(w["private_key_hex"], tx_hash_of(t))
    return t

def _j(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False)

def submit_action(node, w, tx_type, recipient=None, amount=0, memo=""):
    """Fetch nonce + chain id, sign, POST /tx/receive. Returns (ok, message).
    The node dry-runs the action, so a refusal (e.g. "Not your NFT") comes back
    immediately; success means "in the mempool, confirmed by the next block"."""
    info = api(node, f"/address/{w['address']}")
    if not info or "nonce" not in info:
        return False, "Could not read the account from the node"
    # next_nonce counts transactions still waiting in the mempool, so several actions can be queued in a row
    nonce = int(info["next_nonce"]) if "next_nonce" in info else int(info["nonce"]) + 1
    t = build_action(w, info.get("chain_id", ""), nonce, tx_type, recipient, amount, memo)
    r = api(node, "/tx/receive", "POST", t)
    ok = bool(r.get("ok"))
    return ok, (r.get("msg") or r.get("error") or "")

def _report(ok, msg, done="Submitted -- it takes effect when the next block confirms it"):
    print(f"\n  {GR+'✅' if ok else RD+'❌'} {done if ok else msg}{RS}")

# ── Attestation (validator node duty) ───────────────────────────
# A validator earns its share of block N's validator pool only if it signed
# "I saw block <hash> at height N" and that attestation was included in one of
# the next few blocks. The signed object is a normal ArtCoin transaction of
# type "attestation" (amount = fee = timestamp = 0); its hash follows
# docs/TX_HASH_SPEC.md, so this client needs no artcoin package.
ZERO_ADDR = "0" * 64

def attestation_hash(sender, height, block_hash, chain_id):
    fields = ["artcoin-tx-v2", sender, ZERO_ADDR, 0, 0, int(height), 0,
              "attestation", block_hash, chain_id]
    raw = json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()

def make_attestation(w, chain_id, height, block_hash):
    """Signed attestation as the dict POST /attest expects."""
    h = attestation_hash(w["address"], height, block_hash, chain_id)
    return {"sender": w["address"], "recipient": ZERO_ADDR, "amount": 0, "fee": 0,
            "nonce": int(height), "timestamp": 0, "tx_type": "attestation",
            "memo": block_hash, "chain_id": chain_id,
            "public_key": w.get("public_key_hex", ""),
            "signature": sign_message(w["private_key_hex"], h)}

# ── APY calculation ──────────────────────────────────────────────
def calc_apy(total_staked, block_reward, active_validators,
             avg_boost=0.0, my_stake=0.0, my_val_stake=0.0, commission=0.15):
    bpy = 365*24*3600/BLOCK_TIME
    bpd = 24*3600/BLOCK_TIME
    yearly_pool  = bpy * block_reward * VALIDATOR_SHARE
    daily_pool   = bpd * block_reward * VALIDATOR_SHARE
    staker_apy   = (yearly_pool*STAKER_CUT/total_staked*100) if total_staked>0 else 0
    boost_m      = 1+avg_boost/100
    val_per      = (yearly_pool*(1-STAKER_CUT))/max(active_validators,1)*boost_m
    val_stake    = total_staked/max(active_validators,1)
    validator_apy= (val_per/val_stake*100) if val_stake>0 else 0
    personal     = {}
    if my_stake>0 and my_val_stake>0:
        dp   = daily_pool * boost_m
        sp   = dp * STAKER_CUT * (1-commission) * (my_stake/my_val_stake)
        personal = {"daily":round(sp,6),"monthly":round(sp*30,4),
                    "yearly":round(sp*365,4),"apy":round(sp*365/my_stake*100,2)}
    return {"staker_apy":round(staker_apy,2),"validator_apy":round(validator_apy,2),
            "yearly_pool":round(yearly_pool,2),"personal":personal,
            "blocks_per_year":int(bpy)}

# ── Commands ─────────────────────────────────────────────────────
def cmd_status(node, wallet_path):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    w    = load_wallet(wallet_path)
    addr = w["address"]
    stats  = api(node, "/stats")
    addrinfo = api(node, f"/address/{addr}")
    val    = addrinfo.get("validator")
    # the /address API returns int artoshi, so convert to ART
    bal    = addrinfo.get("balance", 0) / ARTOSHI
    nfts   = addrinfo.get("nfts", [])
    rew    = addrinfo.get("pending_rewards", {})

    print(f"\n{BD}{'═'*58}{RS}")
    print(f"  ArtCoin Validator Status")
    print(f"{'═'*58}")
    print(f"  Address : {addr}")
    print(f"  Balance : {BD}{bal:.4f} ART{RS}")
    print(f"  NFT     : {len(nfts)} ({', '.join(n['rarity'] for n in nfts[:5])})")
    print(f"  Rewards : {rew.get('total',0):.6f} ART (pending)")
    print()

    phase = stats.get("validator_phase", False)
    gen_rem = stats.get("genesis_remaining", 0)
    if not phase:
        print(f"  {YL}⏳ Genesis phase -- validators in {gen_rem} blocks{RS}")
    else:
        print(f"  {GR}✅ Validator phase active{RS}")

    print()
    if val:
        active = val.get("unbonding_at",0)==0
        print(f"  {BD}Validator info:{RS}")
        if val.get("name"): print(f"  Name     : {BD}{val['name']}{RS}")
        print(f"  Stake    : {val.get('stake',0):.4f} ART")
        print(f"  NFT boost: +{val.get('nft_boost',0)}%")
        print(f"  Reputation: {val.get('reputation',100):.0f}/100")
        print(f"  EMA bond : {val.get('ema_bond',1):.3f}")
        print(f"  Total ART: {val.get('total_earned',0):.4f}")
        print(f"  Status   : {GR+'Active' if active else YL+'Unbonding'}{RS}")
        print(f"  Since    : #{val.get('registered_at',0)}")
    else:
        print(f"  Not registered as a validator")
        req, live = get_requirements(node)
        n_nft, stake_req, burn = int(req["nft_required"]), float(req["stake_required"]), float(req["burn_art"])
        n_burn, n_lock = int(req.get("nft_burn", VALIDATOR_NFT_MIN)), int(req.get("nft_lock", VALIDATOR_NFT_LOCK))
        free_nfts = [n for n in nfts if not n.get("staked_to")]
        era = req.get("era")
        print(f"\n  Requirements to become a validator" + (f" (era {era})" if era is not None else "") + ":")
        print(f"    {stake_req:g} ART stake (locked)")
        print(f"    {n_burn} NFT (burned permanently) + {n_lock} NFT (locked while you run)")
        print(f"    {burn:g} ART burn")
        if not live:
            print(f"  {YL}! node did not report requirements -- showing built-in mainnet era-0 defaults{RS}")
        need_art = max(0, stake_req + burn - bal)
        need_nft = max(0, n_nft - len(free_nfts))
        if need_art > 0: print(f"  {RD}✗ Insufficient ART: {need_art:.2f} more needed{RS}")
        else: print(f"  {GR}✓ Sufficient ART{RS}")
        if need_nft > 0: print(f"  {RD}✗ Insufficient NFT: {need_nft} more needed{RS}")
        else: print(f"  {GR}✓ Sufficient NFT{RS}")
    print()

def cmd_set_name(node, wallet_path, name):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    if not name:
        print(f"{RD}--name <validator name> is required{RS}"); return
    w = load_wallet(wallet_path)
    ok, msg = submit_action(node, w, "validator_set_name", memo=name)
    _report(ok, msg)

def _gov_hash(*parts):
    return hashlib.sha256("|".join(str(x) for x in parts).encode()).hexdigest()[:16]

def cmd_proposals(node, active_only=False):
    """v5 feature-switch governance (docs/28-governance.md)."""
    st = api(node, "/governance")
    if isinstance(st, dict) and st.get("features"):
        print("\n  Features: " + ", ".join(f"{f} {'ACTIVE' if x.get('active') else 'off'}{' (deposits paused)' if x.get('paused') else ''}"
                                         f" [earliest block {x.get('earliest')}]" for f, x in st["features"].items()))
    r = api(node, "/governance/proposals" + ("?active=1" if active_only else ""))
    props = r.get("proposals", [])
    if not props: print("\n  No proposals."); return
    print(f"\n  {'ID':18} {'Status':18} {'Vote end':>9} {'Votes':>6}  What")
    for p in props:
        what = (f"{p.get('feature')} {p.get('action')}" if p.get("kind") == "feature" else "text") + f": {p.get('title','')}"
        print(f"  {str(p.get('id'))[:16]:18} {p.get('status',''):18} {p.get('vote_end',0):>9} {p.get('votes',0):>6}  {what}")
        t = p.get("tally")
        if t:
            e = max(int(t.get("eligible", 0)), 1)
            print(f"  {'':18} yes {t['yes']/ARTOSHI:,.2f}  no {t['no']/ARTOSHI:,.2f}  veto {t['veto']/ARTOSHI:,.2f}  "
                  f"(turnout {100*(t['yes']+t['no']+t['veto'])/e:.1f}% of {t['eligible']/ARTOSHI:,.2f} ART)")
        if p.get("status") == "signalling":
            print(f"  {'':18} miner signals so far: {p.get('signals',0)}  (miners: cli.py node --signal {str(p.get('id'))[:16]})")
        if p.get("status") in ("scheduled", "enacted"):
            print(f"  {'':18} switch at block {p.get('enact_at')}")

def cmd_propose(node, wallet_path, title, text, kind="text", feature=None, action=None):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    if not title:
        print(f"{RD}--title is required{RS}"); return
    if kind == "feature":
        if feature not in ("shield", "spool") or action not in ("activate", "pause", "resume"):
            print(f"{RD}--feature shield|spool and --action activate|pause|resume are required{RS}"); return
        body = {"kind": "feature", "feature": feature, "action": action, "title": title}
    else:
        body = {"kind": "text", "title": title, "text": text or ""}
    w = load_wallet(wallet_path)
    ans = input(f"\n  Submit proposal? {PROPOSAL_COST:.0f} ART is burned (refunded as a claimable reward unless it fails "
                f"quorum or is vetoed) [y/n]: ").strip().lower()
    if ans != "y": print("Cancelled."); return
    ok, msg = submit_action(node, w, "gov_propose", amount=int(PROPOSAL_COST * ARTOSHI), memo=_j(body))
    _report(ok, msg)

def cmd_vote(node, wallet_path, prop_id, choice):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    if not prop_id or choice not in ("yes", "no", "veto"):
        print(f"{RD}--proposal <id> and --choice yes|no|veto are required{RS}"); return
    if len(prop_id) < 64:                       # accept the 16-hex prefix the list shows
        for p in api(node, "/governance/proposals").get("proposals", []):
            if str(p.get("id", "")).startswith(prop_id):
                prop_id = p["id"]; break
    w = load_wallet(wallet_path)
    ok, msg = submit_action(node, w, "gov_vote", memo=_j({"prop": prop_id, "choice": choice}))
    _report(ok, msg)

def cmd_finalize(node, prop_id):
    print("\n  Nothing to do: the chain decides a proposal by itself when its voting "
          "period ends (see `proposals`).")

def cmd_exit(node, wallet_path):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    w = load_wallet(wallet_path)
    ans = input("\n  Leave the validator set? Your stake (and your delegators' stake) is "
                "returned after the unbonding period (10 blocks); your 10 locked NFTs "
                "are released at once and can be sold. [y/n]: ").strip().lower()
    if ans != "y": print("Cancelled."); return
    ok, msg = submit_action(node, w, "validator_exit")
    _report(ok, msg)

def cmd_set_commission(node, wallet_path, commission):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    if commission is None:
        print(f"{RD}--commission <0.0-0.5> is required{RS}"); return
    w = load_wallet(wallet_path)
    ok, msg = submit_action(node, w, "validator_commission",
                            memo=_j({"bps": int(round(float(commission) * 10000))}))
    _report(ok, msg)

def cmd_register(node, wallet_path, name=None):
    if not REQUESTS_OK: print(f"{RD}pip install requests{RS}"); return
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    w    = load_wallet(wallet_path)
    addr = w["address"]

    req, live = get_requirements(node)
    n_burn    = int(req.get("nft_burn", VALIDATOR_NFT_MIN))
    n_lock    = int(req.get("nft_lock", VALIDATOR_NFT_LOCK))
    stake_req = float(req["stake_required"])
    burn      = float(req["burn_art"])
    era       = req.get("era")

    addrinfo = api(node, f"/address/{addr}")
    nfts  = addrinfo.get("nfts", [])
    owned = [n for n in nfts if not n.get("staked_to")]
    bal   = addrinfo.get("balance", 0) / ARTOSHI

    print(f"\n  Wallet   : {addr}")
    print(f"  Balance  : {bal:.4f} ART   |   free NFTs: {len(owned)}")
    print(f"\n  Requirements" + (f" (era {era})" if era is not None else "") + ":")
    print(f"    {n_burn} NFT   -> burned permanently")
    print(f"    {n_lock} NFT   -> locked while your node runs (they give the boost; released when you exit)")
    print(f"    {stake_req:g} ART -> stake (locked, returned on exit)")
    print(f"    {burn:g} ART  -> burned")
    if not live:
        print(f"  {YL}! node did not report requirements -- using built-in defaults{RS}")

    if len(owned) < n_burn + n_lock:
        print(f"\n  {RD}Insufficient NFT: {len(owned)}/{n_burn + n_lock}{RS}")
        print(f"  Mine or receive more NFTs first."); return
    if bal < stake_req + burn:
        print(f"\n  {RD}Insufficient ART: {bal:.4f} < {stake_req + burn:g} "
              f"({stake_req:g} stake + {burn:g} burn){RS}"); return

    # Lock the highest-boost NFTs (their boost is what earns more); burn the weakest.
    ranked   = sorted(owned, key=lambda n: n.get("boost_pct", 0), reverse=True)
    locked   = ranked[:n_lock]
    burned   = ranked[n_lock:][-n_burn:] if len(ranked) - n_lock >= n_burn else ranked[n_lock:n_lock + n_burn]
    total_boost = sum(n.get("boost_pct", 0) for n in locked)

    print(f"\n  Locked NFTs ({n_lock}, total boost +{total_boost}%):")
    for n in locked:
        print(f"    {n['rarity']:<12} score:{n['art_score']:.4f} +{n.get('boost_pct',0)}%")
    print(f"  Burned NFTs: {', '.join(n['rarity'] for n in burned)}")

    if name:
        print(f"\n  Validator name: {BD}{name}{RS}  (unique, can be set only once)")
    ans = input(f"\n  Become a validator? ({n_burn} NFTs + {burn:g} ART will be burned, "
                f"{n_lock} NFTs locked) [y/n]: ").strip().lower()
    if ans != "y": print("Cancelled."); return

    ok, msg = submit_action(node, w, "validator_register", amount=int(round(burn * ARTOSHI)),
                            memo=_j({"burn": [n["nft_id"] for n in burned],
                                     "lock": [n["nft_id"] for n in locked],
                                     "name": name or ""}))
    _report(ok, msg)

def cmd_stake(node, wallet_path, validator_addr, amount):
    if not REQUESTS_OK: print(f"{RD}pip install requests{RS}"); return
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    w = load_wallet(wallet_path)

    # View validator info
    val_info = api(node, f"/validator/{validator_addr}")
    if val_info.get("error"):
        print(f"{RD}Validator not found: {validator_addr}{RS}"); return

    total_staked = val_info.get("total_staked", 0)
    commission   = val_info.get("commission", 0.15)
    nft_boost    = val_info.get("nft_boost", 0)
    stats        = api(node, "/stats")
    # /stats' "block_reward" is now int artoshi (standard ledger unit) -- use the "block_reward_art" field instead.
    block_reward = float(stats.get("block_reward_art", BLOCK_REWARD))
    active_vals  = stats.get("active_validators", 1)

    print(f"\n  {BD}Validator:{RS} {short(validator_addr)}")
    print(f"  Total stake: {total_staked:.2f} ART")
    print(f"  Commission: {commission*100:.0f}%")
    print(f"  NFT boost : +{nft_boost}%")

    # Compute APY
    apy = calc_apy(total_staked+amount, block_reward, active_vals,
                   avg_boost=nft_boost, my_stake=amount,
                   my_val_stake=total_staked+amount, commission=commission)
    p = apy.get("personal", {})
    print(f"\n  {BD}APY for your {amount:.4f} ART stake:{RS}")
    print(f"  Daily reward   : {p.get('daily',0):.6f} ART")
    print(f"  Monthly reward : {p.get('monthly',0):.4f} ART")
    print(f"  Yearly reward  : {p.get('yearly',0):.4f} ART")
    print(f"  {GR}APY           : {p.get('apy',0):.2f}%{RS}")

    ans = input(f"\n  Stake {amount:.4f} ART? [y/n]: ").strip().lower()
    if ans != "y": print("Cancelled."); return

    ok, msg = submit_action(node, w, "stake", memo=_j(
        {"validator": validator_addr, "amount": int(round(float(amount) * ARTOSHI))}))
    _report(ok, msg)

def cmd_unstake(node, wallet_path, validator_addr, amount):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    w = load_wallet(wallet_path)
    ok, msg = submit_action(node, w, "unstake", memo=_j(
        {"validator": validator_addr, "amount": int(round(float(amount) * ARTOSHI))}))
    _report(ok, msg, "Submitted -- the stake returns 10 blocks after the block that confirms it")

def cmd_rewards(node, wallet_path):
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    w = load_wallet(wallet_path)
    info = api(node, f"/address/{w['address']}")
    rew  = info.get("pending_rewards", {})
    val  = info.get("validator", {})
    print(f"\n  Pending staker reward : {rew.get('staker_rewards',0):.6f} ART")
    if val:
        print(f"  Validator total earned: {val.get('total_earned',0):.4f} ART")
    print(f"  Total                 : {rew.get('total',0):.6f} ART")

def cmd_claim(node, wallet_path):
    """One transaction claims both the staker reward and (for a validator) the
    commission earnings; the chain mints exactly what is owed."""
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required{RS}"); return
    w = load_wallet(wallet_path)
    ok, msg = submit_action(node, w, "claim")
    _report(ok, msg, "Submitted -- the reward is credited when the next block confirms it")

def cmd_apy(node):
    stats = api(node, "/stats")
    vals  = api(node, "/validators")
    if not stats: print("Not connected to node"); return
    block_reward = float(stats.get("block_reward_art", BLOCK_REWARD))

    total_staked = sum(
        sum(s.values())
        for s in vals.get("stakers", {}).values()
    ) + sum(
        v.get("stake",0) for v in vals.get("validators",[])
    )
    active_vals  = stats.get("active_validators", 0)

    apy_data = calc_apy(max(total_staked,1), block_reward, max(active_vals,1))

    print(f"\n{BD}{'═'*52}{RS}")
    print(f"  ArtCoin APY Calculation")
    print(f"{'═'*52}")
    print(f"  Block reward   : {block_reward:.4f} ART")
    print(f"  Validators     : {active_vals}")
    print(f"  Total stake    : {total_staked:.2f} ART")
    print(f"  Validator pool : {apy_data['yearly_pool']:.2f} ART/year")
    print()
    print(f"  {BD}Staker APY    : {GR}{apy_data['staker_apy']:.2f}%{RS}")
    print(f"  {BD}Validator APY : {GR}{apy_data['validator_apy']:.2f}%{RS}")
    print()
    print(f"  {DM}* Higher NFT boost increases validator APY{RS}")
    print(f"  {DM}* Higher stake decreases APY (dilution){RS}")

_GUARD_LOCK = threading.Lock()


def _guard_load(path):
    """v4 double-signing guard (same format as artcoin/validator/guard.py): {validator: {height: hash}} on disk, and under
    "_ilocks" the InstantLock promises {validator: {"sender:nonce": {"tx", "h"}}}."""
    if not path or not os.path.exists(path):
        return {"_ilocks": {}}
    with open(path, encoding="utf-8") as f:        # unreadable = stop: forgetting what was signed could get us slashed
        raw = json.load(f)
    il = raw.pop("_ilocks", {})
    out = {v: {int(h): x for h, x in d.items()} for v, d in raw.items()}
    out["_ilocks"] = il
    return out


def _guard_write(path, signed):
    if not path:
        return
    out = {v: {str(h): x for h, x in sorted(m.items())} for v, m in signed.items() if v != "_ilocks"}
    if signed.get("_ilocks"):
        out["_ilocks"] = signed["_ilocks"]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)


def _guard_record_ilock(path, signed, validator, sender, nonce, txh, height):
    """InstantLock: True if this validator may lock `txh` for (sender, nonce) -- never a second transaction for one nonce."""
    return bool(_guard_record_ilocks(path, signed, validator, [(sender, nonce, txh)], height))


def _guard_record_ilocks(path, signed, validator, items, height):
    """The items [(sender, nonce, tx hash)] this validator may lock now, remembered on disk in ONE write before any is
    signed. It used to rewrite (and fsync) the whole guard file for every single ilock: under a flood of a few thousand
    payments the validator spent its time writing the file and locked almost nothing (testnet 3, 19 December)."""
    with _GUARD_LOCK:
        d = signed.setdefault("_ilocks", {}).setdefault(validator, {})
        ok, changed = [], False
        for sender, nonce, txh in items:
            k = f"{sender}:{int(nonce)}"
            if k in d:
                if d[k]["tx"] == txh:
                    ok.append((sender, nonce, txh))
                continue
            d[k] = {"tx": txh, "h": int(height)}
            ok.append((sender, nonce, txh))
            changed = True
        if changed:
            for kk in [kk for kk, e in d.items() if e["h"] < int(height) - 300]:
                del d[kk]
            _guard_write(path, signed)
        return ok


def ilock_hash(validator, height, sender, nonce, txh, chain_id):
    memo = json.dumps({"from": sender, "nonce": int(nonce), "tx": txh}, separators=(",", ":"), sort_keys=True)
    fields = ["artcoin-tx-v2", validator, ZERO_ADDR, 0, 0, int(height), 0, "ilock", memo, chain_id]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def make_ilock(w, chain_id, height, sender, nonce, txh):
    """The ilock message POST /ilock expects (docs/31-instant-lock.md)."""
    return {"validator": w["address"], "pk": w.get("public_key_hex", ""), "height": int(height), "from": sender,
            "nonce": int(nonce), "tx": txh, "chain_id": chain_id,
            "sig": sign_message(w["private_key_hex"], ilock_hash(w["address"], height, sender, nonce, txh, chain_id))}


def ilock_once(node, w, signed, guard_path=None, wait=10):
    """Long-poll the node for payments to lock, lock each (at most one transaction per sender and nonce, ever)."""
    r = api(node, f"/ilock/todo/{w['address']}?wait={int(wait)}", timeout=int(wait) + 10)
    if not r or not r.get("ok"):
        return -1
    if r.get("active") is False:
        time.sleep(60)          # InstantLock not active yet (or this wallet is not a validator): look again in a minute
        return 0
    n = 0
    items = [(i["from"], i["nonce"], i["tx"]) for i in r.get("todo", [])]
    allowed = _guard_record_ilocks(guard_path, signed, w["address"], items, r["height"])
    for sender, nonce, txh in allowed:
        res = api(node, "/ilock", "POST", make_ilock(w, r["chain_id"], r["height"], sender, nonce, txh))
        n += 1 if res.get("ok") else 0
    # Offered a transaction for a nonce this validator already promised to another one: the node lost (or never got) its
    # ilock. Send that promise again -- the same signature, it is deterministic -- so the node and the other validators
    # see it (once per nonce); never sign the offered one.
    refused = [x for x in items if x not in allowed]
    promises = signed.get("_ilocks", {}).get(w["address"], {})
    for sender, nonce, txh in refused:
        k = f"{sender}:{int(nonce)}"
        e = promises.get(k)
        if e is None or k in _REPOSTED:
            continue
        _REPOSTED.add(k)
        api(node, "/ilock", "POST", make_ilock(w, r["chain_id"], int(e["h"]), sender, nonce, e["tx"]))
    if not items and r.get("busy"):
        time.sleep(2)                   # the node had no room for a waiting request
    if items and not allowed:
        time.sleep(1)                   # only offers it must refuse: do not ask again at once
    return n


_REPOSTED = set()                       # "sender:nonce" whose promise ilock_once sent again


try:
    from artcoin.core.blockchain import USER_TYPES as _USER_TYPES
    from artcoin.core.constants import MAX_REORG_DEPTH as _REORG
except Exception:                                    # stand-alone copy without the package: the values of rules v12
    _USER_TYPES, _REORG = None, 144

_BLK = {}            # block hash -> (height, previous hash, [("sender:nonce", tx hash) of its user transactions])


def _blk(node, h):
    """Read block `h` of the node's chain into _BLK: (hash, entry), or None if the node did not answer."""
    b = api(node, f"/block/{h}")
    if not b or "hash" not in b:
        return None
    rows = [(f"{t.get('sender')}:{t.get('nonce')}", tx_hash_of(t)) for t in (b.get("transactions") or [])[1:]
            if (t.get("tx_type") in _USER_TYPES if _USER_TYPES else t.get("tx_type") not in ("attestation", "ilock"))]
    v = (int(b.get("index", h)), b.get("previous_hash") or b.get("prev_hash"), rows)
    _BLK[b["hash"]] = v
    if len(_BLK) > 2000:                             # keep the newest blocks
        for k, _ in sorted(_BLK.items(), key=lambda kv: kv[1][0])[:500]:
            del _BLK[k]
    return b["hash"], v


def _block_tainted(node, signed, validator, height, block_hash):
    """Why this validator must not attest block (height, block_hash) now, or None if it may.

    It must not when that block, or an ancestor in the slashing window, holds a user transaction that contradicts one of
    its InstantLock promises (D5): exactly what actions.ilock_evidence_problem would slash -- a block at or after the
    promise's height and at most MAX_REORG_DEPTH below the attested block. The window is what lets a validator attest again
    once such a block is deep enough; reading it walks back through cached blocks by their previous hash, so a round
    fetches only the blocks it has not seen (it used to fetch every block since the oldest promise, every 5 seconds)."""
    promises = signed.get("_ilocks", {}).get(validator, {})
    if not promises:
        return None
    floor = max(min(e["h"] for e in promises.values()), int(height) - _REORG)
    h, hx = int(height), block_hash
    while h >= floor and hx:
        v = _BLK.get(hx)
        if v is None:
            got = _blk(node, h)
            if got is None:
                return "the node did not answer; trying again"
            if got[0] != hx:
                return "the node's chain changed under it (reorganisation); trying again"
            v = got[1]
        for k, txh in v[2]:
            e = promises.get(k)
            if e is not None and h >= int(e["h"]) and e["tx"] != txh and not e.get("void"):
                if _promise_void(node, signed, k, e):
                    continue
                return (f"block #{h} holds a payment that contradicts an InstantLock this validator signed ({k[:16]}...); "
                        f"attesting again from block #{h + _REORG + 1} at the latest")
        h, hx = h - 1, v[1]
    return None


EXTRA_NODES = []      # --extra-node: more nodes asked for the votes that make a promise void (rules v13)


def _promise_void(node, signed, key, e):
    """True if the promise `e` for `key` ("sender:nonce") can no longer have become a lock, so attesting a block that
    contradicts it is not slashable (rules v13, docs/31-instant-lock.md section 6): from ILOCK_PROOF_HEIGHT the evidence
    must show the lock formed -- signers with > 2/3 of the lock weight at the promise's height -- and the ilocks of the
    OTHER transactions for this nonce already hold >= 1/3 of it (no validator signs two). Remembered in the guard file.
    Before that rule, with weights the node does not know, or while the other side holds less: False (stay out)."""
    sender, _, nonce = key.rpartition(":")
    other = total = 0
    for n in [node] + [x for x in EXTRA_NODES if x != node]:
        # its own node first; then the others (--extra-node): an ilock that never reached this validator's node may be on
        # another one. Each answer stands on its own (every node checked the signatures it counts).
        v = api(n, f"/ilock/votes/{sender}/{nonce}?h={int(e['h'])}")
        if not v or not v.get("ok") or not v.get("proof_rule") or not v.get("weights_known"):
            continue
        total = int(v.get("total") or 0)
        other = sum(int(w) for t, w in (v.get("txs") or {}).items() if t != e["tx"])
        if total > 0 and 3 * other >= total:
            break
    if total <= 0 or 3 * other < total:
        return False
    with _GUARD_LOCK:
        e["void"] = True
    print(f"  {YL}! promise {key[:16]}...:{nonce} never became a lock (the other transaction holds {100 * other // total}% "
          f"of the lock weight): attesting the chain that mined it is safe{RS}")
    return True


def _guard_record(path, signed, validator, height, block_hash):
    """True if (validator, height, block_hash) may be signed; remembers it on disk BEFORE the signature is sent."""
    d = signed.setdefault(validator, {})
    prev = d.get(int(height))
    if prev is not None:
        return prev == block_hash
    d[int(height)] = block_hash
    for h in sorted(d)[:-4096]:
        del d[h]
    with _GUARD_LOCK:
        _guard_write(path, signed)
    return True

def attest_once(node, w, guard_path=None):
    """One round: ask the node which blocks still need our attestation, sign and
    send them. Returns the number accepted (or -1 if the node is unreachable).
    never signs a second, different block at a height already signed (that is slashable): `guard_path` remembers."""
    r = api(node, f"/attest/todo/{w['address']}")
    if not r or not r.get("ok"):
        return -1
    n = 0
    signed = _SIGNED.get(guard_path) or _SIGNED.setdefault(guard_path, _guard_load(guard_path))
    for item in r.get("todo", []):
        why = _block_tainted(node, signed, w["address"], item["height"], item["hash"])
        if why:
            print(f"  {YL}! block #{item['height']}: not attesting it: {why}{RS}")
            continue
        if not _guard_record(guard_path, signed, w["address"], item["height"], item["hash"]):
            print(f"  {YL}! block #{item['height']}: a different block was already signed at this height (reorganisation); "
                  f"not signing again (double signing is slashed){RS}")
            continue
        tx = make_attestation(w, r["chain_id"], item["height"], item["hash"])
        res = api(node, "/attest", "POST", tx)
        if res.get("ok"):
            n += 1
            print(f"  {GR}✓{RS} attested block #{item['height']} {item['hash'][:12]}...")
        else:
            print(f"  {YL}✗ block #{item['height']}: {res.get('msg') or res.get('error')}{RS}")
    return n

_SIGNED = {}          # guard path -> the loaded guard (shared by the attest and the InstantLock threads)


def cmd_attest(node, wallet_path, interval=5.0, once=False):
    """Run as a validator node: keep signing the blocks of the chain. Leave it
    running -- a block you do not attest in time pays you nothing."""
    if not wallet_path or not os.path.exists(wallet_path):
        print(f"{RD}--wallet is required (file not found: {wallet_path}){RS}"); return
    w = load_wallet(wallet_path)
    guard = wallet_path + ".attest_guard.json"
    print(f"  Validator node: attesting as {w['address']} -> {node}  (Ctrl+C to stop)")
    print(f"  double-signing guard: {guard}  (keep it: it remembers what this validator signed)")
    signed = _SIGNED.setdefault(guard, _guard_load(guard))
    if not once:
        def _locker():                               # InstantLock: payments are locked within a second, not every `interval`
            while True:
                try:
                    if ilock_once(node, w, signed, guard) < 0:
                        time.sleep(2)
                except Exception:
                    time.sleep(2)
        threading.Thread(target=_locker, daemon=True).start()
    try:
        while True:
            if attest_once(node, w, guard) < 0:
                print(f"  {YL}node not reachable, retrying...{RS}")
            if once:
                return
            time.sleep(max(0.5, float(interval)))
    except KeyboardInterrupt:
        print("\n  stopped")

def cmd_validators(node):
    vals = api(node, "/validators")
    vs   = vals.get("validators", [])
    if not vs: print("No validators"); return
    print(f"\n{BD}{'═'*78}{RS}")
    print(f"  {'Name':18}  {'Address':20}  {'Stake':>10}  {'Boost':>6}  {'Comm':>5}  {'Rep':>4}  {'Earned':>10}  {'Status'}")
    print(f"{'─'*78}")
    for v in vs:
        active = v.get("is_active", not v.get("exited", False))
        if active:
            status = f"{GR}Active{RS}"
        elif v.get("exited"):
            status = f"{YL}Exited/Unbonding{RS}"
        elif v.get("registered_at") is not None:            # registered, inside the 100-block warm-up
            status = f"{YL}Warming up (active from block {int(v['registered_at']) + 100}){RS}"
        else:
            status = f"{YL}Inactive{RS}"
        print(f"  {(v.get('name') or '-')[:18]:<18}  {short(v['address'],20):<20}  {v.get('stake',0):>10.2f}  "
              f"+{v.get('nft_boost',0):>4}%  {v.get('commission',0)*100:>4.0f}%  {v.get('reputation',100):>4.0f}  "
              f"{v.get('total_earned',0):>10.4f}  {status}")

# ── Main ─────────────────────────────────────────────────────────
def _banner(role):
    """The branded banner when the full project is next to this file; a one-line mark when this file runs on its own."""
    try:
        from artcoin.branding import print_banner
        print_banner(role)
    except ImportError:
        print(f"\n  \u20b3 ArtCoin {role}\n")

def main():
    _banner("Attest")
    p = argparse.ArgumentParser(description="ArtCoin Validator Tool")
    p.add_argument("command", choices=["status","register","stake","unstake",
                                        "rewards","claim","apy","validators",
                                        "set-commission","set-name",
                                        "proposals","propose","vote","finalize","exit",
                                        "attest"])
    p.add_argument("--wallet", help="Wallet JSON file")
    p.add_argument("--extra-node", action="append", default=[], dest="extra_node",
                   help="attest: another node to ask for InstantLock votes (repeatable), e.g. --extra-node https://seed1.artcoin.network")
    p.add_argument("--node",   default="http://localhost:5000",
                   help="node URL; several separated by commas give failover: http://localhost:5001,http://other:5001")
    p.add_argument("--validator", help="Validator address (for stake/unstake)")
    p.add_argument("--amount", type=float, default=0, help="ART amount")
    p.add_argument("--name", default=None,
                   help="Validator display name (register / set-name); unique, set once")
    p.add_argument("--title", default=None, help="Proposal title (propose)")
    p.add_argument("--text", "--description", dest="text", default="", help="Text of a text proposal (propose)")
    p.add_argument("--kind", default="text", choices=["text", "feature"], help="Proposal kind (propose), default: text")
    p.add_argument("--feature", default=None, choices=["shield", "spool"], help="Feature to switch (propose --kind feature)")
    p.add_argument("--action", dest="gov_action", default=None, choices=["activate", "pause", "resume"],
                   help="Switch (propose --kind feature)")
    p.add_argument("--proposal", default=None, help="Proposal id (vote / finalize)")
    p.add_argument("--choice", default=None, help="yes | no | veto (vote)")
    p.add_argument("--active", action="store_true", help="Only proposals still in voting (proposals)")
    p.add_argument("--commission", type=float, default=None,
                   help="New commission rate (e.g. 0.15 = 15%%)")
    p.add_argument("--interval", type=float, default=5.0,
                   help="attest: seconds between checks (default 5)")
    p.add_argument("--once", action="store_true",
                   help="attest: run one round and exit")
    args = p.parse_args()
    EXTRA_NODES[:] = [x.rstrip("/") for x in args.extra_node]

    cmds = {
        "status":     lambda: cmd_status(args.node, args.wallet),
        "register":   lambda: cmd_register(args.node, args.wallet, args.name),
        "stake":      lambda: cmd_stake(args.node, args.wallet, args.validator, args.amount),
        "unstake":    lambda: cmd_unstake(args.node, args.wallet, args.validator, args.amount),
        "rewards":    lambda: cmd_rewards(args.node, args.wallet),
        "claim":      lambda: cmd_claim(args.node, args.wallet),
        "apy":        lambda: cmd_apy(args.node),
        "validators": lambda: cmd_validators(args.node),
        "set-commission": lambda: cmd_set_commission(args.node, args.wallet, args.commission),
        "set-name":   lambda: cmd_set_name(args.node, args.wallet, args.name),
        "proposals":  lambda: cmd_proposals(args.node, args.active),
        "propose":    lambda: cmd_propose(args.node, args.wallet, args.title, args.text, args.kind, args.feature, args.gov_action),
        "vote":       lambda: cmd_vote(args.node, args.wallet, args.proposal, args.choice),
        "finalize":   lambda: cmd_finalize(args.node, args.proposal),
        "exit":       lambda: cmd_exit(args.node, args.wallet),
        "attest":     lambda: cmd_attest(args.node, args.wallet, args.interval, args.once),
    }
    cmds[args.command]()

if __name__ == "__main__":
    main()
