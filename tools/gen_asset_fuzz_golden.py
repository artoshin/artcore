"""Writes docs/golden_chain_assets_fuzz.json: a DIFFERENTIAL FUZZ of the native asset rules.

Random, state-driven asset transactions are generated (valid-looking ones, and the same ones with a field
mutated to a hostile / boundary value, a wrong amount, a wrong sender ...). Each attempt is put into a PoW-mined
block and offered to the Python node:
  * accepted -> the block is recorded as a normal block together with the state hash after it;
  * refused  -> the block is recorded as an invalid variant (and the state must not have changed).
The Rust core must reach exactly the same verdict for every block and the same state hash after every accepted
block. Python is the oracle; nothing about the outcome is decided by hand.

`wide` adds the vaults (multisig, locks, HTLC), fair mints, ArtNames, multisends, batches and app fees.

Usage: python3 tools/gen_asset_fuzz_golden.py [seed] [attempts] [wide [output file]]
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


def build(seed=7, attempts=420, wide=False):
    rnd = random.Random(seed)
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.LAUNCH_TIMESTAMP = 0
    C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # golden vectors use fixed old timestamps
    C.ASSETS_ACTIVATION_HEIGHT = 4
    if wide:
        C.FAIR_MINT_ACTIVATION_HEIGHT = C.APP_FEE_ACTIVATION_HEIGHT = C.ARTNAMES_ACTIVATION_HEIGHT = C.ARTNFT_TRANSFER_HEIGHT = 4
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
        art_before = bc.utxo.total_supply() + bc.assets.custody_art()
        rec = copy.deepcopy(cand.to_dict())
        ok, msg = bc.submit_block(cand)
        if ok:
            assert check_invariants(bc.assets) == [], check_invariants(bc.assets)
            # money is never created: only the coinbase adds any (fees and burned amounts leave)
            limit = art_before + rec["transactions"][0]["amount"] - sum(t["fee"] for t in rec["transactions"][1:])
            assert bc.utxo.total_supply() + bc.assets.custody_art() <= limit, "ART out of nothing"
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

    secrets = {}

    def wide_tx(w):
        toks = [k for k in st["tokens"] if bc.assets.bal(k, w.address) > 0]
        tok = rnd.choice(toks) if toks and rnd.random() < 0.5 else ""
        amt = rnd.choice([1, 50, 700]) if tok else rnd.choice([1, 1_000, ART // 3, 2 * ART])
        asset = {"asset": tok} if tok else {}
        carry = 0 if tok else amt
        h = len(bc.chain)
        kind = rnd.choice(["msig_create", "msig_deposit", "msig_deposit", "msig_propose", "msig_propose", "msig_approve", "msig_approve",
                           "msig_cancel", "lock_create", "lock_create", "lock_claim", "lock_claim", "htlc_create", "htlc_create",
                           "htlc_claim", "htlc_refund", "art_multisend", "token_multisend", "item_mint_batch", "token_fair_create",
                           "token_fair_mint", "token_fair_mint", "token_fair_mint", "token_fair_mint", "token_fair_close",
                           "token_fair_unlock", "name_register", "name_renew", "name_transfer", "name_set_primary", "name_list",
                           "collection_sale", "public_mint", "swap_fee", "pool_fair"])
        if kind == "msig_create":
            own = [x.address for x in rnd.sample(ws, rnd.randint(2, 4))]
            return kind, {"owners": own, "threshold": rnd.randint(1, len(own))}, 0
        if kind == "msig_deposit" and st["msigs"]:
            return kind, {"msig": rnd.choice(list(st["msigs"])), "amount": amt, **asset}, carry
        if kind == "msig_propose" and st["msigs"]:
            m = rnd.choice(list(st["msigs"]))
            have = st["msigs"][m]["art"]
            return kind, {"msig": m, "to": rnd.choice(ws).address, "amount": rnd.choice([amt, max(have, 1), have + 1]) if not tok else amt, **asset}, 0
        if kind in ("msig_approve", "msig_cancel") and st["mprops"]:
            return kind, {"proposal": rnd.choice(list(st["mprops"]))}, 0
        if kind == "lock_create":
            a = h + rnd.randint(-5, 5)
            e = max(a, h + 1) + rnd.randint(0, 25)
            return kind, {"to": rnd.choice(ws).address, "amount": amt, "start": a, "end": e, "cliff": rnd.randint(a, e), **asset}, carry
        if kind == "lock_claim" and st["locks"]:
            mine_ = [k for k, v in st["locks"].items() if v["to"] == w.address] or list(st["locks"])
            return kind, {"lock": rnd.choice(mine_)}, 0
        if kind == "htlc_create":
            pre = f"{rnd.getrandbits(256):064x}"
            hh = hashlib.sha256(bytes.fromhex(pre)).hexdigest()
            secrets[hh] = pre
            return kind, {"to": rnd.choice(ws).address, "amount": amt, "hash": hh, "timeout": h + rnd.randint(1, 15), **asset}, carry
        if kind in ("htlc_claim", "htlc_refund") and st["htlcs"]:
            x = rnd.choice(list(st["htlcs"]))
            if kind == "htlc_refund":
                return kind, {"htlc": x}, 0
            return kind, {"htlc": x, "preimage": secrets[st["htlcs"][x]["hash"]] if rnd.random() < 0.8 else "00" * 32}, 0
        if kind in ("art_multisend", "token_multisend"):
            outs = [{"to": x.address, "amount": rnd.choice([1, 10, 999])} for x in rnd.sample(ws, rnd.randint(1, 4)) if x is not w]
            if kind == "art_multisend":
                return kind, {"outputs": outs}, sum(o["amount"] for o in outs)
            if tok:
                return kind, {"asset": tok, "outputs": outs}, 0
        own_c = [k for k, c in st["collections"].items() if c["creator"] == w.address]
        if kind == "item_mint_batch" and own_c:
            return kind, {"collection": rnd.choice(own_c), "items": [{"to": rnd.choice(ws).address, "uri": URI} for _ in range(rnd.randint(1, 4))]}, C.ITEM_MINT_FEE
        if kind == "collection_sale" and own_c:
            return kind, {"collection": rnd.choice(own_c), "open": True, "price": rnd.choice([0, ART // 7]), "start": 0, "end": rnd.choice([0, h + 20]),
                          "per_address": rnd.choice([0, 3]), "per_tx": 2}, 0
        sale = [k for k, c in st["collections"].items() if "sale" in c]
        if kind == "public_mint" and sale:
            c, q = rnd.choice(sale), rnd.randint(1, 2)
            return kind, {"collection": c, "qty": q}, st["collections"][c]["sale"]["price"] * q
        if kind == "token_fair_create":
            n, pool = rnd.randrange(1000), rnd.random() < 0.6
            body = {"name": f"Fair {n}", "symbol": f"F{n}", "decimals": 0, "per_mint": rnd.choice([10, 1_000]), "mints": rnd.choice([4, 9, 15]),
                    "price": rnd.choice([ART // 10, ART // 3]), "per_tx": 3, "per_block": 5, "per_address": rnd.choice([0, 6]), "start": 0,
                    "end": rnd.choice([0, h + 12, h + 30])}
            total = body["per_mint"] * body["mints"]
            if rnd.random() < 0.6:
                body.update(premine=total // 5, premine_unlock=rnd.choice([0, h + 15]))
            if pool:
                body.update(pool_tokens=total // 4, pool_bps=rnd.choice([1, 5_000, 10_000]))
            return kind, body, C.TOKEN_CREATE_FEE
        fair = [k for k, f in st["fair"].items() if not f["done"]] or list(st["fair"])
        if kind == "token_fair_mint" and fair:
            f, q = rnd.choice(fair), rnd.randint(1, 3)
            return kind, {"asset": f, "qty": q}, st["fair"][f]["price"] * q
        if kind in ("token_fair_close", "token_fair_unlock") and st["fair"]:
            return kind, {"asset": rnd.choice(list(st["fair"]))}, 0
        if kind == "pool_fair" and st["fair"]:                    # somebody opens the pool before the mint does
            return "pool_create", {"asset": rnd.choice(list(st["fair"])), "token_amount": 10, "art": ART}, ART
        nm = rnd.choice(["alpha", "beta-long", "gamma7", "delta-name"])
        if kind in ("name_register", "name_renew"):
            from artcoin.core.names import yearly_price
            y = rnd.randint(1, 3)
            return kind, {"name": nm, "years": y}, yearly_price(nm) * y
        if kind == "name_transfer":
            return kind, {"name": nm, "to": other(w).address}, 0
        if kind == "name_set_primary":
            return kind, {"name": rnd.choice([nm, ""])}, 0
        if kind == "name_list":
            return "listing_create", {"kind": "name", "name": nm, "price": ART, "expires": h + 20}, 0
        if kind == "swap_fee" and st["pools"]:
            fee = {"to": other(w).address, "amount": rnd.choice([1, 777])}
            return "pool_swap", {"asset": rnd.choice(list(st["pools"])), "dir": "buy", "amount_in": ART // 4, "min_out": 1, "app_fee": fee}, ART // 4 + fee["amount"]
        return None

    def candidate_tx(w):
        if wide and rnd.random() < 0.07:                      # the other actions, with anything in their memos
            v = lambda: rnd.choice(junk + [w.address, other(w).address])
            kind, keys = rnd.choice([
                ("stake", ("validator", "amount")), ("unstake", ("validator", "amount")), ("validator_commission", ("bps",)),
                ("validator_set_name", ("name",)), ("validator_register", ("burn", "lock", "name")), ("nft_merge", ("nfts",)),
                ("gov_propose", ("feature", "action", "title")), ("gov_vote", ("proposal", "choice")), ("claim", ("amount",)),
                ("validator_exit", ("x",)), ("shield_deposit", ("denom", "pk")), ("spool_deposit", ("validator", "denom", "pk")),
                ("spool_withdraw", ("validator", "denom", "ring", "image", "to", "rfee", "c0", "s")),
                ("shield_withdraw", ("denom", "ring", "image", "to", "rfee", "c0", "s")),
                ("validator_slash", ("kind", "validator", "height", "a", "b", "lock"))])
            return kind, {k: v() for k in keys}, rnd.choice([0, 1, ART, C.VALIDATOR_BURN, C.MAX_SUPPLY])
        if wide and rnd.random() < 0.65:
            return wide_tx(w)
        return base_tx(w)

    def base_tx(w):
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
                          "supply": rnd.choice([0, 1_000, 10 ** 6, 10 ** 24] + ([C.MAX_TOKEN_SUPPLY] * 3 if wide else [])), "mintable": rnd.random() < 0.5}, C.TOKEN_CREATE_FEE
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
            if wide and rnd.random() < 0.6:               # several numbers of one action at their limits together
                for k in [x for x in body if isinstance(body[x], int) and not isinstance(body[x], bool)]:
                    if rnd.random() < 0.7:
                        body[k] = rnd.choice(big)
                return body, rnd.choice([amount, *(v for v in body.values() if isinstance(v, int) and 0 <= v <= C.MAX_SUPPLY)])
            if isinstance(body[k], int) and not isinstance(body[k], bool):
                body[k] += rnd.choice([-1, 1, 10 ** 9])
        else:
            amount = rnd.choice([0, amount + 1, max(amount - 1, 0), 10 ** 9])
        return body, amount

    big = [2 ** 127 - 1, 2 ** 127, -2 ** 127, -2 ** 127 - 1, 2 ** 126, 10 ** 38, C.MAX_TOKEN_SUPPLY, C.MAX_TOKEN_SUPPLY - 1, C.MAX_TOKEN_SUPPLY * 10,
           C.MAX_SUPPLY, C.MAX_SUPPLY - 1, C.MAX_PRICE, 2 ** 63, 2 ** 64 - 1]
    if wide:
        junk.extend(big)                                  # the edges of the 128-bit integers and of every limit
        mut_keys.extend(["msig", "owners", "threshold", "proposal", "lock", "start", "end", "cliff", "htlc", "hash", "preimage", "timeout",
                         "outputs", "per_mint", "mints", "premine", "pool_tokens", "pool_bps", "years", "app_fee"])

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
    wide = len(sys.argv) > 3 and sys.argv[3] == "wide"
    out, bc = build(seed, attempts, wide)
    if len(sys.argv) > 4:
        with open(sys.argv[4], "w") as f:
            json.dump(out, f, separators=(",", ":"))
        print(seed, "accepted", out["stats"]["accepted"], "refused", out["stats"]["rejected"], dict(sorted(out["stats"]["types"].items())))
        return
    name = "golden_chain_assets_wide.json" if wide else "golden_chain_assets_fuzz.json" if seed == 7 else f"golden_chain_assets_fuzz_{seed}.json"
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
