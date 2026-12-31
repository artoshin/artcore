"""Writes docs/golden_chain_spool_queue.json: rules v16 of the private staking pools on a PoW-mined chain with one real validator. A
seeded random run of deposits (exact, generous and too small budgets), withdrawals, transfers, a pool that is emptied while a stream is
left, and at the end the validator's exit with deposits still waiting; plus INVALID blocks both nodes must refuse. `state_hash` after every
block. The economics are checked on the way: nobody who holds a note loses value when somebody else joins, custody always adds up.

Usage: python3 tools/gen_spool_queue_golden.py [seed] [output]
"""
import copy
import json
import os
import random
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
from gen_golden_chain import ACTION_FEE, ZERO, mine, params, transfer
from gen_spool_golden import wallet

ART = 10 ** 8
K = 170


def build(seed=1):
    rnd = random.Random(seed)
    C.INITIAL_DIFFICULTY, C.LAUNCH_TIMESTAMP, C.COINBASE_MATURITY = 4, 1_699_999_000, 1
    C.MAX_FUTURE_DRIFT, C.VALIDATOR_PHASE_START, C.VALIDATOR_STAKE_MIN = 10 ** 9, 5, 100 * ART
    C.EPOCH_BLOCKS, C.SPOOL_ACTIVATION_HEIGHT, C.FEATURE_GOVERNANCE = 12, 1, False
    C.RULES_V16_HEIGHT, C.EPOCH_LOW_HEIGHT = 1, 1
    C.HALVING_INTERVAL, C.SPOOL_CAP_BPS = 210_000, 500
    registry_mod.MIN_ACTIVE_BLOCKS = 5
    bc = Blockchain(testnet=True)
    w, users = wallet("validator"), [wallet(f"user{i}") for i in range(4)]
    V = w.address
    out = {"stage": "spool_queue", "params": params(), "testnet": True, "chain_id": bc.chain_id, "genesis_hash": bc.chain[0].hash,
           "blocks": [], "rejects": []}
    everyone = [w] + users
    nonce = {x.address: 0 for x in everyone}
    clock = {"ts": 1_700_000_000}
    notes, waiting, stats = [], [], {"refund": 0, "joined": 0, "failed": 0, "orphan": 0, "left": 0, "moved": 0}

    def act(x, ttype, payload, amount=0):
        nonce[x.address] = max(nonce[x.address], bc.account_nonces[x.address]) + 1
        return transfer(x, ZERO, amount, ACTION_FEE, nonce[x.address], clock["ts"] - 5, bc.chain_id,
                        json.dumps(payload, separators=(",", ":"), sort_keys=True), ttype)

    def table():
        return bc.assets.t["spool"]

    def deposit(x, denom, amount=None, note=None):
        note = note or dict(shield.new_note(denom), validator=V)
        price = spool.entry_price(bc.assets, V)
        amount = denom * price * rnd.choice((100, 125, 200, 400, 1000)) // 100 if amount is None else amount
        return act(x, "spool_deposit", {"validator": V, "denom": denom, "pk": note["pk"]}, amount), note

    def withdraw(x, n, to, rfee=0, **kw):
        return act(x, "spool_withdraw", spool.build_withdraw(n, V, spool.ring_notes(table(), V, n["denom"]), bc.chain_id, to, rfee, x.address, **kw))

    def candidate(txs):
        bc.pending_tx = list(txs)
        cand = bc.create_candidate(V)
        cand.timestamp = cand.transactions[0].timestamp = clock["ts"]
        cand.difficulty = bc.required_difficulty(clock["ts"])
        return cand

    def reject(i, name, bad, why):
        cand = candidate([])
        cand.transactions.append(bad)
        cand = mine(cand)
        before = state_hash(bc)
        ok, msg = bc.submit_block(copy.deepcopy(cand))
        assert not ok and why in msg, f"{name}: {ok} {msg!r}"
        assert state_hash(bc) == before
        out["rejects"].append({"before_block": i, "name": name, "now": cand.timestamp, "block": cand.to_dict(), "py_error": msg})
        for x in nonce:
            nonce[x] = bc.account_nonces[x]

    attested, done = set(), set()

    def once(name):
        if name in done:
            return False
        done.add(name)
        return True

    for i in range(1, K + 1):
        clock["ts"] += 30
        txs, busy = [], set()
        if i == 23:
            ids = sorted(bc.nfts)[:20]
            txs.append(act(w, "validator_register", {"burn": ids[:10], "lock": ids[10:]}, C.VALIDATOR_BURN))
        info = bc.registry.validators.get(V)
        if info is not None and not info.exited:
            for h in range(max(i - 3, C.VALIDATOR_PHASE_START), i):
                if h in attested or not info.is_active(h):
                    continue
                attested.add(h)
                at = Transaction(sender=V, recipient=ZERO, amount=0, fee=0, nonce=h, timestamp=0, tx_type="attestation",
                                 memo=bc.chain[h].hash, public_key=w.public_key_hex, chain_id=bc.chain_id)
                at.signature = w.sign(at.tx_hash())
                bc.add_attestation(at)
        if 24 <= i < 28:
            nonce[V] = max(nonce[V], bc.account_nonces[V]) + 1
            txs.append(transfer(w, users[i - 24].address, 200 * ART, ACTION_FEE, nonce[V], clock["ts"] - 5, bc.chain_id))
        if 36 <= i < 160 and i != 148:
            if i % 11 == 0 and once(f"r{i}"):
                price = spool.entry_price(bc.assets, V)
                u = max(users, key=lambda x: bc.utxo.get_spendable(x.address, i))
                for name, amount in () if i >= 152 else (("budget_below_the_price", 10 * price - 1), ("budget_above_the_limit", 10 * price * C.SPOOL_BUDGET_MAX + 1)):
                    if bc.utxo.get_spendable(u.address, i) > amount + ART:
                        reject(i, f"{name}_{i}", deposit(u, 10, amount)[0], "must carry")
                u = max(users, key=lambda x: bc.utxo.get_spendable(x.address, i))
                if waiting and i < 152 and bc.utxo.get_spendable(u.address, i) > 3 * waiting[0]["denom"] * price:
                    reject(i, f"key_of_a_waiting_deposit_{i}", deposit(u, waiting[0]["denom"], note=waiting[0])[0], "already used")
                    if table().get(f"m:{V}:{waiting[0]['denom']}", 0):
                        live = spool.ring_notes(table(), V, waiting[0]["denom"])
                        fake = dict(live)
                        k = max(live)
                        fake[k] = waiting[0]["pk"]                                     # a waiting note is not a pool note yet
                        reject(i, f"withdraw_of_a_waiting_note_{i}", act(u, "spool_withdraw", spool.build_withdraw(
                            waiting[0], V, fake, bc.chain_id, u.address, 0, u.address)), "ring signature")
                old = [d for d in C.SPOOL_DENOMS if table().get(f"f:{V}:{d}", 0) and table().get(f"m:{V}:{d}", 0)]
                if old:
                    d, mine_ = old[0], next(n for n in notes if n["denom"] == old[0])
                    ring_ = spool.ring_notes(table(), V, d)
                    every = {j: table()[f"n:{V}:{d}:{j}"] for j in range(table()[f"c:{V}:{d}"])}
                    dead = [j for j in every if j not in ring_][0]
                    mine_i = next(j for j in ring_ if ring_[j] == mine_["pk"])
                    size = min(C.SHIELD_RING_SIZE, len(ring_))
                    if size > 1:
                        ring_idx = sorted([dead, mine_i] + [j for j in ring_ if j != mine_i][:size - 2])
                        reject(i, f"ring_with_a_dead_note_{i}", act(u, "spool_withdraw", spool.build_withdraw(
                            mine_, V, every, bc.chain_id, u.address, 0, u.address, ring=ring_idx)), "last empty")
            emptying = 80 <= i < 130 or i >= 150                                 # everybody leaves: the stream that is left has no owner
            spent_now = set()
            for u in users:
                r = rnd.random()
                mine_notes = [n for n in notes if n["pk"] not in spent_now]
                if (r < 0.3 or emptying) and mine_notes and not (i >= 150 and len(mine_notes) < 2):
                    n = rnd.choice(mine_notes)
                    if table().get(f"s:{V}", 0) < sum(m["denom"] for m in notes if m["pk"] in spent_now) + n["denom"] or spent_now:
                        continue                                                 # one spend per block keeps every ring valid
                    spent_now.add(n["pk"])
                    if r < 0.1 and not emptying:
                        new = dict(shield.new_note(n["denom"]), validator=V)
                        txs.append(act(u, "spool_transfer", spool.build_transfer(n, V, spool.ring_notes(table(), V, n["denom"]), bc.chain_id, new["pk"], u.address)))
                        notes.append(new)
                        stats["moved"] += 1
                    else:
                        txs.append(withdraw(u, n, wallet(f"to{seed}-{i}").address, rnd.choice((0, 5))))
                        stats["left"] += 1
                    notes.remove(n)
                elif r < 0.75 and not emptying and i < 145:
                    tx, note = deposit(u, rnd.choice((1, 1, 1, 10, 10, 100, 1000)))
                    note["amount"], note["height"], note["owner"] = tx.amount, i, u.address
                    if bc.utxo.get_spendable(u.address, bc.height + 1) > tx.amount + 10 * ART:
                        txs.append(tx)
                        waiting.append(note)
                    else:
                        nonce[u.address] -= 1
        if i == 148:                                                             # two deposits that will find the validator gone
            for u in users[:2]:
                tx, note = deposit(u, 10)
                note["amount"], note["height"], note["owner"] = tx.amount, i, u.address
                txs.append(tx)
                waiting.append(note)
        if i == 152:
            txs.append(act(w, "validator_exit", {}))
        cand = candidate(txs)
        got = {t.tx_hash() for t in cand.transactions}
        for t in txs:
            if t.tx_hash() not in got:
                from artcoin.core import actions
                raise SystemExit(f"block {i}: {t.tx_type} was dropped: {actions.check_apply(bc, t, actions.new_undo(), i, clock['ts'], lambda a: bc.utxo.get_spendable(a, i))} bal {bc.utxo.get_spendable(t.sender, i)} amt {t.amount} {t.memo[:200]}")
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        orphan = table().get(f"t:{V}", 0) if table().get(f"s:{V}", 0) else 0
        ok, msg = bc.submit_block(cand)
        assert ok, (i, msg)
        assert check_invariants(bc.assets) == [], (i, check_invariants(bc.assets))
        if orphan and not table().get(f"s:{V}", 0) and not table().get(f"t:{V}", 0):
            stats["orphan"] += 1
        for n in [n for n in waiting if n["height"] <= i - C.ATTEST_WINDOW and i % C.EPOCH_BLOCKS == C.ATTEST_WINDOW - 1
                  and n["height"] < i // C.EPOCH_BLOCKS * C.EPOCH_BLOCKS]:
            waiting.remove(n)
            if table().get(f"p:{n['pk']}"):
                notes.append(n)
                stats["joined"] += 1
            else:
                stats["failed"] += 1
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
        for x in nonce:
            nonce[x] = bc.account_nonces[x]
    out["final_state_hash"], out["final_state_view"] = state_hash(bc), state_view(bc)
    return out, bc, stats


def main():
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    out, bc, stats = build(seed)
    names = [sys.argv[2]] if len(sys.argv) > 2 else [os.path.join(ROOT, "docs", "golden_chain_spool_queue.json"),
                                                     os.path.join(ROOT, "artcoin-rs", "vectors", "golden_chain_spool_queue.json")]
    for path in names:
        with open(path, "w") as f:
            json.dump(out, f, separators=(",", ":"))
    print(seed, stats, "rejects", len(out["rejects"]), out["final_state_hash"][:16])


if __name__ == "__main__":
    main()
