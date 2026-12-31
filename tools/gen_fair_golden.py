"""Writes docs/golden_chain_fair.json: a PoW-mined chain that exercises the fair mint (token_fair_create / _mint /
_close / _unlock, rules v11) and app_fee with real signed transactions, plus INVALID blocks that the Python node
rejects (each for the rule it is named after). The Rust core must accept every block, reject every invalid one, leave
its state untouched by a rejected block and reproduce the state hash after every block.

Usage: python3 tools/gen_fair_golden.py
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
from artcoin.core.assets import check_invariants, custody_holder
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction
from artcoin.core.state_hash import state_hash, state_view
from artcoin.wallet.wallet import Wallet
from gen_golden_chain import mine, params as base_params

ZERO = "0" * 64
ART = 10 ** 8
FEE = 300_000
APP_FEE_HEIGHT, FAIR_HEIGHT = 6, 9      # in the order of the mainnet: names, app fees, then the assets with the fair mint


def wallet(name):
    return Wallet(name, _entropy=hashlib.sha256(b"fair-golden-" + name.encode()).digest()[:16])


def build():
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    C.LAUNCH_TIMESTAMP = 0
    C.COINBASE_MATURITY = 1
    C.ASSETS_ACTIVATION_HEIGHT = FAIR_HEIGHT
    C.ARTNAMES_ACTIVATION_HEIGHT = 3
    C.ARTNFT_TRANSFER_HEIGHT = 3
    C.FAIR_MINT_ACTIVATION_HEIGHT, C.APP_FEE_ACTIVATION_HEIGHT = FAIR_HEIGHT, APP_FEE_HEIGHT
    bc = Blockchain(testnet=True)
    alice, bob, carol, dave = (wallet(n) for n in ("alice", "bob", "carol", "dave"))
    C.GRANTS_ADDRESS = dave.address
    wallets = {w.address: w for w in (alice, bob, carol, dave)}
    nonce = {w.address: 0 for w in wallets.values()}
    out = {"stage": "fair", "params": base_params() | {
        "ASSETS_ACTIVATION_HEIGHT": C.ASSETS_ACTIVATION_HEIGHT, "ARTNAMES_ACTIVATION_HEIGHT": C.ARTNAMES_ACTIVATION_HEIGHT,
        "ARTNFT_TRANSFER_HEIGHT": C.ARTNFT_TRANSFER_HEIGHT, "FAIR_MINT_ACTIVATION_HEIGHT": FAIR_HEIGHT, "APP_FEE_ACTIVATION_HEIGHT": APP_FEE_HEIGHT},
        "testnet": True, "chain_id": bc.chain_id, "genesis_hash": bc.chain[0].hash, "blocks": [], "rejects": []}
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

    def pay_to(w, to, amount):
        n = max(nonce[w.address], bc.account_nonces[w.address]) + 1
        nonce[w.address] = n
        tx = Transaction(sender=w.address, recipient=to.address, amount=amount, fee=FEE, nonce=n,
                         timestamp=clock["ts"] + 20, public_key=w.public_key_hex, chain_id=bc.chain_id)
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

    def bad_block(name, txs, bad, why, miner=None):
        cand = candidate(txs, miner or alice)
        for b in (bad if isinstance(bad, list) else [bad]):
            cand.transactions.append(b)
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

    def fair(**kw):
        p = {"name": "Ordi", "symbol": "ORDI", "decimals": 0, "per_mint": 1000, "mints": 10, "price": 0, "per_tx": 5,
             "per_block": 10, "per_address": 0, "start": 0, "end": 0}
        p.update(kw)
        return p

    # money for everybody
    good_block([], alice)
    good_block([], bob)
    good_block([pay_to(alice, carol, 20 * ART), pay_to(bob, dave, 20 * ART)], carol)
    good_block([])
    # before the activation height: refused
    bad_block("fair_create_before_activation", [], act(alice, "token_fair_create", fair()), "not active before block")
    af = {"to": dave.address, "amount": ART // 10}
    early = {"name": "early", "years": 1, "app_fee": af}
    bad_block("app_fee_before_activation", [], act(alice, "name_register", early, C.ARTNAME_PRICE_5 + ART // 10),
              "app_fee is not active")
    good_block([])
    # an app fee on an ArtName as soon as its own height is reached; it opens nothing else early
    good_block([act(alice, "name_register", early, C.ARTNAME_PRICE_5 + ART // 10)])
    assert bc.height == APP_FEE_HEIGHT
    bad_block("app_fee_does_not_open_the_assets", [], act(alice, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0,
              "supply": 10, "mintable": False, "app_fee": af}, ART // 10), "not active before block")
    bad_block("app_fee_does_not_open_the_fair_mint", [], act(alice, "token_fair_create", {**fair(), "app_fee": af}, ART // 10),
              "not active before block")
    while bc.height + 1 < FAIR_HEIGHT:
        good_block([])

    # 1. a free mint, with an app fee on the deploy
    t_free = act(alice, "token_fair_create", {**fair(), "app_fee": af}, ART // 10)
    good_block([t_free])
    free = t_free.tx_hash()[:16]
    good_block([act(bob, "token_fair_mint", {"asset": free, "qty": 5}),
                act(carol, "token_fair_mint", {"asset": free, "qty": 3, "app_fee": af}, ART // 10)])
    bad_block("fair_mint_over_per_tx", [], act(bob, "token_fair_mint", {"asset": free, "qty": 6}), "Invalid")
    bad_block("fair_mint_lots_left", [], act(bob, "token_fair_mint", {"asset": free, "qty": 3}), "Not enough lots left")
    bad_block("creator_token_mint", [], act(alice, "token_mint", {"asset": free, "to": alice.address, "amount": 1}),
              "not mintable")
    good_block([act(dave, "token_fair_mint", {"asset": free, "qty": 2})])           # sold out
    assert bc.assets.t["fair"][free]["done"]
    bad_block("fair_mint_after_sold_out", [], act(bob, "token_fair_mint", {"asset": free, "qty": 1}), "over")

    # 2. a paid mint with a pool reserve, a locked premine and limits
    h = bc.height
    t_paid = act(bob, "token_fair_create", fair(name="Cats", symbol="CATS", mints=6, per_tx=2, per_block=3,
                                                per_address=4, price=ART, premine=2000, premine_unlock=h + 8,
                                                pool_tokens=3000, pool_bps=5000))
    good_block([t_paid])
    paid = t_paid.tx_hash()[:16]
    assert bc.assets.bal(paid, custody_holder(paid)) == 5000
    bad_block("pool_before_fair_end", [], act(bob, "pool_create", {"asset": paid, "token_amount": 1, "art": ART}, ART),
              "opens when its fair mint ends")
    bad_block("fair_mint_wrong_amount", [], act(carol, "token_fair_mint", {"asset": paid, "qty": 1}, ART // 2),
              "must burn exactly")
    bad_block("fair_mint_over_per_block", [act(carol, "token_fair_mint", {"asset": paid, "qty": 2}, 2 * ART)],
              act(dave, "token_fair_mint", {"asset": paid, "qty": 2}, 2 * ART), "mint limit")
    good_block([act(carol, "token_fair_mint", {"asset": paid, "qty": 2}, 2 * ART),
                act(dave, "token_fair_mint", {"asset": paid, "qty": 1}, ART)])
    good_block([act(carol, "token_fair_mint", {"asset": paid, "qty": 2}, 2 * ART)])
    bad_block("fair_mint_per_address", [], act(carol, "token_fair_mint", {"asset": paid, "qty": 1}, ART), "per address")
    bad_block("unlock_too_early", [], act(bob, "token_fair_unlock", {"asset": paid}), "locked")
    bad_block("unlock_not_creator", [], act(carol, "token_fair_unlock", {"asset": paid}), "Only the creator")
    # a burn during the mint keeps the unminted lots
    good_block([act(carol, "token_burn", {"asset": paid, "amount": 500})])
    good_block([act(dave, "token_fair_mint", {"asset": paid, "qty": 1, "app_fee": af}, ART + ART // 10)])  # sold out
    assert paid in bc.assets.t["pools"] and bc.assets.t["fair"][paid]["done"]
    good_block([act(dave, "pool_swap", {"asset": paid, "dir": "buy", "amount_in": ART // 2, "min_out": 1,
                                        "app_fee": af}, ART // 2 + ART // 10)])
    while bc.height + 1 < h + 8:
        good_block([])
    good_block([act(bob, "token_fair_unlock", {"asset": paid})])

    # 3. a mint that ends early: anybody closes it, the reserve is scaled
    h = bc.height
    t_end = act(carol, "token_fair_create", fair(name="Dogs", symbol="DOGS", mints=10, per_mint=100, price=ART,
                                                 pool_tokens=1000, pool_bps=10_000, end=h + 4))
    good_block([t_end])
    end = t_end.tx_hash()[:16]
    good_block([act(alice, "token_fair_mint", {"asset": end, "qty": 5}, 5 * ART)])
    bad_block("close_before_end", [], act(dave, "token_fair_close", {"asset": end}), "not ended")
    while bc.height + 1 < h + 4:
        good_block([])
    bad_block("mint_after_end", [], act(dave, "token_fair_mint", {"asset": end, "qty": 1}, ART), "ended")
    good_block([act(dave, "token_fair_close", {"asset": end})])
    assert bc.assets.t["pools"][end]["token"] == 500
    bad_block("close_twice", [], act(dave, "token_fair_close", {"asset": end}), "already over")

    # 4. a tiny reserve is burned and its ART paid to the creator
    h = bc.height
    t_tiny = act(dave, "token_fair_create", fair(name="Tiny", symbol="TINY", mints=10, per_mint=1, price=1,
                                                 pool_tokens=1, pool_bps=10_000, end=h + 3))
    good_block([t_tiny])
    tiny = t_tiny.tx_hash()[:16]
    good_block([act(alice, "token_fair_mint", {"asset": tiny, "qty": 1}, 1)])
    while bc.height + 1 < h + 3:
        good_block([])
    good_block([act(bob, "token_fair_close", {"asset": tiny})])
    assert tiny not in bc.assets.t["pools"]

    # 5. invalid deploys and app fees
    bad_block("creator_share_above_half", [], act(alice, "token_fair_create", fair(name="Big", symbol="BIG",
              premine=6000, pool_tokens=5000, pool_bps=5000, price=ART)), "at most 50")
    bad_block("reserve_without_price", [], act(alice, "token_fair_create", fair(name="Res", symbol="RES",
              pool_tokens=10, pool_bps=100)), "pool reserve")
    bad_block("per_block_zero", [], act(alice, "token_fair_create", fair(name="Zero", symbol="ZRO", per_block=0)),
              "per_block")
    bad_block("unlock_without_premine", [], act(alice, "token_fair_create", fair(name="Lock", symbol="LCK",
              premine_unlock=bc.height + 50)), "premine_unlock")
    bad_block("app_fee_not_allowed", [], act(alice, "token_transfer", {"asset": free, "to": bob.address, "amount": 1,
              "app_fee": af}, ART // 10), "Invalid")
    bad_block("app_fee_bad_recipient", [], act(alice, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0,
              "supply": 10, "mintable": False, "app_fee": {"to": "nobody", "amount": 5}}, 5), "Invalid")
    bad_block("app_fee_amount_mismatch", [], act(alice, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0,
              "supply": 10, "mintable": False, "app_fee": af}, 1), "must burn exactly")

    # 6. app fees on other actions: a classic token, an ArtName, a buy order
    t_pln = act(alice, "token_create", {"name": "Plain", "symbol": "PLN", "decimals": 0, "supply": 1000,
                                        "mintable": False, "app_fee": af}, ART // 10)
    good_block([t_pln, act(carol, "name_register", {"name": "fairy", "years": 1, "app_fee": af},
                           C.ARTNAME_PRICE_5 + ART // 10)])
    pln = t_pln.tx_hash()[:16]
    from artcoin.core import orderbook
    d = {"asset": pln, "side": "buy", "price": ART // 100, "qty": 10, "expires": 0}
    good_block([act(bob, "order_place", {**d, "app_fee": af}, orderbook.place_amount(bc, d) + ART // 10)])
    good_block([act(alice, "order_place", {"asset": pln, "side": "sell", "price": ART // 100, "qty": 10, "expires": 0})])
    out["final_state_hash"] = state_hash(bc)
    out["final_state_view"] = state_view(bc)
    return out, bc


def main():
    out, bc = build()
    path = os.path.join(ROOT, "docs", "golden_chain_fair.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    dst = os.path.join(ROOT, "artcoin-rs", "vectors")
    shutil.copy(path, dst)
    print("wrote", path, os.path.getsize(path), "bytes;", len(out["blocks"]), "blocks,", len(out["rejects"]),
          "invalid variants; fair:", len(bc.assets.t["fair"]), "pools:", len(bc.assets.t["pools"]))


if __name__ == "__main__":
    main()
