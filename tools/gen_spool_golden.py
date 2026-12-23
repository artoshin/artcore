"""Writes docs/golden_chain_spool.json: a PoW-mined chain with ONE real validator (it registers with burned / locked NFTs, attests, settles
epochs) and shielded staking pool activity: deposits at several prices, a late deposit, a transfer inside the pool, withdrawals (with a
relayer fee) while the reward stream is running, the reward part minted to the recipient, plus INVALID blocks that the Python node refuses
(wrong deposit amount, unknown validator, duplicate key, forged / redirected / replayed / badly ringed withdrawals ...). `state_hash` is
recorded after every accepted block (it covers the pool table, the epoch snapshots with their pools and the minted-output markers).
The Rust core must accept every block, refuse every invalid one, leave its state untouched by a refused block, and reproduce every hash.

Usage: python3 tools/gen_spool_golden.py   (signatures use fresh randomness: the file differs on every run)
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
from artcoin.core import shield, spool
from artcoin.core.assets import check_invariants
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction
from artcoin.core.state_hash import state_hash, state_view
from artcoin.validator import registry as registry_mod
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import ACTION_FEE, ZERO, mine, params, transfer

ART = 10 ** 8
K = 96


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"spool-golden-" + name.encode()).digest()[:16])


def build():
    C.INITIAL_DIFFICULTY = 4
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 1
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.VALIDATOR_PHASE_START = 5
    C.VALIDATOR_STAKE_MIN = 100 * ART
    C.EPOCH_BLOCKS = 12
    C.SPOOL_ACTIVATION_HEIGHT = 1
    C.FEATURE_GOVERNANCE = False       # this file tests the pools themselves; the governance switch has its own vectors (gen_gov_golden.py)
    # private staking custody cap (principal + rewards): cycle of 150 blocks -> 7,500 ART at the end of cycle 0; 20 bps of that = 15 ART (the deposits below stay far under it)
    C.HALVING_INTERVAL = 150
    C.SPOOL_CAP_BPS = 20
    C.RULES_V16_HEIGHT = 10 ** 18      # this vector: deposits active at once (before rules v16; gen_spool_queue_golden.py has the new ones)
    registry_mod.MIN_ACTIVE_BLOCKS = 5
    bc = Blockchain(testnet=True)
    w, u1, u2 = wallet("validator"), wallet("user1"), wallet("user2")
    V = w.address
    out = {"stage": "spool", "params": params(), "testnet": True, "chain_id": bc.chain_id, "genesis_hash": bc.chain[0].hash,
           "blocks": [], "rejects": []}
    nonce = {x.address: 0 for x in (w, u1, u2)}
    clock = {"ts": 1_700_000_000}
    notes = {}

    def next_nonce(x):
        nonce[x.address] = max(nonce[x.address], bc.account_nonces[x.address]) + 1
        return nonce[x.address]

    def act(x, ttype, payload, amount=0):
        return transfer(x, ZERO, amount, ACTION_FEE, next_nonce(x), clock["ts"] - 5, bc.chain_id,
                        json.dumps(payload, separators=(",", ":"), sort_keys=True), ttype)

    def pks(denom):
        t = bc.assets.t["spool"]
        return {i: t[f"n:{V}:{denom}:{i}"] for i in range(t.get(f"c:{V}:{denom}", 0))}

    def deposit(x, name, denom):
        notes[name] = dict(shield.new_note(denom), validator=V)
        return act(x, "spool_deposit", {"validator": V, "denom": denom, "pk": notes[name]["pk"]},
                   denom * spool.price(bc.assets, V))

    def withdraw(name, to, rfee=0, **kw):
        n = notes[name]
        return act(w, "spool_withdraw", spool.build_withdraw(n, V, pks(n["denom"]), bc.chain_id, to, rfee, w.address, **kw))

    def transfer_note(name, new_name, **kw):
        n = notes[name]
        notes[new_name] = dict(shield.new_note(n["denom"]), validator=V)
        return act(w, "spool_transfer", spool.build_transfer(n, V, pks(n["denom"]), bc.chain_id, notes[new_name]["pk"], w.address, **kw))

    def candidate(txs):
        bc.pending_tx = list(txs)
        cand = bc.create_candidate(V)
        cand.timestamp = clock["ts"]
        cand.transactions[0].timestamp = clock["ts"]
        cand.difficulty = bc.required_difficulty(clock["ts"])
        return cand

    def reject(i, name, bad, why):
        cand = candidate([])
        cand.transactions.append(bad)
        cand = mine(cand)
        before = state_hash(bc)
        ok, msg = bc.submit_block(copy.deepcopy(cand))
        assert not ok, f"python accepted invalid variant {name}"
        assert why in msg, f"{name}: expected {why!r} in {msg!r}"
        assert state_hash(bc) == before and check_invariants(bc.assets) == []
        out["rejects"].append({"before_block": i, "name": name, "now": cand.timestamp, "block": cand.to_dict(), "py_error": msg})
        for x in nonce:
            nonce[x] = bc.account_nonces[x]

    attested = set()
    fresh = [wallet(f"fresh{i}") for i in range(4)]
    for i in range(1, K + 1):
        clock["ts"] += 30
        txs = []
        bc.pending_tx = []
        if i == 23:                                                  # the validator registers (burns 10 NFTs, locks 10)
            ids = sorted(bc.nfts)[:20]
            txs.append(transfer(w, ZERO, C.VALIDATOR_BURN, ACTION_FEE, next_nonce(w), clock["ts"] - 5, bc.chain_id,
                                json.dumps({"burn": ids[:10], "lock": ids[10:]}), "validator_register"))
        info = bc.registry.validators.get(V)
        if info is not None:
            for h in range(max(i - 3, C.VALIDATOR_PHASE_START), i):      # it attests every block (uptime counts)
                if h in attested or not info.is_active(h):
                    continue
                attested.add(h)
                at = Transaction(sender=V, recipient=ZERO, amount=0, fee=0, nonce=h, timestamp=0, tx_type="attestation",
                                 memo=bc.chain[h].hash, public_key=w.public_key_hex, chain_id=bc.chain_id)
                at.signature = w.sign(at.tx_hash())
                assert bc.add_attestation(at)[0]
        if i == 30:
            txs.append(transfer(w, u1.address, 600 * ART, ACTION_FEE, next_nonce(w), clock["ts"] - 5, bc.chain_id))
        elif i == 31:
            txs.append(transfer(w, u2.address, 300 * ART, ACTION_FEE, next_nonce(w), clock["ts"] - 5, bc.chain_id))
        elif i == 40:
            txs.append(deposit(u1, "A1", 100))
        elif i == 41:
            reject(i, "deposit_wrong_amount", act(u2, "spool_deposit", {"validator": V, "denom": 10, "pk": shield.new_note(10)["pk"]},
                                                   10 * spool.price(bc.assets, V) - 1), "must burn exactly")
            reject(i, "deposit_unknown_validator", act(u2, "spool_deposit", {"validator": wallet("nobody").address, "denom": 10,
                                                                             "pk": shield.new_note(10)["pk"]}, 10 * C.SPOOL_INITIAL_PRICE),
                   "not available")
            txs.append(deposit(u2, "B1", 10))
        elif i == 42:
            reject(i, "deposit_duplicate_key", act(u1, "spool_deposit", {"validator": V, "denom": 100, "pk": notes["A1"]["pk"]},
                                                    100 * spool.price(bc.assets, V)), "already used")
            txs.append(deposit(u1, "A2", 10))
        elif i == 43:
            reject(i, "deposit_bad_denomination", act(u1, "spool_deposit", {"validator": V, "denom": 7, "pk": shield.new_note(7)["pk"]},
                                                       7 * spool.price(bc.assets, V)), "Invalid")
            txs.append(deposit(w, "W1", 1))
        elif i == 44:
            # 10,000 shares cost at least 100 ART, far above the 15 ART cap: refused, however much the sender holds
            reject(i, "deposit_over_cap", act(u1, "spool_deposit", {"validator": V, "denom": 10_000, "pk": shield.new_note(10_000)["pk"]},
                                              10_000 * spool.price(bc.assets, V)), "Private staking custody cap reached")
        elif i == 55:                                                # a LATE deposit in the middle of an epoch (it earns no weight for it)
            txs.append(deposit(u1, "A3", 10))
        elif i == 56:
            good = withdraw("A1", fresh[0].address)
            bad = copy.deepcopy(json.loads(good.memo))
            bad["s"][0] = "11" * 32
            reject(i, "withdraw_tampered_signature", act(w, "spool_withdraw", bad), "ring signature")
        elif i == 66:                                                # u2 hands its note to u1 INSIDE the pool, mid-stream
            txs.append(transfer_note("B1", "C1"))
        elif i == 67:
            replay = spool.build_transfer(notes["B1"], V, pks(10), bc.chain_id, shield.new_note(10)["pk"], w.address)
            reject(i, "transfer_replay_of_a_spent_note", act(w, "spool_transfer", replay), "already spent")
        elif i == 70:                                                # unstake A1 while the reward stream is running: the reward is minted
            p = spool.build_withdraw(notes["A1"], V, pks(100), bc.chain_id, fresh[0].address, ART // 10, w.address)
            reject(i, "withdraw_redirected", act(w, "spool_withdraw", dict(p, to=fresh[3].address)), "ring signature")
            reject(i, "withdraw_relayer_fee_above_principal", act(w, "spool_withdraw", dict(p, rfee=10 ** 12)), "Invalid relayer fee")
            txs.append(act(w, "spool_withdraw", p))
        elif i == 79:
            txs.append(withdraw("C1", fresh[1].address))
        elif i == 80:
            reject(i, "withdraw_of_a_withdrawn_note", act(w, "spool_withdraw", spool.build_withdraw(
                notes["C1"], V, pks(10), bc.chain_id, fresh[2].address, 0, w.address)), "already spent")
            reject(i, "withdraw_more_shares_than_the_pool_holds", act(w, "spool_withdraw", spool.build_withdraw(
                notes["A1"], V, pks(100), bc.chain_id, fresh[2].address, 0, w.address)), "Pool is empty")
            reject(i, "withdraw_ring_out_of_order", act(w, "spool_withdraw", dict(
                spool.build_withdraw(notes["A2"], V, pks(10), bc.chain_id, fresh[2].address, 0, w.address),
                ring=[3, 2, 1, 0])), "ascending")
            txs.append(withdraw("A2", fresh[2].address))
        elif i == 85:
            txs.append(withdraw("W1", V))                            # the validator unstakes its own note to itself
        cand = candidate(txs)
        got = {t.tx_hash() for t in cand.transactions}
        for t in txs:
            assert t.tx_hash() in got, f"block {i}: {t.tx_type} was dropped from the candidate"
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        assert check_invariants(bc.assets) == [], (i, check_invariants(bc.assets))
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
        for x in nonce:
            nonce[x] = bc.account_nonces[x]
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    return out, bc


def main():
    out, bc = build()
    path = os.path.join(ROOT, "docs", "golden_chain_spool.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    t = bc.assets.t["spool"]
    print("wrote", path, os.path.getsize(path), "bytes;", len(out["blocks"]), "blocks,", len(out["rejects"]), "invalid variants;",
          "pool:", {k: v for k, v in t.items() if k[:2] in ("s:", "a:", "r:", "t:", "l:")},
          "immature outputs:", sum(1 for u in bc.utxo._utxos.values() if u.mint and not u.spent))


if __name__ == "__main__":
    main()
