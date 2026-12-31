"""Writes docs/pool_vectors.json (+ artcoin-rs/vectors/): differential vectors for the Rust mempool, attestation pool and
block template.  The ORACLE is the real Python `Blockchain` (`add_transaction`, `add_attestation`, `create_candidate`,
`submit_block`) running on the golden chain's real history (validators, NFTs, stakes) with its own wallets.

Per scenario: base = the first H blocks of docs/golden_chain_a.json; then a seeded random list of operations
  tx        add_transaction(tx)                  -> (ok, message)
  attest    add_attestation(tx)                  -> (ok, message)
  template  create_candidate(miner)              -> the candidate block (hashes, coinbase, merkle root, ...)
  block     mine that candidate (4-bit PoW) and submit it -> the pool is cleaned
After every operation the pool (pending order, attestation keys) is recorded.  The clock is fixed (`time.time`).

Messages: the Rust pool-level rules speak Python's words; messages that come from the shared block rules differ, so the
vectors carry the verdict, a class ("sig" = contains signature / does not match / public key format, as the P2P layer scores
on) and the message head.  Usage: python3 tools/gen_pool_vectors.py"""
import copy, hashlib, json, os, random, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
from artcoin.core import constants as C, poaw as P
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, Transaction, merkle_root
from artcoin.core.state_hash import state_hash
from artcoin.wallet.wallet import Wallet
from artcoin.validator import registry as registry_mod
from artcoin.governance import proposals as gov_mod
import gen_golden_chain as G

OUT = os.path.join(ROOT, "docs", "pool_vectors.json")
ZERO = "0" * 64
GOLD = json.load(open(os.path.join(ROOT, "docs", "golden_chain_a.json")))
SEED = 424242
CLOCK = [1_700_100_000.0]
time.time = lambda: CLOCK[0]


def configure():            # the constants gen_golden_chain.main() runs under
    C.GOVERNANCE_ENABLED = True
    C.INITIAL_DIFFICULTY = 4; C.MAX_FUTURE_DRIFT = 10 ** 9; C.LAUNCH_TIMESTAMP = 1_699_999_000; C.COINBASE_MATURITY = 1; C.VALIDATOR_PHASE_START = 10
    C.VALIDATOR_STAKE_MIN = 100 * 10 ** 8; C.STAKE_CAP_PCT = 0.5; C.STAKE_CAP_MIN_VALIDATORS = 3
    C.EPOCH_BLOCKS = 12; C.VALIDATOR_UNBONDING = 8
    C.ARTNAMES_ACTIVATION_HEIGHT = 1; C.ARTNFT_TRANSFER_HEIGHT = 1     # (rules v10; the vectors move ArtNFTs early)
    registry_mod.MIN_ACTIVE_BLOCKS = 10
    C.FEATURE_GOVERNANCE = True; C.GOV_START_HEIGHT = 10; C.GOV_VOTING_PERIOD = 24; C.GOV_SIGNAL_WINDOW = 8; C.GOV_ENACT_DELAY = 12
    C.GOV_MIN_VALIDATORS = 2; C.GOV_COOLDOWN = 40; C.GOV_MAX_OPEN = 4; C.SHIELD_ACTIVATION_HEIGHT = 60; C.SPOOL_ACTIVATION_HEIGHT = 60


configure()
# The higher fee a busy mempool asks for is a policy of the Python node only (not consensus): the vectors compare the rules
# both implementations have.
Blockchain.MEMPOOL_FEE_MAX_MULT = 1
WALLETS = [Wallet(f"g{i}", _entropy=hashlib.sha256(b"golden%d-%d" % (SEED, i)).digest()[:16]) for i in range(5)]
assert [w.address for w in WALLETS] == GOLD["wallets"][:5], "wallets are not the golden ones"
OTHER = Wallet("stranger", _entropy=hashlib.sha256(b"pool-stranger").digest()[:16])     # never funded, never a validator

HEADS = ["Invalid nonce", "Too many unconfirmed", "An earlier queued transaction", "Insufficient balance",
         "Fee too low", "Mempool full", "Duplicate transaction", "RBF fee insufficient", "TX too old", "TX timestamp in the future",
         "Memo too long", "Amount too small", "Replay attack", "Chain ID mismatch", "Too many rejected actions", "Negative amount",
         "Invalid sender", "Invalid recipient", "Signature and public key required", "Public key does not match",
         "Invalid public key format", "Not an attestation"]


def classify(ok, msg):
    low = msg.lower()
    cls = "sig" if (not ok) and ("signature" in low or "does not match" in low or "public key format" in low) else "other"
    head = next((h for h in HEADS if msg.startswith(h)), "")
    return {"ok": bool(ok), "cls": cls, "head": head, "msg": msg if len(msg) < 200 else msg[:200]}


def build_chain(h):
    bc = Blockchain(testnet=True)
    for e in GOLD["blocks"][:h]:
        ok, msg = bc.submit_block(Block.from_dict(e["block"])); assert ok, msg
    return bc


def mk(w, to, amount, fee, nonce, ts, memo="", ttype="transfer", chain_id=None):
    return G.transfer(w, to, amount, fee, nonce, ts, chain_id if chain_id is not None else bc_ref[0].chain_id, memo, ttype)


bc_ref = [None]


def mine_block(blk):
    return G.mine(blk)


def cand_dict(b):
    return {"index": b.index, "timestamp": b.timestamp, "difficulty": b.difficulty, "merkle_root": b.merkle_root,
            "hash": b.hash, "previous_hash": b.previous_hash, "miner": b.miner,
            "txs": [t.tx_hash() for t in b.transactions], "coinbase_amount": b.transactions[0].amount,
            "coinbase_timestamp": b.transactions[0].timestamp}


def pool_state(bc):
    return {"pending": [t.tx_hash() for t in bc.pending_tx],
            "attest": sorted([k[1], k[0]] for k in bc.attestation_pool)}      # [height, sender]


def gen_scenario(h, seed, cfg=None, only=None):
    cfg = cfg or {}
    saved = (C.MAX_MEMPOOL_SIZE, C.MAX_PENDING_PER_SENDER, C.ACTION_FAIL_LIMIT)
    C.MAX_MEMPOOL_SIZE = cfg.get("max_mempool", saved[0]); C.MAX_PENDING_PER_SENDER = cfg.get("max_pending_per_sender", saved[1])
    C.ACTION_FAIL_LIMIT = cfg.get("action_fail_limit", saved[2])
    try:
        out = _gen_scenario(h, seed, only)
    finally:
        C.MAX_MEMPOOL_SIZE, C.MAX_PENDING_PER_SENDER, C.ACTION_FAIL_LIMIT = saved
    out["cfg"] = {"max_mempool": cfg.get("max_mempool", saved[0]), "max_pending_per_sender": cfg.get("max_pending_per_sender", saved[1]), "action_fail_limit": cfg.get("action_fail_limit", saved[2])}
    return out


def _gen_scenario(h, seed, only=None):
    r = random.Random(seed)
    bc = build_chain(h); bc_ref[0] = bc
    base_ts = bc.last_block.timestamp
    CLOCK[0] = float(base_ts + 30)
    ops = []

    def now(): return int(CLOCK[0])
    def rich(): return [w for w in WALLETS if bc.get_balance(w.address) > 5 * 10 ** 8]
    def free_nfts(addr): return [k for k in sorted(bc.nfts) if bc.nfts[k].owner == addr and not bc.nfts[k].staked_to]

    def tx_for(variant):
        cand = rich() or WALLETS
        w = r.choice(cand); to = r.choice([x for x in WALLETS if x is not w]).address
        nonce = bc.next_nonce(w.address); fee = 5000; amt = r.choice([10_000, 50_000, 10 ** 6, 10 ** 7])
        t = now()
        if variant == "ok": return mk(w, to, amt, fee, nonce, t)
        if variant == "rich_fee": return mk(w, to, amt, fee + r.randrange(1000, 90_000), nonce, t)
        if variant == "low_fee": return mk(w, to, amt, 100, nonce, t)
        if variant == "dust": return mk(w, to, 5, fee, nonce, t)
        if variant == "future": return mk(w, to, amt, fee, nonce, t + 601)
        if variant == "old": return mk(w, to, amt, fee, nonce, t - 7201)
        if variant == "memo": return mk(w, to, amt, fee + 4000, nonce, t, memo="x" * 257)
        if variant == "gap": return mk(w, to, amt, fee, nonce + 2, t)
        if variant == "low_nonce": return mk(w, to, amt, fee, max(1, nonce - 1 - r.randrange(2)), t)
        if variant == "broke": return mk(WALLETS[0] if not rich() else r.choice(rich()), to, 10 ** 15, fee, nonce if rich() else bc.next_nonce(WALLETS[0].address), t)
        if variant == "stranger": return mk(OTHER, to, amt, fee, 1, t)
        if variant == "chain": return mk(w, to, amt, fee, nonce, t, chain_id="other-chain")
        if variant == "badsig":
            x = mk(w, to, amt, fee, nonce, t); x.signature = ("0" if x.signature[0] != "0" else "1") + x.signature[1:]; return x
        if variant == "pkmismatch":
            x = mk(w, to, amt, fee, nonce, t); x.public_key = r.choice([o for o in WALLETS if o is not w]).public_key_hex; return x
        if variant == "nosig":
            x = mk(w, to, amt, fee, nonce, t); x.signature = ""; return x
        if variant in ("old_edge", "fut_edge", "readd"):
            return mk(w, to, amt, fee, nonce, t - (7200 if variant == "old_edge" else 9000 if variant == "readd" else -600))
        if variant == "memo_edge": return mk(w, to, amt, 9000, nonce, t, memo="m" * 256)
        if variant in ("dust_edge", "dust_edge1"):
            return mk(w, to, C.MIN_TX_AMOUNT - (variant == "dust_edge1"), fee, nonce, t)
        if variant in ("fee_edge", "fee_edge1"):
            x = mk(w, to, amt, fee, nonce, t); lo = x.calc_min_fee() - (variant == "fee_edge1")
            return mk(w, to, amt, lo, nonce, t)
        if variant in ("bal_edge", "bal_edge1"):
            w2 = max(WALLETS, key=lambda q: bc.get_balance(q.address)); n2 = bc.next_nonce(w2.address)
            queued = sum(q.amount + q.fee for q in bc.pending_tx if q.sender == w2.address)
            return mk(w2, to if to != w2.address else OTHER.address, bc.get_balance(w2.address) - queued - fee + (variant == "bal_edge1"), fee, n2, t)
        if variant == "rbf_edge":
            q = [x for x in bc.pending_tx if x.tx_type == "transfer"]
            if not q: return mk(w, to, amt, fee, nonce, t)
            old = r.choice(q); w2 = next(x for x in WALLETS if x.address == old.sender)
            import math
            return mk(w2, to, amt, r.choice([math.ceil(old.fee * 1.1), math.ceil(old.fee * 1.1) - 1]), old.nonce, t)
        if variant == "badpk":
            x = mk(w, to, amt, fee, nonce, t); x.public_key = "zz" * 33; return x
        if variant == "badrecipient": return mk(w, "ART1notanaddress", amt, fee, nonce, t)
        if variant == "negative": return mk(w, to, -5, fee, nonce, t)
        if variant == "foo": return mk(w, to, amt, fee, nonce, t, ttype="foo")
        if variant == "coinbase": return mk(w, to, amt, fee, nonce, t, ttype="coinbase")
        if variant == "rbf":        # replace a queued tx of this sender
            q = [x for x in bc.pending_tx if x.tx_type == "transfer"]
            if not q: return mk(w, to, amt, fee, nonce, t)
            old = r.choice(q); w2 = next(x for x in WALLETS if x.address == old.sender)
            return mk(w2, to, amt, r.choice([old.fee, old.fee + 1, int(old.fee * 1.1), int(old.fee * 1.1) + 2, old.fee * 3]), old.nonce, t, memo=r.choice(["", "rbf"]))
        if variant == "dup":
            q = bc.pending_tx
            return copy.deepcopy(r.choice(q)) if q else mk(w, to, amt, fee, nonce, t)
        if variant == "nft_ok":
            for w2 in r.sample(WALLETS, 5):
                ids = free_nfts(w2.address)
                if ids: return mk(w2, r.choice([x for x in WALLETS if x is not w2]).address, 0, 100_000, bc.next_nonce(w2.address), t, memo=r.choice(ids), ttype="nft_transfer")
            return mk(w, to, amt, fee, nonce, t)
        if variant == "nft_bad":
            return mk(w, to, 0, 100_000, nonce, t, memo="ab" * 32, ttype="nft_transfer")
        if variant == "stake":
            v = r.choice(WALLETS).address
            return mk(w, ZERO, 0, 100_000, nonce, t, memo=json.dumps({"validator": v, "amount": r.choice([1, 5, 10 ** 9, 10 ** 12])}), ttype="stake")
        if variant == "claim": return mk(w, ZERO, 0, 100_000, nonce, t, memo="", ttype="claim")
        if variant == "unstake":
            v = r.choice(WALLETS).address
            return mk(w, ZERO, 0, 100_000, nonce, t, memo=json.dumps({"validator": v, "amount": r.choice([1, 10 ** 9])}), ttype="unstake")
        if variant == "vote": return mk(w, ZERO, 0, 100_000, nonce, t, memo=json.dumps({"proposal": "nope", "vote": "yes"}), ttype="gov_vote")
        raise KeyError(variant)

    VARIANTS = ["ok"] * 8 + ["rich_fee"] * 3 + ["low_fee", "dust", "future", "old", "memo", "gap", "low_nonce", "broke", "stranger", "chain",
                "badsig", "pkmismatch", "nosig", "badpk", "badrecipient", "negative", "foo", "coinbase"] \
               + ["rbf"] * 4 + ["dup"] * 2 + ["nft_ok"] * 4 + ["nft_bad", "stake", "stake", "claim", "unstake", "vote"] \
               + ["old_edge", "fut_edge", "readd", "memo_edge", "dust_edge", "dust_edge1", "fee_edge", "fee_edge1", "bal_edge", "bal_edge1", "rbf_edge", "rbf_edge"]

    def attest_tx(variant):
        top = bc.height
        hh = top - r.choice([0, 0, 1, 2]) if variant in ("ok", "dup", "badsig", "stranger", "wronghash") else top - r.choice([3, 4, 50]) if variant == "window" else 3
        hh = max(hh, 0)
        vals = [x for x in WALLETS if (bc.registry.get_info(x.address) is not None and bc.registry.get_info(x.address).is_active(hh))]
        w = OTHER if variant == "stranger" else r.choice(vals or WALLETS)
        memo = bc.chain[hh].hash if hh < len(bc.chain) else "0" * 64
        if variant == "wronghash": memo = "f" * 64
        t = Transaction(sender=w.address, recipient=ZERO, amount=0, fee=0, nonce=hh, timestamp=0, tx_type="attestation",
                        memo=memo, public_key=w.public_key_hex, chain_id=bc.chain_id)
        t.signature = w.sign(t.tx_hash())
        if variant == "badsig": t.signature = ("0" if t.signature[0] != "0" else "1") + t.signature[1:]
        if variant == "fee": t.fee = 5; t.signature = w.sign(t.tx_hash())
        if variant == "notatt": t.tx_type = "transfer"
        return t

    if only: VARIANTS = only
    A_VARIANTS = ["ok"] * 10 + ["dup"] * 3 + ["badsig", "stranger", "wronghash", "window", "window", "fee", "notatt"]
    n_ops = r.randrange(30, 55)
    for _ in range(n_ops):
        k = r.random()
        CLOCK[0] += r.choice([0, 0, 1, 5, 20])
        if k < .55:
            v = r.choice(VARIANTS)
            try: tx = tx_for(v)
            except Exception as e: continue
            res = bc._add_transaction(tx, True) if v == "readd" else bc.add_transaction(tx)
            ops.append({"op": "tx", "variant": v, "tx": tx.to_dict(), "now": CLOCK[0], "res": classify(*res), "pool": pool_state(bc), "readd": v == "readd"})
        elif k < .80:
            v = r.choice(A_VARIANTS)
            tx = attest_tx(v)
            res = bc.add_attestation(tx)
            results = [classify(*res)]
            if v == "dup" and res[0] and r.random() < .7:                       # the same attestation again -> "already known"
                results.append(classify(*bc.add_attestation(copy.deepcopy(tx))))
            ops.append({"op": "attest", "variant": v, "tx": tx.to_dict(), "now": CLOCK[0], "results": results, "pool": pool_state(bc)})
        elif k < .90:
            miner = r.choice(WALLETS).address
            cb = bc.create_candidate(miner)
            ops.append({"op": "template", "miner": miner, "now": CLOCK[0], "cand": cand_dict(cb), "pool": pool_state(bc)})
        else:
            miner = r.choice(WALLETS).address
            saved = None
            tr = [i for i, q in enumerate(bc.pending_tx) if q.tx_type == "transfer"]
            if tr and r.random() < .4:        # another miner confirmed a COMPETING tx (same sender + nonce): ours must leave the pool
                i = r.choice(tr); orig = bc.pending_tx[i]; w2 = next(x for x in WALLETS if x.address == orig.sender)
                alt = mk(w2, orig.recipient, orig.amount, orig.fee + r.randrange(1, 500), orig.nonce, now(), memo="competitor")
                saved = list(bc.pending_tx); bc.pending_tx[i] = alt
            cb = mine_block(bc.create_candidate(miner))
            if saved is not None: bc.pending_tx = saved
            ok, msg = bc.submit_block(cb)
            assert ok, msg
            ops.append({"op": "block", "miner": miner, "now": CLOCK[0], "block": cb.to_dict(), "pool": pool_state(bc), "state_hash": state_hash(bc)})
            CLOCK[0] = max(CLOCK[0], float(bc.last_block.timestamp) + 1)
    return {"base_height": h, "seed": seed, "start_now": float(base_ts + 30), "ops": ops}


def main():
    scenarios = []
    for h in (30, 60, 78, 84, 95, 120, 160, 190, 215, 235):    # (validators are active only late in the golden chain)
        for s in range(5):
            scenarios.append(gen_scenario(h, h * 100 + s))
    # fill the pool to its limits: 25 queued transfers per sender, then one more
    bc = build_chain(95); bc_ref[0] = bc
    w = max(WALLETS, key=lambda x: bc.get_balance(x.address)); CLOCK[0] = float(bc.last_block.timestamp + 30)
    ops = []
    for i in range(27):
        tx = mk(w, WALLETS[(i + 1) % 5].address if WALLETS[(i + 1) % 5] is not w else OTHER.address, 20_000, 5000, bc.next_nonce(w.address), int(CLOCK[0]))
        ops.append({"op": "tx", "variant": "queue", "tx": tx.to_dict(), "now": CLOCK[0], "res": classify(*bc.add_transaction(tx)), "pool": pool_state(bc)})
    cb = bc.create_candidate(w.address)
    ops.append({"op": "template", "miner": w.address, "now": CLOCK[0], "cand": cand_dict(cb), "pool": pool_state(bc)})
    scenarios.append({"base_height": 95, "seed": 0, "start_now": float(bc.last_block.timestamp + 30), "ops": ops,
                      "cfg": {"max_mempool": C.MAX_MEMPOOL_SIZE, "max_pending_per_sender": C.MAX_PENDING_PER_SENDER, "action_fail_limit": C.ACTION_FAIL_LIMIT}})
    for sd in range(6):          # tiny pool: eviction by the relay-fee threshold, "Mempool full", RBF under pressure
        scenarios.append(gen_scenario(95 + 10 * (sd % 3), 7000 + sd, {"max_mempool": 10}, ["ok", "rich_fee", "rich_fee", "nft_ok", "rbf", "low_fee", "ok"]))
    for sd in range(4):          # failed actions from one sender: the dry-run throttle (2 per minute) and a 3-deep queue
        scenarios.append(gen_scenario(120, 8000 + sd, {"action_fail_limit": 2, "max_pending_per_sender": 3}, ["stake", "stake", "unstake", "claim", "ok", "ok", "rich_fee", "vote", "nft_bad"]))

    # equal fee rates from several senders, several txs each: the heap tie-break decides the order
    bc = build_chain(95); bc_ref[0] = bc
    T = float(bc.last_block.timestamp + 30); CLOCK[0] = T; ops = []
    senders = [x for x in WALLETS if bc.get_balance(x.address) > 10 ** 9]
    for rnd in range(3):
        for w in senders:
            tx = mk(w, OTHER.address, 20_000, 6000, bc.next_nonce(w.address), int(T))
            ops.append({"op": "tx", "variant": "tie", "tx": tx.to_dict(), "now": T, "res": classify(*bc.add_transaction(tx)), "pool": pool_state(bc)})
    ops.append({"op": "template", "miner": WALLETS[1].address, "now": T, "cand": cand_dict(bc.create_candidate(WALLETS[1].address)), "pool": pool_state(bc)})
    scenarios.append({"base_height": 95, "seed": 3, "start_now": T, "ops": ops,
                      "cfg": {"max_mempool": C.MAX_MEMPOOL_SIZE, "max_pending_per_sender": C.MAX_PENDING_PER_SENDER, "action_fail_limit": C.ACTION_FAIL_LIMIT}})
    print("tie scenario senders:", len(senders))
    # tie-break after a re-push: the sender with the larger address pays more on its first tx, then both pay the same
    bc = build_chain(95); bc_ref[0] = bc
    T = float(bc.last_block.timestamp + 30); CLOCK[0] = T; ops = []
    two = sorted([x for x in WALLETS if bc.get_balance(x.address) > 10 ** 9], key=lambda x: x.address)
    lo, hi = two[0], two[-1]
    plan = [(hi, 8000), (hi, 6000), (lo, 7000), (lo, 6000)]
    target_size = None
    for w, fee in plan:
        base_nonce = bc.next_nonce(w.address)
        for k in range(200):              # equal fee AND equal size => exactly equal fee rate (DER signatures differ in length)
            tx = mk(w, OTHER.address, 20_000, fee, base_nonce, int(T) - k)
            if fee != 6000 or target_size is None or tx.size_bytes() == target_size: break
        if fee == 6000 and target_size is None: target_size = tx.size_bytes()
        ops.append({"op": "tx", "variant": "tie2", "tx": tx.to_dict(), "now": T, "res": classify(*bc.add_transaction(tx)), "pool": pool_state(bc)})
    ops.append({"op": "template", "miner": WALLETS[2].address, "now": T, "cand": cand_dict(bc.create_candidate(WALLETS[2].address)), "pool": pool_state(bc)})
    # the candidate's timestamp is at least tip + 1, whatever the clock says
    for dt in (-100, -1, 0, 1, 30):
        CLOCK[0] = float(bc.last_block.timestamp + dt)
        ops.append({"op": "template", "miner": WALLETS[2].address, "now": CLOCK[0], "cand": cand_dict(bc.create_candidate(WALLETS[2].address)), "pool": pool_state(bc)})
    scenarios.append({"base_height": 95, "seed": 4, "start_now": T, "ops": ops,
                      "cfg": {"max_mempool": C.MAX_MEMPOOL_SIZE, "max_pending_per_sender": C.MAX_PENDING_PER_SENDER, "action_fail_limit": C.ACTION_FAIL_LIMIT}})
    # exact boundaries: action throttle window (60 s) and the eviction threshold (fee == threshold survives)
    saved = (C.MAX_MEMPOOL_SIZE, C.ACTION_FAIL_LIMIT)
    try:
        C.ACTION_FAIL_LIMIT = 2
        bc = build_chain(120); bc_ref[0] = bc
        w = WALLETS[0]; T = float(bc.last_block.timestamp + 30); ops = []
        for dt in (0, 0, 59, 59.5, 60, 60, 61):
            CLOCK[0] = T + dt
            tx = mk(w, ZERO, 0, 100_000, bc.next_nonce(w.address), int(CLOCK[0]), memo=json.dumps({"validator": WALLETS[3].address, "amount": 7}), ttype="stake")
            ops.append({"op": "tx", "variant": "throttle_edge", "tx": tx.to_dict(), "now": CLOCK[0], "res": classify(*bc.add_transaction(tx)), "pool": pool_state(bc)})
        scenarios.append({"base_height": 120, "seed": 1, "start_now": T, "ops": ops, "cfg": {"max_mempool": C.MAX_MEMPOOL_SIZE, "max_pending_per_sender": C.MAX_PENDING_PER_SENDER, "action_fail_limit": 2}})
        C.ACTION_FAIL_LIMIT = saved[1]
        # a full pool (10): a newcomer takes the place of the lowest fee rate among the LAST queued transaction of each
        # other sender if it pays a higher rate, else "Mempool full (min fee rate ...)"; replace-by-fee still works when full
        C.MAX_MEMPOOL_SIZE = 10
        bc = build_chain(95); bc_ref[0] = bc
        rich = sorted([x for x in WALLETS if bc.get_balance(x.address) > 10 ** 9], key=lambda x: x.address)
        T = float(bc.last_block.timestamp + 30); CLOCK[0] = T; ops = []
        first = {}
        fill = [9000, 7000, 12000, 6000, 9000, 15000, 8000, 6000, 11000, 7000]
        for k, fee in enumerate(fill):
            w = rich[k % len(rich)]
            n = bc.next_nonce(w.address)
            first.setdefault(w.address, n)
            tx = mk(w, OTHER.address, 20_000, fee, n, int(T))
            ops.append({"op": "tx", "variant": "full_fill", "tx": tx.to_dict(), "now": T, "res": classify(*bc.add_transaction(tx)), "pool": pool_state(bc)})
        probes = [(rich[0], 1000), (rich[-1], 6000), (rich[1 % len(rich)], 50_000), (rich[0], 7001), (rich[-1], 30_000), (rich[0], 6500)]
        for w, fee in probes:
            tx = mk(w, OTHER.address, 20_000, fee, bc.next_nonce(w.address), int(T))
            ops.append({"op": "tx", "variant": "full_probe", "tx": tx.to_dict(), "now": T, "res": classify(*bc.add_transaction(tx)), "pool": pool_state(bc)})
        again = Transaction.from_dict(ops[-1]["tx"])   # the very same transaction sent twice (a client timeout)
        ops.append({"op": "tx", "variant": "full_dup", "tx": again.to_dict(), "now": T, "res": classify(*bc.add_transaction(again)), "pool": pool_state(bc)})
        bad = mk(rich[1 % len(rich)], OTHER.address, 10 ** 18, 90_000, bc.next_nonce(rich[1 % len(rich)].address), int(T))
        ops.append({"op": "tx", "variant": "full_broke", "tx": bad.to_dict(), "now": T, "res": classify(*bc.add_transaction(bad)), "pool": pool_state(bc)})
        w = rich[0]                      # replace-by-fee of that sender's first queued transaction, in the full pool
        tx = mk(w, OTHER.address, 20_000, 40_000, first[w.address], int(T))
        ops.append({"op": "tx", "variant": "full_rbf", "tx": tx.to_dict(), "now": T, "res": classify(*bc.add_transaction(tx)), "pool": pool_state(bc)})
        ops.append({"op": "template", "miner": rich[0].address, "now": T, "cand": cand_dict(bc.create_candidate(rich[0].address)), "pool": pool_state(bc)})
        scenarios.append({"base_height": 95, "seed": 2, "start_now": T, "ops": ops, "cfg": {"max_mempool": 10, "max_pending_per_sender": C.MAX_PENDING_PER_SENDER, "action_fail_limit": C.ACTION_FAIL_LIMIT}})
    finally:
        C.MAX_MEMPOOL_SIZE, C.ACTION_FAIL_LIMIT = saved
    data = {"spec": "Python Blockchain is the oracle (see tools/gen_pool_vectors.py)", "params": G.params(),
            "pool_config": {"max_mempool": C.MAX_MEMPOOL_SIZE, "max_pending_per_sender": C.MAX_PENDING_PER_SENDER,
                            "action_fail_limit": C.ACTION_FAIL_LIMIT},
            "scenarios": scenarios}
    text = json.dumps(data, separators=(",", ":"))
    open(OUT, "w").write(text)
    vec = os.path.join(ROOT, "artcoin-rs", "vectors", "pool_vectors.json")
    if os.path.isdir(os.path.dirname(vec)): open(vec, "w").write(text)
    import collections
    kinds = collections.Counter((o["op"], (o.get("res") or {"ok": o["results"][-1]["ok"] if "results" in o else None})["ok"]) for s in scenarios for o in s["ops"])
    print("wrote", OUT, f"({len(text)//1024} KiB):", len(scenarios), "scenarios;", dict(kinds))


if __name__ == "__main__":
    main()
