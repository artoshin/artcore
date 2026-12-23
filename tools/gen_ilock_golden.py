"""Writes docs/golden_chain_ilock.json: a PoW-mined chain with two registered validators where both kinds of InstantLock
slashing evidence (rules v12, docs/31-instant-lock.md section 6) are accepted, plus INVALID blocks carrying broken evidence
that the Python node rejects (each for the rule it is named after). The Rust core must accept every block, reject every
invalid one and reproduce the state hash after every block.

  v1 signs two ilocks for one (sender, nonce)                         -> kind "ilock", slashed in block ILOCK_BLOCK
  v2 locks a payment, then attests a descendant of a block that holds
  another transaction of that sender with that nonce                  -> kind "ilock_attest", slashed in block ATTEST_BLOCK

--proof writes docs/golden_chain_ilock_proof.json instead: rules v13 (ILOCK_PROOF_HEIGHT), three validators, "ilock_attest"
evidence that must carry the other validators' ilocks showing the lock formed (> 2/3 of the lock weight at the promise's
height), and the evidence without them, with too little weight, a validator twice or a forged ilock refused.

Usage: python3 tools/gen_ilock_golden.py [--proof]
"""
import copy
import hashlib
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.instantlock import sign_ilock
from artcoin.core.models import merkle_root
from artcoin.core.state_hash import state_hash, state_view
from artcoin.validator import registry as registry_mod
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import mine, params as base_params, transfer, ACTION_FEE

ZERO = "0" * 64
ART = 10 ** 8
ACTIVATION = 50
CONFLICT_BLOCK = 52       # holds the payer's transaction that contradicts v2's lock
ILOCK_BLOCK = 56          # v1 slashed (two ilocks)
ATTEST_BLOCK = 58         # v2 slashed (ilock + attestation of a descendant of the conflicting block)


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"ilock-golden-" + name.encode()).digest()[:16])


def build():
    C.ILOCK_PROOF_HEIGHT = 10 ** 18          # this vector: the rules v12 evidence (no "lock"; the key stays out of its params)
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.VALIDATOR_PHASE_START = 5
    C.VALIDATOR_STAKE_MIN = 100 * ART
    C.EPOCH_BLOCKS = 12
    C.ARTNAMES_ACTIVATION_HEIGHT = 1
    C.ARTNFT_TRANSFER_HEIGHT = 1
    C.ILOCK_ACTIVATION_HEIGHT = ACTIVATION
    registry_mod.MIN_ACTIVE_BLOCKS = 5
    bc = Blockchain(testnet=True)
    v1, v2, payer, reporter, shop, thief = (wallet(n) for n in ("v1", "v2", "payer", "reporter", "shop", "thief"))
    cid = bc.chain_id
    prm = base_params() | {"ILOCK_ACTIVATION_HEIGHT": ACTIVATION}
    prm.pop("ILOCK_PROOF_HEIGHT", None)
    prm.pop("ILOCK_PROOF_MAX_SIGS", None)
    out = {"stage": "ilock", "params": prm,
           "testnet": True, "chain_id": cid, "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    nonce = {w.address: 0 for w in (v1, v2, payer, reporter)}

    def tx(w, to, amount, ts, memo="", ttype="transfer", fee=ACTION_FEE, n=None):
        if n is None:
            nonce[w.address] += 1
            n = nonce[w.address]
        return transfer(w, to, amount, fee, n, ts - 5, cid, memo, ttype)

    def j(o):
        return json.dumps(o, separators=(",", ":"), sort_keys=True)

    def ilock_ev(validator, a, b, **over):
        d = {"kind": "ilock", "validator": validator.address, "pk": validator.public_key_hex, "from": a["from"],
             "nonce": a["nonce"], "a": {"height": a["height"], "tx": a["tx"], "sig": a["sig"]},
             "b": {"height": b["height"], "tx": b["tx"], "sig": b["sig"]}}
        d.update(over)
        return j(d)

    def attest_ev(validator, il, att_h, att_hash, att_signer=None, **over):
        att = (att_signer or validator).create_attestation(cid, att_h, att_hash)
        d = {"kind": "ilock_attest", "validator": validator.address, "pk": validator.public_key_hex,
             "ilock": {"height": il["height"], "from": il["from"], "nonce": il["nonce"], "tx": il["tx"], "sig": il["sig"]},
             "attest": {"height": att_h, "hash": att_hash, "sig": att.signature}}
        d.update(over)
        return j(d)

    ts = 1_700_000_000
    pay = steal = None
    v2_lock = None
    for i in range(1, 61):
        ts += 30
        bc.pending_tx = []
        miner = v1 if i <= 24 else v2
        if i == 25:                                       # v1 registers (mined 24 ArtNFTs)
            ids = sorted(k for k, n in bc.nfts.items() if n.owner == v1.address)[:20]
            bc.pending_tx.append(tx(v1, ZERO, C.VALIDATOR_BURN, ts, j({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
            bc.pending_tx.append(tx(v1, payer.address, 50 * ART, ts))
            bc.pending_tx.append(tx(v1, reporter.address, 5 * ART, ts))
            bc.pending_tx.append(tx(v1, v2.address, 200 * ART, ts))
        if i == 49:                                       # v2 registers (mined blocks 25..48)
            ids = sorted(k for k, n in bc.nfts.items() if n.owner == v2.address)[:20]
            bc.pending_tx.append(tx(v2, ZERO, C.VALIDATOR_BURN, ts, j({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
        if i == CONFLICT_BLOCK:
            # v2 had promised (at height 51) that the payer's nonce 1 pays the shop; the block holds a payment to the thief
            pay = transfer(payer, shop.address, ART, ACTION_FEE, 1, ts - 5, cid)
            steal = transfer(payer, thief.address, ART, ACTION_FEE, 1, ts - 5, cid)
            nonce[payer.address] = 1
            v2_lock = sign_ilock(v2, cid, CONFLICT_BLOCK - 1, payer.address, 1, pay.tx_hash())
            bc.pending_tx.append(steal)
        cand = bc.create_candidate(miner.address)
        cand.timestamp = ts
        cand.transactions[0].timestamp = ts
        cand.difficulty = bc.required_difficulty(ts)
        extra, bad = None, {}
        if i == 45:
            # before the activation height: even good evidence is refused
            a = sign_ilock(v1, cid, 44, payer.address, 5, "a" * 64)
            b = sign_ilock(v1, cid, 44, payer.address, 5, "b" * 64)
            bad = {"ilock_before_activation": ilock_ev(v1, a, b)}
        if i == ILOCK_BLOCK:
            a = sign_ilock(v1, cid, 55, payer.address, 2, "a" * 64)
            b = sign_ilock(v1, cid, 55, payer.address, 2, "b" * 64)
            forged = sign_ilock(reporter, cid, 55, payer.address, 2, "b" * 64)
            other = [sign_ilock(v1, "ffffffffffffmain", 55, payer.address, 2, x * 64) for x in "ab"]
            bad = {"ilock_same_tx": ilock_ev(v1, a, a),
                   "ilock_bad_signature": ilock_ev(v1, a, dict(b, sig=forged["sig"])),
                   "ilock_other_chain_signatures": ilock_ev(v1, *other),
                   "ilock_not_a_validator": ilock_ev(reporter, *[sign_ilock(reporter, cid, 55, payer.address, 2, x * 64)
                                                                 for x in "ab"]),
                   "ilock_bad_sender": ilock_ev(v1, a, b, **{"from": "ART1-not-alnum"}),
                   "ilock_unknown_kind": ilock_ev(v1, a, b, kind="ilock2"),
                   "ilock_extra_key": ilock_ev(v1, a, b, extra=1)}
            extra = ilock_ev(v1, a, b)
        if i == ATTEST_BLOCK:
            child = bc.chain[CONFLICT_BLOCK + 1]
            late = sign_ilock(v2, cid, CONFLICT_BLOCK + 1, payer.address, 1, pay.tx_hash())   # promised after the block
            bad = {"ilock_attest_block_not_in_chain": attest_ev(v2, v2_lock, child.index, "ab" * 32),
                   "ilock_attest_before_the_conflict": attest_ev(v2, v2_lock, CONFLICT_BLOCK - 1, bc.chain[CONFLICT_BLOCK - 1].hash),
                   "ilock_attest_lock_after_the_conflict": attest_ev(v2, late, child.index, child.hash),
                   "ilock_attest_same_tx_as_mined": attest_ev(v2, sign_ilock(v2, cid, CONFLICT_BLOCK - 1, payer.address, 1,
                                                                            steal.tx_hash()), child.index, child.hash),
                   "ilock_attest_bad_attest_signature": attest_ev(v2, v2_lock, child.index, child.hash, att_signer=reporter),
                   "ilock_attest_already_slashed_v1": attest_ev(v1, sign_ilock(v1, cid, 51, payer.address, 1, pay.tx_hash()),
                                                                 child.index, child.hash)}
            extra = attest_ev(v2, v2_lock, child.index, child.hash)
        if bad:
            before = state_hash(bc)
            for name, memo in bad.items():
                v = copy.deepcopy(cand)
                v.transactions.append(tx(reporter, ZERO, 0, ts, memo, "validator_slash", n=nonce[reporter.address] + 1))
                v.merkle_root = merkle_root([t.tx_hash() for t in v.transactions])
                mine(v)
                ok, msg = bc.submit_block(copy.deepcopy(v))
                assert not ok, f"python accepted {name}"
                assert state_hash(bc) == before
                out["rejects"].append({"before_block": i, "name": name, "now": v.timestamp, "block": v.to_dict(), "py_error": msg})
        if extra is not None:
            cand.transactions.append(tx(reporter, ZERO, 0, ts, extra, "validator_slash"))
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
    assert bc.registry.validators[v1.address].slash_count == 1 and bc.registry.validators[v2.address].slash_count == 1
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    path = os.path.join(ROOT, "docs", "golden_chain_ilock.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    print("wrote", path, len(out["blocks"]), "blocks,", len(out["rejects"]), "invalid variants:",
          ", ".join(f"{r['name']} ({r['py_error'][:40]})" for r in out["rejects"]))


P_ACT, P_CONFLICT, P_ILOCK, P_ATTEST, P_END = 80, 82, 84, 86, 88


def build_proof():
    """Rules v13: three validators lock a payment; the block that mines another transaction for its nonce makes the
    promise slashable for whoever attests it, but only with the lock proof."""
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.VALIDATOR_PHASE_START = 5
    C.VALIDATOR_STAKE_MIN = 100 * ART
    C.EPOCH_BLOCKS = 12
    C.ARTNAMES_ACTIVATION_HEIGHT = 1
    C.ARTNFT_TRANSFER_HEIGHT = 1
    C.ILOCK_ACTIVATION_HEIGHT = P_ACT
    C.ILOCK_PROOF_HEIGHT = P_ACT
    C.CHAINLOCK_MIN_VALIDATORS = 3
    registry_mod.MIN_ACTIVE_BLOCKS = 5
    bc = Blockchain(testnet=True)
    v1, v2, v3, payer, reporter, shop, thief = (wallet(n) for n in ("v1", "v2", "v3", "payer", "reporter", "shop", "thief"))
    cid = bc.chain_id
    out = {"stage": "ilock_proof", "params": base_params() | {"ILOCK_ACTIVATION_HEIGHT": P_ACT, "ILOCK_PROOF_HEIGHT": P_ACT,
                                                              "CHAINLOCK_MIN_VALIDATORS": 3},
           "testnet": True, "chain_id": cid, "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    nonce = {w.address: 0 for w in (v1, v2, v3, payer, reporter)}

    def tx(w, to, amount, ts, memo="", ttype="transfer", fee=ACTION_FEE, n=None):
        if n is None:
            nonce[w.address] += 1
            n = nonce[w.address]
        return transfer(w, to, amount, fee, n, ts - 5, cid, memo, ttype)

    def j(o):
        return json.dumps(o, separators=(",", ":"), sort_keys=True)

    def attest_ev(validator, il, att_h, att_hash, lock, **over):
        att = validator.create_attestation(cid, att_h, att_hash)
        d = {"kind": "ilock_attest", "validator": validator.address, "pk": validator.public_key_hex,
             "ilock": {"height": il["height"], "from": il["from"], "nonce": il["nonce"], "tx": il["tx"], "sig": il["sig"]},
             "attest": {"height": att_h, "hash": att_hash, "sig": att.signature}}
        if lock is not None:
            d["lock"] = [{"validator": m["validator"], "pk": m["pk"], "height": m["height"], "sig": m["sig"]} for m in lock]
        d.update(over)
        return j(d)

    ts = 1_700_000_000
    pay = steal = None
    locks = {}
    for i in range(1, P_END + 1):
        ts += 30
        bc.pending_tx = []
        miner = v1 if i <= 24 else v2 if i <= 48 else v3
        if i == 25:
            ids = sorted(k for k, n in bc.nfts.items() if n.owner == v1.address)[:20]
            bc.pending_tx.append(tx(v1, ZERO, C.VALIDATOR_BURN, ts, j({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
            bc.pending_tx.append(tx(v1, payer.address, 50 * ART, ts))
            bc.pending_tx.append(tx(v1, reporter.address, 5 * ART, ts))
            bc.pending_tx.append(tx(v1, v2.address, 200 * ART, ts))
            bc.pending_tx.append(tx(v1, v3.address, 200 * ART, ts))
        if i == 49:
            ids = sorted(k for k, n in bc.nfts.items() if n.owner == v2.address)[:20]
            bc.pending_tx.append(tx(v2, ZERO, C.VALIDATOR_BURN, ts, j({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
        if i == 73:
            ids = sorted(k for k, n in bc.nfts.items() if n.owner == v3.address)[:20]
            bc.pending_tx.append(tx(v3, ZERO, C.VALIDATOR_BURN, ts, j({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
        if i == P_CONFLICT:
            pay = transfer(payer, shop.address, ART, ACTION_FEE, 1, ts - 5, cid)
            steal = transfer(payer, thief.address, ART, ACTION_FEE, 1, ts - 5, cid)
            nonce[payer.address] = 1
            ws = bc.lock_weights()
            assert len(ws) == 3, ws                       # all three validators are in the lock set
            locks = {v.address: sign_ilock(v, cid, P_CONFLICT - 1, payer.address, 1, pay.tx_hash()) for v in (v1, v2, v3)}
            bc.pending_tx.append(steal)
        cand = bc.create_candidate(miner.address)
        cand.timestamp = ts
        cand.transactions[0].timestamp = ts
        cand.difficulty = bc.required_difficulty(ts)
        extra, bad = None, {}
        if i == P_ILOCK:                                  # kind "ilock" is unchanged by rules v13
            a = sign_ilock(v1, cid, P_ILOCK - 1, payer.address, 2, "a" * 64)
            b = sign_ilock(v1, cid, P_ILOCK - 1, payer.address, 2, "b" * 64)
            extra = j({"kind": "ilock", "validator": v1.address, "pk": v1.public_key_hex, "from": payer.address, "nonce": 2,
                       "a": {"height": a["height"], "tx": a["tx"], "sig": a["sig"]},
                       "b": {"height": b["height"], "tx": b["tx"], "sig": b["sig"]}})
        if i == P_ATTEST:
            child = bc.chain[P_CONFLICT + 1]
            il = locks[v2.address]
            others = [locks[v1.address], locks[v3.address]]
            ws = bc.lock_weights_at(il["height"])
            assert 3 * (ws[v2.address] + ws[v3.address]) <= 2 * sum(ws.values())
            forged = dict(locks[v3.address], sig=locks[v1.address]["sig"])
            bad = {"ilock_attest_without_lock": attest_ev(v2, il, child.index, child.hash, None),
                   "ilock_attest_empty_lock": attest_ev(v2, il, child.index, child.hash, []),
                   "ilock_attest_lock_too_light": attest_ev(v2, il, child.index, child.hash, [locks[v3.address]]),
                   "ilock_attest_lock_twice": attest_ev(v2, il, child.index, child.hash, [locks[v3.address]] * 2),
                   "ilock_attest_lock_names_the_accused": attest_ev(v2, il, child.index, child.hash, [il, locks[v3.address]]),
                   "ilock_attest_lock_forged": attest_ev(v2, il, child.index, child.hash, [locks[v1.address], forged]),
                   "ilock_attest_lock_other_tx": attest_ev(v2, il, child.index, child.hash,
                                                           [sign_ilock(v1, cid, P_CONFLICT - 1, payer.address, 1, steal.tx_hash()),
                                                            locks[v3.address]]),
                   }
            shape = json.loads(attest_ev(v2, il, child.index, child.hash, others))
            shape["lock"][0]["extra"] = 1                 # a lock entry with a key too many
            bad["ilock_attest_lock_bad_shape"] = j(shape)
            extra = attest_ev(v2, il, child.index, child.hash, others)
        if bad:
            before = state_hash(bc)
            for name, memo in bad.items():
                v = copy.deepcopy(cand)
                v.transactions.append(tx(reporter, ZERO, 0, ts, memo, "validator_slash", n=nonce[reporter.address] + 1))
                v.merkle_root = merkle_root([t.tx_hash() for t in v.transactions])
                mine(v)
                ok, msg = bc.submit_block(copy.deepcopy(v))
                assert not ok, f"python accepted {name}"
                assert state_hash(bc) == before
                out["rejects"].append({"before_block": i, "name": name, "now": v.timestamp, "block": v.to_dict(), "py_error": msg})
        if extra is not None:
            cand.transactions.append(tx(reporter, ZERO, 0, ts, extra, "validator_slash"))
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
    assert bc.registry.validators[v1.address].slash_count == 1 and bc.registry.validators[v2.address].slash_count == 1
    assert bc.registry.validators[v3.address].slash_count == 0
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    path = os.path.join(ROOT, "docs", "golden_chain_ilock_proof.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    print("wrote", path, len(out["blocks"]), "blocks,", len(out["rejects"]), "invalid variants:",
          ", ".join(f"{r['name']} ({r['py_error'][:50]})" for r in out["rejects"]))


V_H, V_END = 107, 112                # rules v17 from block V_H on


def build_v17():
    """Rules v17: four validators, one of them holding most of the stake. The same three signatures without the large one are
    exactly 2/3 of the weight before RULES_V17_HEIGHT (no lock) and 70 % from it on (a lock): evidence for a promise made
    before that height is refused, the same evidence for a promise made at it is accepted."""
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.VALIDATOR_PHASE_START = 5
    C.VALIDATOR_STAKE_MIN = 100 * ART
    C.EPOCH_BLOCKS = 12
    C.ARTNAMES_ACTIVATION_HEIGHT = 1
    C.ARTNFT_TRANSFER_HEIGHT = 1
    C.ILOCK_ACTIVATION_HEIGHT = C.ILOCK_PROOF_HEIGHT = 100
    C.CHAINLOCK_MIN_VALIDATORS = 4
    C.RULES_V17_HEIGHT = V_H
    registry_mod.MIN_ACTIVE_BLOCKS = 5
    bc = Blockchain(testnet=True)
    vs = [wallet(f"v{k}") for k in (1, 2, 3, 4)]
    v1, v2, v3, v4 = vs
    payer, reporter, shop, thief = (wallet(n) for n in ("payer", "reporter", "shop", "thief"))
    cid = bc.chain_id
    out = {"stage": "ilock_v17", "params": base_params() | {"ILOCK_ACTIVATION_HEIGHT": 100, "ILOCK_PROOF_HEIGHT": 100,
                                                            "CHAINLOCK_MIN_VALIDATORS": 4, "RULES_V17_HEIGHT": V_H},
           "testnet": True, "chain_id": cid, "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    nonce = {w.address: 0 for w in vs + [reporter]}

    def tx(w, to, amount, ts, memo="", ttype="transfer", n=None):
        if n is None:
            nonce[w.address] += 1
            n = nonce[w.address]
        return transfer(w, to, amount, ACTION_FEE, n, ts - 5, cid, memo, ttype)

    def j(o):
        return json.dumps(o, separators=(",", ":"), sort_keys=True)

    def evidence(validator, il, child, lock):
        att = validator.create_attestation(cid, child.index, child.hash)
        return j({"kind": "ilock_attest", "validator": validator.address, "pk": validator.public_key_hex,
                  "ilock": {k: il[k] for k in ("height", "from", "nonce", "tx", "sig")},
                  "attest": {"height": child.index, "hash": child.hash, "sig": att.signature},
                  "lock": [{k: m[k] for k in ("validator", "pk", "height", "sig")} for m in lock]})

    ts, locks = 1_700_000_000, {}
    for i in range(1, V_END + 1):
        ts += 30
        bc.pending_tx = []
        miner = vs[min((i - 1) // 24, 3)]
        for k, v in enumerate(vs):
            if i == 25 + 24 * k:
                ids = sorted(q for q, n in bc.nfts.items() if n.owner == v.address)[:20]
                bc.pending_tx.append(tx(v, ZERO, C.VALIDATOR_BURN, ts, j({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
        if i == 26:
            bc.pending_tx += [tx(v1, payer.address, 50 * ART, ts), tx(v1, reporter.address, 5 * ART, ts)]
            bc.pending_tx += [tx(v1, v.address, 100 * ART, ts) for v in (v2, v3, v4)]
        if i == 40:
            bc.pending_tx.append(tx(v1, ZERO, 0, ts, j({"validator": v1.address, "amount": 600 * ART}), "stake"))
        if i in (V_H - 1, V_H + 1):                       # the promises are signed at the tip: V_H - 2 and V_H
            n = 1 if i < V_H else 2
            pay = transfer(payer, shop.address, ART, ACTION_FEE, n, ts - 5, cid)
            locks[n] = {v.address: sign_ilock(v, cid, i - 1, payer.address, n, pay.tx_hash()) for v in vs}
            ws = bc.lock_weights()
            small, total = sum(ws[v.address] for v in (v2, v3, v4)), sum(ws.values())
            assert len(ws) == 4 and (3 * small > 2 * total) == (n == 2), (i, ws)
            bc.pending_tx.append(transfer(payer, thief.address, ART, ACTION_FEE, n, ts - 5, cid))
        cand = bc.create_candidate(miner.address)
        cand.timestamp = cand.transactions[0].timestamp = ts
        cand.difficulty = bc.required_difficulty(ts)
        if i == V_H + 4:
            old, new = bc.chain[V_H], bc.chain[V_H + 2]
            a, b = locks[1], locks[2]
            for name, memo in {
                "v17_evidence_for_a_promise_before_the_height": evidence(v2, a[v2.address], old, [a[v3.address], a[v4.address]]),
                "v17_evidence_two_of_four": evidence(v2, b[v2.address], new, [b[v1.address]]),
                "v17_evidence_without_the_large_one_too_light": evidence(v2, b[v2.address], new, [b[v3.address]]),
            }.items():
                x = copy.deepcopy(cand)
                x.transactions.append(tx(reporter, ZERO, 0, ts, memo, "validator_slash", n=nonce[reporter.address] + 1))
                x.merkle_root = merkle_root([t.tx_hash() for t in x.transactions])
                mine(x)
                before = state_hash(bc)
                ok, msg = bc.submit_block(copy.deepcopy(x))
                assert not ok and state_hash(bc) == before, f"python accepted {name}"
                out["rejects"].append({"before_block": i, "name": name, "now": x.timestamp, "block": x.to_dict(), "py_error": msg})
            cand.transactions.append(tx(reporter, ZERO, 0, ts, evidence(v2, b[v2.address], new, [b[v3.address], b[v4.address]]),
                                        "validator_slash"))
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
    assert [bc.registry.validators[v.address].slash_count for v in vs] == [0, 1, 0, 0]
    out["final_state_hash"], out["final_state_view"] = state_hash(bc), state_view(bc)
    path = os.path.join(ROOT, "docs", "golden_chain_ilock_v17.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    print("wrote", path, len(out["blocks"]), "blocks,", [(r["name"], r["py_error"][:60]) for r in out["rejects"]])


if __name__ == "__main__":
    build_v17() if "--v17" in sys.argv else build_proof() if "--proof" in sys.argv else build()
