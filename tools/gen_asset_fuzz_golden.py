"""Writes docs/golden_chain_assets_fuzz.json: a DIFFERENTIAL FUZZ of the native asset rules.

Random, state-driven asset transactions are generated (valid-looking ones, and the same ones with a field
mutated to a hostile / boundary value, a wrong amount, a wrong sender ...). Each attempt is put into a PoW-mined
block and offered to the Python node:
  * accepted -> the block is recorded as a normal block together with the state hash after it;
  * refused  -> the block is recorded as an invalid variant (and the state must not have changed).
The Rust core must reach exactly the same verdict for every block and the same state hash after every accepted
block. Python is the oracle; nothing about the outcome is decided by hand.

Usage: python3 tools/gen_asset_fuzz_golden.py [seed] [attempts]
"""
import copy
import hashlib
import json
import os
import random
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from artcoin.core import constants as C
from artcoin.core.assets import check_invariants
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import ASSET_ACTION_TYPES, Transaction
from artcoin.core.state_hash import state_hash, state_view
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import mine, params as base_params

ZERO = "0" * 64
ART = 10 ** 8
URI = "ipfs://bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi"
FEE = 300_000


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"asset-fuzz-" + name.encode()).digest()[:16])


def build(seed=7, attempts=420):
    rnd = random.Random(seed)
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.LAUNCH_TIMESTAMP = 0
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # golden vectors use fixed old timestamps
    C.ASSETS_ACTIVATION_HEIGHT = 4
    bc = Blockchain(testnet=True)
    ws = [wallet(n) for n in ("alice", "bob", "carol", "dave")]
    out = {"stage": "assets_fuzz", "params": base_params(), "testnet": True, "chain_id": bc.chain_id,
           "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
    clock = {"ts": 1_700_000_000}
    st = bc.assets.t

    def tx_of(w, ttype, payload, amount):
        tx = Transaction(sender=w.address, recipient=ZERO, amount=amount, fee=FEE,
                         nonce=bc.account_nonces[w.address] + 1, timestamp=clock["ts"] + 20, tx_type=ttype,
                         memo=json.dumps(payload, separators=(",", ":"), sort_keys=True),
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

    stats = {"accepted": 0, "rejected": 0, "types": {}}

    def offer(txs, miner):
        """Put `txs` in a block and let the Python node decide. Returns True when the block was accepted."""
        cand = candidate([], miner)
        for t in txs:                                   # appended directly: the candidate builder would silently drop bad ones
            cand.transactions.append(t)
        cand = mine(cand)
        before = state_hash(bc)
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        if ok:
            assert check_invariants(bc.assets) == [], check_invariants(bc.assets)
            out["blocks"].append({"block": rec, "now": rec["timestamp"], "state_hash": state_hash(bc)})
            stats["accepted"] += 1
            for t in txs:
                stats["types"][t.tx_type] = stats["types"].get(t.tx_type, 0) + 1
            return True
        assert state_hash(bc) == before and check_invariants(bc.assets) == [], "a refused block changed the state"
        out["rejects"].append({"before_block": len(out["blocks"]) + 1, "name": f"fuzz{len(out['rejects'])}",
                               "now": rec["timestamp"], "block": rec, "py_error": msg})
        stats["rejected"] += 1
        clock["ts"] -= 30
        return False

    # fund the wallets: rotating miners, no transactions
    for i in range(16):
        offer([], ws[i % 4])

    gld = None
    junk = [None, True, False, 0, 1, -1, 2, 7, 10 ** 6, 10 ** 12, 10 ** 30, 10 ** 31, 2 ** 64, 2 ** 127, 10 ** 40, 1.5,
            "", "x", "0" * 16, "A", "ART", "GLD", "\u0410RT", "ipfs://x", "https://a.b/c", [], {}, "custody:abc"]
    mut_keys = ["asset", "to", "amount", "name", "symbol", "decimals", "supply", "mintable", "max_supply", "uri",
                "collection", "token", "price", "qty", "side", "tif", "expires", "listing", "auction", "order", "reserve",
                "duration", "min_increment_bps", "kind", "dir", "amount_in", "min_out", "token_amount", "art", "min_lp",
                "lp", "min_token", "min_art", "royalty_bps", "base_uri", "sha256", "unexpected"]

    def other(w):
        return rnd.choice([x for x in ws if x is not w])

    def items_of(w):
        return [k for k, v in st["items"].items() if v["owner"] == w.address]

    def candidate_tx(w):
        """A mostly-valid action derived from the current state (None when there is nothing sensible to do)."""
        toks = list(st["tokens"])
        mine_t = [k for k in toks if bc.assets.bal(k, w.address) > 0]
        # mostly use a token the sender really owns, so that the interesting paths (orders, pools, listings) are reached
        tok = rnd.choice(mine_t) if mine_t and rnd.random() < 0.85 else (rnd.choice(toks) if toks else None)
        cols = list(st["collections"])
        own_c = [k for k, c in st["collections"].items() if c["creator"] == w.address]
        col = rnd.choice(own_c) if own_c and rnd.random() < 0.85 else (rnd.choice(cols) if cols else None)
        kinds = {"token_create": 2, "collection_create": 1, "item_mint": 5, "token_transfer": 4, "token_mint": 2,
                 "token_burn": 2, "item_transfer": 3, "item_burn": 1, "listing_create": 6, "listing_cancel": 2,
                 "listing_buy": 5, "auction_create": 4, "auction_bid": 6, "auction_settle": 4, "auction_cancel": 1,
                 "order_place": 14, "order_cancel": 3, "pool_create": 3, "pool_add": 4, "pool_remove": 3,
                 "pool_swap": 12}
        kind = rnd.choices(list(kinds), weights=list(kinds.values()))[0]
        price = rnd.choice([ART // 2, ART, 2 * ART, 3 * ART]) + rnd.choice([0, 0, 3])
        qty = rnd.choice([10, 100, 250, 1_000, 3_333])
        if kind == "token_create":
            n = rnd.randrange(1000)
            return kind, {"name": f"Tok {n}", "symbol": f"T{n}", "decimals": rnd.choice([0, 2, 8, 18]),
                          "supply": rnd.choice([0, 1_000, 10 ** 6, 10 ** 24]), "mintable": rnd.random() < 0.5}, C.TOKEN_CREATE_FEE
        if kind == "collection_create":
            n = rnd.randrange(1000)
            return kind, {"name": f"Col {n}", "symbol": f"C{n}", "royalty_bps": rnd.choice([0, 250, 1000]),
                          "max_supply": rnd.choice([3, 20, 100])}, C.COLLECTION_CREATE_FEE
        if kind in ("token_transfer", "token_mint") and tok:
            return kind, {"asset": tok, "to": other(w).address, "amount": rnd.choice([1, 50, 500, 10 ** 6])}, 0
        if kind == "token_burn" and tok:
            return kind, {"asset": tok, "amount": rnd.choice([1, 5, 100])}, 0
        if kind == "item_mint" and col:
            return kind, {"collection": col, "to": rnd.choice(ws).address, "uri": URI}, C.ITEM_MINT_FEE
        if kind in ("item_transfer", "item_burn") and items_of(w):
            k = rnd.choice(items_of(w))
            c, t = k.split(":")
            return kind, ({"collection": c, "token": int(t), "to": other(w).address} if kind == "item_transfer"
                          else {"collection": c, "token": int(t)}), 0
        if kind == "listing_create":
            if items_of(w) and rnd.random() < 0.6:
                c, t = rnd.choice(items_of(w)).split(":")
                return kind, {"kind": "item", "collection": c, "token": int(t), "price": price}, 0
            if tok:
                return kind, {"kind": "token", "asset": tok, "qty": qty, "price": price}, 0
        if kind in ("listing_cancel", "listing_buy") and st["listings"]:
            lid = rnd.choice(list(st["listings"]))
            return kind, {"listing": lid}, (st["listings"][lid]["price"] if kind == "listing_buy" else 0)
        if kind == "auction_create" and items_of(w):
            c, t = rnd.choice(items_of(w)).split(":")
            return kind, {"collection": c, "token": int(t), "reserve": price, "duration": rnd.randint(6, 12),
                          "min_increment_bps": rnd.choice([0, 500])}, 0
        if kind in ("auction_bid", "auction_settle", "auction_cancel") and st["auctions"]:
            aid = rnd.choice(list(st["auctions"]))
            if kind == "auction_bid":
                a = st["auctions"][aid]
                amt = max(a["reserve"], a["bid"] + rnd.choice([1, a["bid"] // 20 + 1, ART]))
                return kind, {"auction": aid, "amount": amt}, amt
            return kind, {"auction": aid}, 0
        if kind == "order_place" and tok:
            dec = st["tokens"][tok]["decimals"]
            side = rnd.choice(["buy", "sell"])
            p = rnd.choice([ART, 2 * ART, 3 * ART]) + rnd.choice([0, 1])
            q = rnd.choice([10, 100, 1_000, 5_000]) * 10 ** max(dec - 2, 0)
            lock = (-(-(q * p) // 10 ** dec) + C.MAX_FILLS_PER_ORDER) if side == "buy" else 0
            body = {"asset": tok, "side": side, "price": p, "qty": q}
            if rnd.random() < 0.3:
                body["tif"] = rnd.choice(["gtc", "ioc", "post_only"])
            return kind, body, lock
        if kind == "order_cancel" and st["orders"]:
            own = [k for k, o in st["orders"].items() if o["owner"] == w.address] or list(st["orders"])
            return kind, {"order": rnd.choice(own)}, 0
        if kind == "pool_create" and tok:
            art = rnd.choice([5, 20]) * ART
            return kind, {"asset": tok, "token_amount": rnd.choice([1_000, 10_000]), "art": art}, art
        if kind == "pool_add" and st["pools"]:
            a = rnd.choice(list(st["pools"]))
            art = rnd.choice([ART, 5 * ART])
            return kind, {"asset": a, "token_amount": rnd.choice([100, 1_000]), "art": art, "min_lp": 0}, art
        if kind == "pool_remove" and st["pools"]:
            a = rnd.choice(list(st["pools"]))
            return kind, {"asset": a, "lp": rnd.choice([1, 100, 10 ** 4]), "min_token": 0, "min_art": 0}, 0
        if kind == "pool_swap" and st["pools"]:
            a = rnd.choice(list(st["pools"]))
            d = rnd.choice(["buy", "sell"])
            amt = rnd.choice([ART // 10, ART, 2 * ART]) if d == "buy" else rnd.choice([5, 100, 400])
            return kind, {"asset": a, "dir": d, "amount_in": amt, "min_out": rnd.choice([0, 1, 10 ** 9])}, (amt if d == "buy" else 0)
        return None

    def mutate(body, amount):
        body = dict(body)
        r = rnd.random()
        if r < 0.45 and body:
            k = rnd.choice(list(body))
            body[k] = rnd.choice(junk)
        elif r < 0.60:
            body.pop(rnd.choice(list(body)), None) if body else None
        elif r < 0.72:
            body[rnd.choice(mut_keys)] = rnd.choice(junk)
        elif r < 0.84 and body:
            k = rnd.choice(list(body))
            if isinstance(body[k], int) and not isinstance(body[k], bool):
                body[k] += rnd.choice([-1, 1, 10 ** 9])
        else:
            amount = rnd.choice([0, amount + 1, max(amount - 1, 0), 10 ** 9])
        return body, amount

    done = 0
    while done < attempts:
        k = rnd.choices([1, 2, 3], weights=[6, 3, 1])[0]
        senders = rnd.sample(ws, k)
        txs = []
        for w in senders:
            got = candidate_tx(w)
            if got is None:
                continue
            ttype, body, amount = got
            if rnd.random() < 0.38:
                body, amount = mutate(body, amount)
            txs.append(tx_of(w, ttype, body, amount))
        if not txs:
            continue
        done += 1
        offer(txs, rnd.choice(ws))
        if rnd.random() < 0.25:
            offer([], rnd.choice(ws))                     # time passes: expiries, auction ends, ...

    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    out["stats"] = stats
    return out, bc


def main():
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    attempts = int(sys.argv[2]) if len(sys.argv) > 2 else 420
    out, bc = build(seed, attempts)
    name = "golden_chain_assets_fuzz.json" if seed == 7 else f"golden_chain_assets_fuzz_{seed}.json"
    path = os.path.join(ROOT, "docs", name)
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    dst = os.path.join(ROOT, "artcoin-rs", "vectors")
    shutil.copy(path, dst)
    print("wrote", path, os.path.getsize(path), "bytes;", len(out["blocks"]), "blocks,", len(out["rejects"]),
          "refused;", "types accepted:", dict(sorted(out["stats"]["types"].items())))
    print("assets:", bc.assets.counts(), "custody_art:", bc.assets.custody_art())


if __name__ == "__main__":
    main()
