"""Writes docs/golden_chain_shield.json: a PoW-mined chain that uses the native shield pool (deposits, ring-signature
withdrawals with relayer fees, several denominations) with real signed transactions, plus INVALID blocks the Python node
rejects (before activation, double spend, forged / tampered / redirected / re-relayed signatures, bad rings, duplicate
keys, wrong amounts). `state_hash` is recorded after every accepted block. The Rust core must accept every block, reject
every invalid one, leave its state untouched by a rejected block and reproduce every state hash.

Usage: python3 tools/gen_shield_golden.py     (signatures use fresh randomness: the file differs on every run)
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
from artcoin.core import shield
from artcoin.core.assets import check_invariants
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction
from artcoin.core.state_hash import state_hash, state_view
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import mine, params as base_params

ZERO = "0" * 64
ART = 10 ** 8
FEE = 300_000


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"shield-golden-" + name.encode()).digest()[:16])


def build():
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.SHIELD_ACTIVATION_HEIGHT = 6
    C.FEATURE_GOVERNANCE = False       # this file tests the pool itself; the governance switch has its own vectors (gen_gov_golden.py)
    C.LAUNCH_TIMESTAMP = 0
    # shield custody cap: halving cycle of 100 blocks -> 5,000 ART at the end of cycle 0; 76 bps of that = exactly 38 ART, which is
    # what the deposits below add up to (the last deposit lands ON the cap and is accepted; the next one is refused)
    C.HALVING_INTERVAL = 100
    C.SHIELD_CAP_BPS = 76
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)          # the golden chains use fixed old timestamps
    bc = Blockchain(testnet=True)
    alice, bob, carol, dave = (wallet(n) for n in ("alice", "bob", "carol", "dave"))
    nonce = {w.address: 0 for w in (alice, bob, carol, dave)}
    out = {"stage": "shield", "params": base_params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    clock = {"ts": 1_700_000_000}
    miners = [alice, bob, carol]

    def act(w, ttype, payload, amount=0, fee=FEE):
        n = max(nonce[w.address], bc.account_nonces[w.address]) + 1
        nonce[w.address] = n
        tx = Transaction(sender=w.address, recipient=ZERO, amount=amount, fee=fee, nonce=n, timestamp=clock["ts"] + 20,
                         tx_type=ttype, memo=json.dumps(payload, separators=(",", ":"), sort_keys=True),
                         public_key=w.public_key_hex, chain_id=bc.chain_id)
        tx.signature = w.sign(tx.tx_hash())
        return tx

    def candidate(txs, miner):
        clock["ts"] += 30
        bc.pending_tx = list(txs)
        cand = bc.create_candidate(miner.address)
        cand.timestamp = clock["ts"]
        cand.transactions[0].timestamp = cand.timestamp
        cand.difficulty = bc.required_difficulty(cand.timestamp)
        return cand

    def sync_nonces():
        for a in nonce:
            nonce[a] = bc.account_nonces[a]

    def bad_block(name, txs, bad, miner, why):
        cand = candidate(txs, miner)
        cand.transactions.append(bad)
        cand = mine(cand)
        before = state_hash(bc)
        ok, msg = bc.submit_block(copy.deepcopy(cand))
        assert not ok, f"python accepted invalid variant {name}"
        assert why in msg, f"{name}: expected {why!r} in {msg!r}"
        assert state_hash(bc) == before and check_invariants(bc.assets) == []
        out["rejects"].append({"before_block": len(out["blocks"]) + 1, "name": name, "now": cand.timestamp,
                               "block": cand.to_dict(), "py_error": msg})
        clock["ts"] -= 30
        sync_nonces()

    def good_block(txs, miner=None):
        miner = miner or miners[len(out["blocks"]) % 3]
        cand = candidate(txs, miner)
        got = {t.tx_hash() for t in cand.transactions}
        for t in txs:
            assert t.tx_hash() in got, f"{t.tx_type} was dropped from the candidate"
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, msg
        assert check_invariants(bc.assets) == [], check_invariants(bc.assets)
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
        sync_nonces()

    def pks(denom):
        t = bc.assets.t["shield"]
        return shield.ring_notes(t, denom) or {i: t[f"n:{denom}:{i}"] for i in range(t.get(f"c:{denom}", 0))}

    def withdraw(note, to, rfee, relayer, **kw):
        return shield.build_withdraw(note, pks(note["denom"]), bc.chain_id, to, rfee, relayer.address, **kw)

    D1, D10 = ART, 10 * ART
    first = shield.new_note(D1)

    # ---- blocks 1-5: coinbase only (the shield pool is not active yet), funding of the relayer
    for _ in range(3):
        good_block([])
    bad_block("shield_before_activation", [], act(alice, "shield_deposit", shield.deposit_payload(first), D1), alice,
              "is not active before block 6")
    good_block([])
    t1 = Transaction(sender=alice.address, recipient=dave.address, amount=60 * ART, fee=FEE, nonce=1,
                     timestamp=clock["ts"] + 80, tx_type="transfer", memo="", public_key=alice.public_key_hex,
                     chain_id=bc.chain_id)
    t1.signature = alice.sign(t1.tx_hash())
    nonce[alice.address] = 1
    good_block([t1])

    # ---- deposits: 18 notes of 1 ART (3 per block, one action per sender per block) and 2 notes of 10 ART
    notes = []
    for _ in range(6):
        batch = []
        for w in (alice, bob, carol):
            n = first if not notes else shield.new_note(D1)
            if notes or w is not alice:
                n = shield.new_note(D1)
            if not notes and w is alice:
                n = first
            notes.append(n)
            batch.append(act(w, "shield_deposit", shield.deposit_payload(n), D1))
        good_block(batch)
    big = [shield.new_note(D10) for _ in range(2)]
    good_block([act(alice, "shield_deposit", shield.deposit_payload(big[0]), D10),
                act(bob, "shield_deposit", shield.deposit_payload(big[1]), D10)])
    assert bc.assets.custody_art() == 18 * D1 + 2 * D10

    # ---- invalid deposits
    bad_block("deposit_duplicate_key", [], act(dave, "shield_deposit", shield.deposit_payload(notes[0]), D1), alice,
              "already used")
    bad_block("deposit_wrong_denomination", [], act(dave, "shield_deposit", {"denom": 3 * ART, "pk": shield.new_note(D1)["pk"]},
                                                    3 * ART), alice, "Invalid")
    bad_block("deposit_wrong_amount", [], act(dave, "shield_deposit", {"denom": D1, "pk": shield.new_note(D1)["pk"]}, D1 - 1),
              alice, "must burn exactly")
    bad_block("deposit_bad_key", [], act(dave, "shield_deposit", {"denom": D1, "pk": "02" + "00" * 32}, D1), alice,
              "Invalid shield note key")

    bad_block("deposit_over_cap", [], act(dave, "shield_deposit", shield.deposit_payload(shield.new_note(D1)), D1), alice,
              "Shield custody cap reached")
    bad_block("deposit_over_cap_big", [], act(dave, "shield_deposit", shield.deposit_payload(shield.new_note(D10)), D10), alice,
              "Shield custody cap reached")

    # ---- withdrawals: dave and bob relay for notes they do not own
    fresh = [wallet(f"fresh{i}") for i in range(8)]
    good_block([act(dave, "shield_withdraw", withdraw(notes[2], fresh[0].address, ART // 100, dave), 0)])
    good_block([act(dave, "shield_withdraw", withdraw(notes[7], fresh[1].address, 0, dave), 0),
                act(bob, "shield_withdraw", withdraw(notes[11], fresh[2].address, ART // 50, bob), 0)])

    # ---- invalid withdrawals (each one is a valid block plus one bad transaction)
    ok_payload = withdraw(notes[5], fresh[3].address, ART // 100, dave)

    def with_(**kw):
        p = copy.deepcopy(ok_payload)
        p.update(kw)
        return p
    bad_block("withdraw_double_spend", [], act(dave, "shield_withdraw", withdraw(notes[2], fresh[4].address, 0, dave), 0),
              carol, "already spent")
    bad_block("withdraw_tampered_signature", [], act(dave, "shield_withdraw", with_(s=["11" * 32] + ok_payload["s"][1:]), 0),
              carol, "ring signature")
    bad_block("withdraw_redirected", [], act(dave, "shield_withdraw", with_(to=fresh[5].address), 0), carol, "ring signature")
    bad_block("withdraw_higher_relayer_fee", [], act(dave, "shield_withdraw", with_(rfee=ART // 2), 0), carol, "ring signature")
    bad_block("withdraw_other_relayer", [], act(carol, "shield_withdraw", ok_payload, 0), alice, "ring signature")
    bad_block("withdraw_ring_not_ascending", [], act(dave, "shield_withdraw", with_(ring=list(reversed(ok_payload["ring"]))), 0),
              carol, "ascending")
    bad_block("withdraw_ring_unknown_note", [], act(dave, "shield_withdraw", with_(ring=ok_payload["ring"][:-1] + [999]), 0),
              carol, "does not exist")
    bad_block("withdraw_ring_too_short", [], act(dave, "shield_withdraw", with_(ring=ok_payload["ring"][:-1], s=ok_payload["s"][:-1]), 0),
              carol, "Invalid shield ring")
    bad_block("withdraw_fee_not_below_denom", [], act(dave, "shield_withdraw", with_(rfee=D1), 0), carol, "Invalid relayer fee")
    bad_block("withdraw_bad_recipient", [], act(dave, "shield_withdraw", with_(to="ART1nope"), 0), carol, "Invalid shield recipient")
    bad_block("withdraw_extra_field", [], act(dave, "shield_withdraw", with_(extra=1), 0), carol, "Invalid shield_withdraw payload")
    bad_block("withdraw_wrong_amount", [], act(dave, "shield_withdraw", ok_payload, 5), carol, "must burn exactly")
    thief = shield.new_note(D1)
    forged = copy.deepcopy(ok_payload)
    forged["image"] = shield.ringsig.key_image(int(thief["secret"], 16), bytes.fromhex(thief["pk"])).hex()
    bad_block("withdraw_foreign_key_image", [], act(dave, "shield_withdraw", forged, 0), carol, "ring signature")
    small = withdraw(notes[0], fresh[6].address, 0, dave)           # fine on its own: used below as a valid one
    # a pool of 10 ART notes has only 2 notes: any 16-note ring must be refused
    bad_block("withdraw_ring_beyond_pool", [], act(dave, "shield_withdraw", {
        "denom": D10, "ring": list(range(16)), "image": ok_payload["image"], "to": fresh[7].address, "rfee": 0,
        "c0": ok_payload["c0"], "s": ok_payload["s"]}, 0), carol, "Invalid shield ring")
    # the ring is every note of a small pool (2 notes of 10 ART): a shorter, longer or unknown ring is refused
    tiny = withdraw(big[0], fresh[7].address, 0, dave, allow_small_ring=True)
    assert tiny["ring"] == [0, 1]
    bad_block("withdraw_small_pool_ring_too_short", [], act(dave, "shield_withdraw", dict(tiny, ring=[0], s=tiny["s"][:1]), 0),
              carol, "Invalid shield ring")
    bad_block("withdraw_small_pool_unknown_note", [], act(dave, "shield_withdraw", dict(tiny, ring=[0, 5]), 0), carol, "does not exist")
    bad_block("withdraw_small_pool_ring_too_long", [], act(dave, "shield_withdraw", dict(tiny, ring=[0, 1, 2], s=tiny["s"] + tiny["s"][:1]), 0),
              carol, "Invalid shield ring")

    # ---- valid again after all the refusals, same note numbers as the invalid variants used
    good_block([act(dave, "shield_withdraw", ok_payload, 0),
                act(bob, "shield_withdraw", withdraw(notes[13], fresh[6].address, ART // 100, bob), 0)])
    good_block([act(dave, "shield_withdraw", withdraw(notes[16], fresh[7].address, 0, dave), 0)])
    # a small pool can always be left: the 2-note pool of 10 ART pays out with a ring of both notes (no privacy, but never trapped)
    good_block([act(dave, "shield_withdraw", tiny, 0)])
    good_block([act(dave, "shield_withdraw", withdraw(big[1], fresh[6].address, 0, dave, allow_small_ring=True), 0)])
    bad_block("withdraw_from_empty_pool", [], act(dave, "shield_withdraw", dict(tiny, image=forged["image"]), 0), carol, "Shield pool is empty")
    good_block([])
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    return out, bc


def main():
    out, bc = build()
    path = os.path.join(ROOT, "docs", "golden_chain_shield.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    dst = os.path.join(ROOT, "artcoin-rs", "vectors")
    os.makedirs(dst, exist_ok=True)
    shutil.copy(path, dst)
    t = bc.assets.t["shield"]
    print("wrote", path, os.path.getsize(path), "bytes;", len(out["blocks"]), "blocks,", len(out["rejects"]),
          "invalid variants; pool:", {k: v for k, v in t.items() if k.startswith(("c:", "s:"))},
          "custody_art:", bc.assets.custody_art())


if __name__ == "__main__":
    main()
