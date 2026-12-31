"""Writes docs/golden_chain_maturity.json: a PoW-mined chain with COINBASE_MATURITY = 3 and a nonzero launch time, real signed
transactions, and INVALID blocks that try to spend a coinbase that has not matured. `state_hash` is recorded after every accepted
block (it includes the mint marker of every unspent coinbase output). The Rust core must accept every block, refuse every invalid
one, leave its state untouched by a refused block and reproduce every state hash.

Usage: python3 tools/gen_maturity_golden.py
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
from artcoin.core.models import Transaction
from artcoin.core.state_hash import state_hash, state_view
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import mine, params as base_params

ART = 10 ** 8
FEE = 300_000


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"maturity-golden-" + name.encode()).digest()[:16])


def build():
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.LAUNCH_TIMESTAMP = 1_699_999_000
    C.COINBASE_MATURITY = 3
    bc = Blockchain(testnet=True)
    alice, bob, carol, dave = (wallet(n) for n in ("alice", "bob", "carol", "dave"))
    nonce = {w.address: 0 for w in (alice, bob, carol, dave)}
    out = {"stage": "maturity", "params": base_params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    clock = {"ts": 1_700_000_000}
    miners = [alice, bob, carol]

    def transfer(w, to, amount):
        n = max(nonce[w.address], bc.account_nonces[w.address]) + 1
        nonce[w.address] = n
        tx = Transaction(sender=w.address, recipient=to.address, amount=amount, fee=FEE, nonce=n, timestamp=clock["ts"] + 20,
                         tx_type="transfer", memo="", public_key=w.public_key_hex, chain_id=bc.chain_id)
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

    def bad_block(name, bad, miner, why):
        cand = candidate([], miner)
        cand.transactions.append(bad)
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

    def good_block(txs=(), miner=None):
        miner = miner or miners[len(out["blocks"]) % 3]
        cand = candidate(list(txs), miner)
        got = {t.tx_hash() for t in cand.transactions}
        for t in txs:
            assert t.tx_hash() in got, "a transaction was dropped from the candidate"
        cand = mine(cand)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        assert ok, msg
        out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
        sync_nonces()

    # block 1: alice mines (coinbase locked until block 4); blocks 2 and 3 are mined by bob and carol
    good_block()
    bad_block("alice_spends_her_fresh_coinbase_in_block_2", transfer(alice, dave, 1 * ART), carol, "Insufficient balance")
    good_block()                                                   # block 2 (bob)
    bad_block("alice_spends_her_fresh_coinbase_in_block_3", transfer(alice, dave, 1 * ART), alice, "Insufficient balance")
    bad_block("bob_spends_his_fresh_coinbase_in_block_3", transfer(bob, dave, 1 * ART), alice, "Insufficient balance")
    good_block()                                                   # block 3 (carol)
    # block 4: alice's coinbase of block 1 is spendable (1 + 3 = 4), bob's (block 2) and carol's (block 3) are not
    bad_block("bob_still_locked_in_block_4", transfer(bob, dave, 1 * ART), bob, "Insufficient balance")
    bad_block("carol_still_locked_in_block_4", transfer(carol, dave, 1 * ART), bob, "Insufficient balance")
    good_block([transfer(alice, dave, 10 * ART)])                  # block 4 (alice): accepted, 40 ART - fee change back (ordinary output)
    good_block([transfer(bob, dave, 20 * ART)])                    # block 5 (bob): bob's block-2 coinbase has matured
    # the change of a mature coinbase is NOT locked, but her block-4 coinbase is (4 + 3 = 7): in block 6 she can spend the change only
    bad_block("alice_overspends_into_her_immature_coinbase", transfer(alice, dave, 45 * ART), bob, "Insufficient balance")
    good_block([transfer(alice, carol, 25 * ART)])                 # block 6 (carol): fine, covered by the change
    # alice's block-4 coinbase matures in block 7: now she can spend more than the change alone
    good_block([transfer(alice, carol, 60 * ART)])                 # block 7 (alice mines it herself: the coinbase of block 7 stays locked)
    good_block()
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    return out, bc


def main():
    out, bc = build()
    path = os.path.join(ROOT, "docs", "golden_chain_maturity.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    dst = os.path.join(ROOT, "artcoin-rs", "vectors")
    os.makedirs(dst, exist_ok=True)
    shutil.copy(path, dst)
    print("wrote", path, os.path.getsize(path), "bytes;", len(out["blocks"]), "blocks,", len(out["rejects"]), "invalid variants")


if __name__ == "__main__":
    main()
