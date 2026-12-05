"""Writes docs/golden_chain_gov.json: a PoW-mined chain that exercises the v5 feature-switch governance (docs/28-governance.md)
from end to end with real signed transactions:

  * three validators register, a delegator stakes with one of them and later unstakes part of it (min(then, now) weight),
  * a shield-activate proposal passes (a delegator overrides its validator), miners signal, it is scheduled at the feature's
    earliest height and enacted; shield deposits are refused before and accepted after,
  * a text proposal fails quorum (deposit burned), a spool-activate proposal is vetoed (cooldown), a text proposal is rejected
    (refund), a second spool proposal after the cooldown passes but too few miners signal (failed_signal),
  * a shield-pause proposal passes and is enacted (deposits refused, withdrawals still allowed), a resume reopens deposits,
  * a validator exits so a last vote ends with too few validators (failed_validators),
plus INVALID blocks the Python node rejects. `state_hash` is recorded after every accepted block; the Rust core must accept every
block, reject every invalid one, leave its state untouched by a rejected block and reproduce every state hash.

Usage: python3 tools/gen_gov_golden.py     (ring signatures use fresh randomness: the file differs on every run)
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
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction
from artcoin.core.state_hash import state_hash, state_view
from artcoin.validator import registry as registry_mod
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import mine, params as base_params

ZERO = "0" * 64
ART = 10 ** 8
FEE = 300_000


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"gov-golden-" + name.encode()).digest()[:16])


def build():
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.LAUNCH_TIMESTAMP = 0
    C.COINBASE_MATURITY = 1
    C.VALIDATOR_PHASE_START = 5
    C.VALIDATOR_STAKE_MIN = 100 * ART
    C.VALIDATOR_NFT_BURN = 1
    C.VALIDATOR_NFT_LOCK = 1
    C.EPOCH_BLOCKS = 12
    C.VALIDATOR_UNBONDING = 4
    registry_mod.MIN_ACTIVE_BLOCKS = 2
    C.GOVERNANCE_ENABLED = True
    C.FEATURE_GOVERNANCE = True
    C.GOV_START_HEIGHT = 10
    C.GOV_VOTING_PERIOD = 10
    C.GOV_SIGNAL_WINDOW = 4
    C.GOV_SIGNAL_BPS = 7_500
    C.GOV_ENACT_DELAY = 6
    C.GOV_MIN_VALIDATORS = 3
    C.GOV_COOLDOWN = 15
    C.GOV_MAX_OPEN = 4
    C.GOV_DEPOSIT = 10 * ART
    C.SHIELD_ACTIVATION_HEIGHT = 45        # earliest: the first shield proposal is scheduled AT this height (later than its delay)
    C.SPOOL_ACTIVATION_HEIGHT = 20
    C.SHIELD_CAP_BPS = 0
    C.SPOOL_CAP_BPS = 0
    bc = Blockchain(testnet=True)
    a, b, c, d, e = (wallet(n) for n in ("val-a", "val-b", "val-c", "delegator-d", "outsider-e"))
    miners = [a, b, c]
    nonce = {w.address: 0 for w in (a, b, c, d, e)}
    out = {"stage": "gov", "params": base_params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    clock = {"ts": 1_700_000_000}

    def tx(w, ttype, memo="", amount=0, to=ZERO, fee=FEE):
        n = max(nonce[w.address], bc.account_nonces[w.address]) + 1
        nonce[w.address] = n
        t = Transaction(sender=w.address, recipient=to, amount=amount, fee=fee, nonce=n, timestamp=clock["ts"] + 20,
                        tx_type=ttype, memo=memo if isinstance(memo, str) else json.dumps(memo, separators=(",", ":"), sort_keys=True),
                        public_key=w.public_key_hex, chain_id=bc.chain_id)
        t.signature = w.sign(t.tx_hash())
        return t

    def sync_nonces():
        for addr in nonce:
            nonce[addr] = bc.account_nonces[addr]

    def candidate(txs, miner, signal=""):
        clock["ts"] += 30
        bc.pending_tx = list(txs)
        os.environ["ARTCOIN_SIGNAL"] = signal
        try:
            cand = bc.create_candidate(miner.address)
        finally:
            os.environ.pop("ARTCOIN_SIGNAL", None)
        cand.timestamp = clock["ts"]
        cand.transactions[0].timestamp = cand.timestamp
        cand.difficulty = bc.required_difficulty(cand.timestamp)
        return cand

    def good(txs=(), signal="", miner=None):
        miner = miner or miners[len(out["blocks"]) % 3]
        cand = candidate(txs, miner, signal)
        got = {t.tx_hash() for t in cand.transactions}
        for t in txs:
            assert t.tx_hash() in got, f"{t.tx_type} was dropped from the candidate: {bc.add_transaction(t)}"
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, msg
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
        sync_nonces()

    def bad(name, t, why):
        cand = candidate([], a)
        cand.transactions.append(t)
        cand = mine(cand)
        before = state_hash(bc)
        ok, msg = bc.submit_block(copy.deepcopy(cand))
        assert not ok, f"python accepted invalid variant {name}"
        assert why in msg, f"{name}: expected {why!r} in {msg!r}"
        assert state_hash(bc) == before
        out["rejects"].append({"before_block": len(out["blocks"]) + 1, "name": name, "now": cand.timestamp,
                               "block": cand.to_dict(), "py_error": msg})
        clock["ts"] -= 30
        sync_nonces()

    def to_height(h, signal=""):
        while bc.height < h:
            good(signal=signal)

    def propose(w, body):
        return tx(w, "gov_propose", body, C.GOV_DEPOSIT)

    def vote(w, pid, choice):
        return tx(w, "gov_vote", {"prop": pid, "choice": choice})

    def P(pid):
        return bc.governance.proposals[pid]

    # ---- blocks 1-6: coinbase only, every miner earns NFTs and ART; a proposal before GOV_START_HEIGHT is refused
    for _ in range(6):
        good()
    bad("gov_before_start_height", propose(a, {"kind": "text", "title": "early", "text": ""}), "Governance starts at block")
    note0 = shield.new_note(ART)
    bad("shield_before_its_earliest_height", tx(a, "shield_deposit", shield.deposit_payload(note0), ART), "is not active before block")
    # fund the delegator and the outsider
    good([tx(a, "transfer", "", 60 * ART, d.address), tx(b, "transfer", "", 20 * ART, e.address)])
    for _ in range(3):
        good()

    # ---- validators: each burns 1 NFT and locks 1 (vector params), stakes 100 ART; d delegates 40 ART to b
    def reg(w):
        ids = sorted(n.nft_id for n in bc.nfts.values() if n.owner == w.address and not n.staked_to)[:2]
        return tx(w, "validator_register", {"burn": ids[:1], "lock": ids[1:2], "name": ""}, C.VALIDATOR_BURN)
    good([reg(a), reg(b), reg(c)])
    good()
    good([tx(d, "stake", {"validator": b.address, "amount": 40 * ART})])
    to_height(14)
    assert len(bc.registry.get_active(bc.height + 1)) == 3

    # ---- P1: activate shield. Votes: a yes, b no, d (b's delegator) yes -> yes 100+40, no 100 -> 140*3=420 < 2*240 -> would fail;
    #      so c votes yes as well: yes 240, no 100, eligible 340 -> passes
    p1 = propose(a, {"kind": "feature", "feature": "shield", "action": "activate", "title": "Switch on the shield pool"})
    good([p1])
    p1 = p1.tx_hash()
    bad("gov_feature_already_open", propose(b, {"kind": "feature", "feature": "shield", "action": "activate", "title": "again"}),
        "already open")
    bad("gov_vote_without_bonded_stake", vote(e, p1, "yes"), "Only bonded stake")
    bad("gov_vote_unknown_choice", vote(a, p1, "maybe"), "Invalid choice")
    good([vote(a, p1, "yes"), vote(b, p1, "no"), vote(d, p1, "yes")])
    good([vote(c, p1, "yes"), tx(d, "unstake", {"validator": b.address, "amount": 10 * ART})])   # d's weight: min(40, 30) = 30

    # ---- P2 (text, nobody votes -> failed_quorum, deposit burned), P3 (spool activate -> vetoed)
    p2 = propose(b, {"kind": "text", "title": "Монгол нэртэй санал", "text": "é😀 текст"})
    p3 = propose(c, {"kind": "feature", "feature": "spool", "action": "activate", "title": "staking pools"})
    good([p2, p3])
    p2, p3 = p2.tx_hash(), p3.tx_hash()
    good([vote(a, p3, "veto"), vote(b, p3, "yes"), vote(c, p3, "veto")])   # veto 200 of 330 voted (d follows b): 600 >= 330
    to_height(P(p1)["vote_end"])
    assert P(p1)["status"] == "signalling", P(p1)
    bad("gov_vote_after_the_vote_ended", vote(c, p1, "no"), "Voting has ended")
    # miners signal for P1 in 3 of the 4 window blocks (exactly 75 %)
    good(signal=p1[:16])
    good()
    good(signal=p1)
    to_height(P(p1)["vote_end"] + C.GOV_SIGNAL_WINDOW, signal=p1)
    assert P(p2)["status"] == "failed_quorum" and P(p3)["status"] == "vetoed", (P(p2)["status"], P(p3)["status"])
    assert P(p1)["status"] == "scheduled" and P(p1)["enact_at"] == C.SHIELD_ACTIVATION_HEIGHT, P(p1)
    bad("gov_cooldown", propose(c, {"kind": "feature", "feature": "spool", "action": "activate", "title": "again"}), "Cooldown")

    # ---- P4 (text, rejected -> refund)
    p4 = propose(a, {"kind": "text", "title": "Lower fees", "text": "please"})
    good([p4])
    p4 = p4.tx_hash()
    good([vote(a, p4, "yes"), vote(b, p4, "no"), vote(c, p4, "no")])
    bad("shield_scheduled_but_before_its_height", tx(a, "shield_deposit", shield.deposit_payload(note0), ART), "is not active before block 45")
    bad("spool_not_switched_on", tx(d, "spool_deposit", {"validator": b.address, "denom": 1, "pk": shield.new_note(ART)["pk"]},
                                    C.SPOOL_INITIAL_PRICE), "has not been switched on")
    to_height(C.SHIELD_ACTIVATION_HEIGHT - 1)
    assert bc.governance.feature_active("shield") and P(p1)["status"] == "enacted"
    assert P(p4)["status"] == "rejected"

    # ---- shield deposits now valid
    notes = [note0, shield.new_note(ART), shield.new_note(ART)]
    good([tx(a, "shield_deposit", shield.deposit_payload(notes[0]), ART), tx(b, "shield_deposit", shield.deposit_payload(notes[1]), ART)])
    good([tx(c, "shield_deposit", shield.deposit_payload(notes[2]), ART), tx(a, "claim")])  # a claims nothing of P1? (refund + rewards)

    # ---- P5: spool activate again after the cooldown: passes, but miners signal in only 2 of 4 blocks -> failed_signal
    to_height(max(bc.height, bc.governance.cooldown["spool:activate"] - 1))
    p5 = propose(b, {"kind": "feature", "feature": "spool", "action": "activate", "title": "staking pools, second try"})
    p6 = propose(c, {"kind": "feature", "feature": "shield", "action": "pause", "title": "pause shield deposits"})
    good([p5, p6])
    p5, p6 = p5.tx_hash(), p6.tx_hash()
    good([vote(a, p5, "yes"), vote(b, p5, "yes"), vote(c, p5, "yes"),
          vote(d, p6, "yes")])
    good([vote(a, p6, "yes"), vote(b, p6, "yes"), vote(c, p6, "yes")])
    to_height(P(p5)["vote_end"])
    assert P(p5)["status"] == "signalling" and P(p6)["status"] == "signalling"
    good(signal=",".join([p5, p6]))
    good(signal=p6)
    good(signal=",".join([p5, p6]))
    good(signal=p6[:16])
    assert P(p5)["status"] == "failed_signal" and P(p6)["status"] == "scheduled", (P(p5)["status"], P(p6)["status"])
    to_height(P(p6)["enact_at"] - 1)
    assert bc.governance.feature_paused("shield")
    bad("shield_deposit_paused", tx(d, "shield_deposit", shield.deposit_payload(shield.new_note(ART)), ART), "paused by governance")

    # withdrawals stay open while deposits are paused
    def pks():
        t = bc.assets.t["shield"]
        return {i: t[f"n:{ART}:{i}"] for i in range(t.get(f"c:{ART}", 0))}
    w0 = shield.build_withdraw(notes[0], pks(), bc.chain_id, e.address, 0, d.address, allow_small_ring=True)
    good([tx(d, "shield_withdraw", w0, 0)])

    # ---- P7: resume -> enacted; deposits again
    p7 = propose(a, {"kind": "feature", "feature": "shield", "action": "resume", "title": "resume deposits"})
    good([p7])
    p7 = p7.tx_hash()
    bad("gov_pause_when_paused", propose(b, {"kind": "feature", "feature": "shield", "action": "pause", "title": "x"}), "already open")
    good([vote(a, p7, "yes"), vote(b, p7, "yes"), vote(c, p7, "yes")])
    to_height(P(p7)["vote_end"])
    to_height(P(p7)["vote_end"] + C.GOV_SIGNAL_WINDOW, signal=p7)
    to_height(P(p7)["enact_at"] - 1)
    assert not bc.governance.feature_paused("shield") and P(p7)["status"] == "enacted"
    good([tx(d, "shield_deposit", shield.deposit_payload(shield.new_note(ART)), ART)])

    # ---- P8: c leaves during the vote -> too few validators at the end -> failed_validators (refunded)
    p8 = propose(b, {"kind": "text", "title": "last one", "text": ""})
    good([p8])
    p8 = p8.tx_hash()
    good([vote(a, p8, "yes"), vote(b, p8, "yes"), tx(c, "validator_exit")])
    to_height(P(p8)["vote_end"])
    assert P(p8)["status"] == "failed_validators", P(p8)
    good([tx(b, "claim")])

    statuses = sorted(p["status"] for p in bc.governance.proposals.values())
    assert statuses == sorted(["enacted", "failed_quorum", "vetoed", "rejected", "failed_signal", "enacted", "enacted",
                               "failed_validators"]), statuses
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    path = os.path.join(ROOT, "docs", "golden_chain_gov.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    print("wrote", path, len(out["blocks"]), "blocks,", len(out["rejects"]), "invalid variants;", statuses)


if __name__ == "__main__":
    build()
