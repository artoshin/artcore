"""Writes docs/consensus_vectors.json (and artcoin-rs/vectors/*.json): reference vectors for
everything the Rust core implements beyond PoAW scores. Any other implementation must
reproduce EVERY value. Deterministic (fixed seeds).

Usage: python3 tools/gen_consensus_vectors.py
"""
import hashlib, json, os, random, shutil, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from types import SimpleNamespace

from coincurve import PrivateKey
from artcoin.core import constants as C, difficulty as D, security as S
from artcoin.core.models import Block, Transaction, merkle_root
from artcoin.core.utxo import UTXOSet
from artcoin.core.fixed import from_sat, to_sat
from artcoin.validator.registry import ValidatorInfo, ValidatorRegistry

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
HEX = "0123456789abcdef"
hx = lambda n: format(n, "x")


def der(r, s):
    def enc(x):
        b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
        return b"\x02" + bytes([len(b) + (b[0] >> 7)]) + (b"\x00" if b[0] & 0x80 else b"") + b
    body = enc(r) + enc(s)
    return b"\x30" + bytes([len(body)]) + body


def parse(d):
    rl = d[3]
    r = int.from_bytes(d[4:4 + rl], "big")
    i = 4 + rl
    return r, int.from_bytes(d[i + 2:i + 2 + d[i + 1]], "big")


def rtx(rnd, **kw):
    words = ["", "a", "memo", "é", "😀", 'q"uote', "back\\slash", "tab\t", "nl\n", "\u2028", "\x7f", "x" * 20]
    d = dict(sender="ART1" + "".join(rnd.choice(HEX) for _ in range(72)),
             recipient="ART1" + "".join(rnd.choice(HEX) for _ in range(72)),
             amount=rnd.randrange(0, 10**12), fee=rnd.randrange(0, 10**6), nonce=rnd.randrange(1, 10**6),
             timestamp=rnd.randrange(1_600_000_000, 1_900_000_000), tx_type=rnd.choice(["transfer", "stake", "claim", "nft_merge"]),
             memo=rnd.choice(words) + rnd.choice(words), chain_id=rnd.choice(["", "1ca3d6ff2f35main", "é-chain"]))
    d.update(kw)
    return d


def build():
    rnd = random.Random(20260301)
    out = {"spec": "docs/16-rust-core.md. Integers are JSON numbers unless named *_hex (big values)."}

    out["tx_cases"] = []
    for _ in range(300):
        d = rtx(rnd)
        t = Transaction(**d)
        out["tx_cases"].append({"tx": d, "payload": t.signing_payload().decode(), "hash": t.tx_hash(),
                                "size": t.size_bytes()})

    out["merkle_cases"] = []
    for n in list(range(0, 12)) + [16, 17, 33]:
        hs = [hashlib.sha256(b"m%d-%d" % (n, i)).hexdigest() for i in range(n)]
        out["merkle_cases"].append({"hashes": hs, "root": merkle_root(hs)})

    out["block_hash_cases"] = []
    for _ in range(200):
        b = Block(rnd.randrange(0, 10**6), [], hashlib.sha256(bytes([rnd.randrange(256)])).hexdigest(),
                  rnd.randrange(0, 2**31), rnd.randrange(0, 2**40), rnd.choice(["ART1abc", "genesis", "é😀"]),
                  rnd.randrange(0, 2**32), hashlib.sha256(bytes([rnd.randrange(256)])).hexdigest())
        out["block_hash_cases"].append({"index": b.index, "previous_hash": b.previous_hash, "timestamp": b.timestamp,
                                        "nonce": b.nonce, "miner": b.miner, "difficulty": b.difficulty,
                                        "merkle_root": b.merkle_root, "hash": b.compute_hash()})

    out["compact_cases"] = []
    for _ in range(300):
        t = rnd.getrandbits(rnd.randrange(1, 256)) or 1
        c = D.target_to_compact(t)
        out["compact_cases"].append({"target_hex": hx(t), "compact": c, "back_hex": hx(D.compact_to_target(c)),
                                     "work_hex": hx(D.block_work(c))})
    mx = D.max_target()
    out["scale_cases"] = []
    for _ in range(300):
        t = rnd.getrandbits(rnd.randrange(1, 255)) or 1
        e = rnd.choice([rnd.randrange(-2**22, 2**22), rnd.randrange(-2**26, 2**26), 0, -65536, 65535])
        out["scale_cases"].append({"target_hex": hx(t), "exp": e, "max_hex": hx(mx), "out_hex": hx(D.scale_target(t, e, mx))})
    out["bits_to_target"] = [{"bits": b, "target_hex": hx(D.bits_to_target(b))} for b in range(1, 64)]
    out["asert_cases"], out["stall_cases"] = [], []
    for _ in range(300):
        anchor = D.bits_to_target(rnd.randrange(1, 40))
        at, ph, pt = rnd.randrange(0, 10**9), rnd.randrange(1, 10**6), rnd.randrange(0, 10**9)
        out["asert_cases"].append({"anchor_hex": hx(anchor), "anchor_time": at, "prev_height": ph, "prev_time": pt,
                                   "out_hex": hx(D.asert_target(anchor, at, ph, pt))})
        base, gap = D.bits_to_target(rnd.randrange(1, 40)), rnd.randrange(-10**5, 10**6)
        out["stall_cases"].append({"base_hex": hx(base), "gap": gap, "out_hex": hx(D.stall_eased_target(base, gap))})
    from artcoin.core.nft import MERGE_RULES, MERGE_FEE, RARITY_BOOST, RARITY_ORDER
    out["nft_tables"] = {"order": RARITY_ORDER,
                         "boost": RARITY_BOOST,
                         "needed": {r: MERGE_RULES.get(r, 0) for r in RARITY_ORDER},
                         "fee": {r: MERGE_FEE.get(r, 0) for r in RARITY_ORDER}}
    out["params"] = {"block_time": int(C.BLOCK_TIME), "halflife": int(C.ASERT_HALFLIFE),
                     "stall_threshold": int(C.STALL_THRESHOLD), "stall_step": int(C.STALL_STEP),
                     "min_bits": int(C.MIN_DIFFICULTY_BITS)}

    out["address_cases"] = []
    for _ in range(100):
        pk = rnd.randbytes(96).hex()               # a spend key: ECDSA public key + rescue commitment
        out["address_cases"].append({"pubkey": pk, "address": S.derive_address(pk)})

    # the rescue key (core/rescue.py): commitment from (entropy, account), and LM-OTS signatures with a fixed randomizer
    from artcoin.core import rescue as R
    out["rescue_cases"] = []
    for i in range(12):
        ent = rnd.randbytes(16 if i % 3 else 32)
        acct = [0, 1, 7, 2 ** 32 - 1][i % 4]
        m = R.master_secret(ent, acct)
        pub = R.public_key(m)
        msg = rnd.randbytes(rnd.randint(0, 80))
        sig = R.sign(m, msg, randomizer=rnd.randbytes(32))
        out["rescue_cases"].append({"entropy": ent.hex(), "account": acct, "public_key": pub.hex(),
                                    "commitment": R.commitment(ent, acct).hex(), "message": msg.hex(), "signature": sig.hex()})

    out["signature_cases"] = []
    for _ in range(40):
        sk = PrivateKey(rnd.randbytes(32))
        pub = sk.public_key.format(compressed=False)[1:].hex()
        msg = hashlib.sha256(rnd.randbytes(8)).hexdigest()
        d = sk.sign(msg.encode())
        r, s = parse(d)
        variants = [d.hex(), der(r, N - s).hex(), (r.to_bytes(32, "big") + s.to_bytes(32, "big")).hex(),
                    (r.to_bytes(32, "big") + (N - s).to_bytes(32, "big")).hex(), d.hex()[:-2], "", "30" * 30]
        for sig in variants:
            for m in (msg, msg + "x"):
                ok, why = S.verify_signature(pub, sig, m)
                out["signature_cases"].append({"pub": pub, "sig": sig, "msg": m, "ok": ok, "why": why})
        spaced = " ".join(pub[i:i + 2] for i in range(0, 128, 2))
        ok, why = S.verify_signature(spaced, d.hex(), msg)
        out["signature_cases"].append({"pub": spaced, "sig": d.hex(), "msg": msg, "ok": ok, "why": why})

    # UTXO replay: random blocks -> expected unspent set after every block
    owners = ["alice", "bob", "carol", "ART1" + "0" * 72]
    from artcoin.core import constants as _C
    _C.COINBASE_MATURITY = 4          # minted outputs are locked for 4 blocks: the random spends below exercise the rule hard
    out["maturity"] = 4
    py = UTXOSet()
    blocks, nonce = [], 0
    for height in range(1, 60):
        txs = [Transaction("0" * 64, rnd.choice(owners), rnd.randrange(0, 10**9), 0, height, height, tx_type="coinbase")]
        for _ in range(rnd.randrange(0, 6)):
            nonce += 1
            txs.append(Transaction(rnd.choice(owners), rnd.choice(owners + ["0" * 64]), rnd.randrange(0, 10**9),
                                   rnd.randrange(0, 10**6), nonce, nonce, tx_type=rnd.choice(["transfer", "stake", "claim"])))
        py.process_block(SimpleNamespace(index=height, transactions=txs))
        unspent = sorted([u.tx_hash, u.out_idx, u.owner, u.amount, u.block_idx] for u in py._utxos.values() if not u.spent)
        blocks.append({"index": height, "txs": [t.to_dict() for t in txs], "unspent": unspent,
                       "supply": py.total_supply(), "balances": {o: py.get_balance(o) for o in owners},
                       "immature": {o: py.immature(o, height + 1) for o in owners},
                       "spendable": {o: py.get_spendable(o, height + 1) for o in owners}})
    out["utxo_replay"] = blocks

    # registry payout
    out["pay_cases"] = []
    for _ in range(80):
        n = rnd.randrange(1, 6)
        vals = {f"v{i}": (rnd.randrange(1, 10**13), rnd.randrange(0, 500), rnd.randrange(0, 10**13),
                          rnd.randrange(0, 100_001), rnd.randrange(0, 5_001), rnd.randrange(0, 10**12)) for i in range(n)}
        dels = {}
        for a, v in vals.items():
            cuts = [rnd.randrange(0, v[0] // 4 + 1) for _ in range(rnd.randrange(0, 4))]
            if sum(cuts) <= v[0] and cuts:
                dels[a] = {f"s{i}": c for i, c in enumerate(cuts) if c > 0}
        rew0 = {"s0": rnd.randrange(0, 10**9)}
        only = rnd.choice([None, sorted(rnd.sample(sorted(vals), rnd.randrange(0, n + 1)))])
        reg = ValidatorRegistry()
        for a, (st_, bo, em, rp, cb, er) in vals.items():
            reg.validators[a] = ValidatorInfo(address=a, stake=from_sat(st_), nft_boost=bo, ema_bond=from_sat(em),
                                              reputation=rp / 1000, commission=cb / 10_000, total_earned=from_sat(er))
        for v, d in dels.items():
            for s, amt in d.items():
                reg.staker_balances[v][s] = from_sat(amt)
        for s, amt in rew0.items():
            reg.staker_rewards[s] = from_sat(amt)
        weights = {a: v.weight_int() for a, v in reg.validators.items()}
        tw = sum(weights.values()) or 1
        pool = rnd.randrange(0, 10**13)
        paid = reg._pay_int(pool, weights, tw, None if only is None else set(only))
        out["pay_cases"].append({
            "pool": pool, "validators": {a: list(v) for a, v in vals.items()}, "delegations": dels,
            "staker_rewards": rew0, "only": only, "weights": {a: str(w) for a, w in weights.items()},
            "total_w": str(tw), "paid": paid,
            "earned": {a: to_sat(v.total_earned) for a, v in reg.validators.items()},
            "rewards_after": {s: to_sat(x) for s, x in reg.staker_rewards.items()}})
    return out


if __name__ == "__main__":
    data = build()
    path = os.path.join(ROOT, "docs", "consensus_vectors.json")
    with open(path, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    dst = os.path.join(ROOT, "artcoin-rs", "vectors")
    os.makedirs(dst, exist_ok=True)
    shutil.copy(path, os.path.join(dst, "consensus_vectors.json"))
    for name in ("poaw_vectors.json", "tx_hash_vectors.json"):
        shutil.copy(os.path.join(ROOT, "docs", name), os.path.join(dst, name))
    print("wrote", path, os.path.getsize(path), "bytes")
