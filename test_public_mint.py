"""Rules v6: public mint, batch mint, batch item transfer, token multisend, and chained actions in the mempool
(docs/21-assets.md sections 5, 5a, 4). The golden chain (tools/gen_asset_golden.py) checks the same rules against the Rust core."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.assets import check_invariants
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.units import art_to_artoshi
from artcoin.wallet.wallet import Wallet

ART = 10 ** 8
URI = "ipfs://bafy"


class Env:
    def __init__(self):
        RegtestConfig.apply()
        self.bc = Blockchain(testnet=True)
        self.a, self.b, self.c = Wallet("a"), Wallet("b"), Wallet("c")
        for _ in range(3):
            self.mine()
        for w in (self.b, self.c):
            self.ok(self.a.create_tx(self.bc, w.address, 50.0))

    def mine(self):
        ok, msg = self.bc.submit_block(mine_instant(self.bc, self.a.address))
        assert ok, msg
        assert check_invariants(self.bc.assets) == []

    def ok(self, tx):
        ok, msg = self.bc.add_transaction(tx)
        assert ok, msg
        self.mine()
        assert tx.tx_hash() in {t.tx_hash() for t in self.bc.chain[-1].transactions}, "not mined"
        return tx

    def no(self, tx, why):
        ok, msg = self.bc.add_transaction(tx)
        assert not ok and why in msg, msg
        return msg

    def act(self, w, t, payload, amount=0):
        return w.asset_tx(self.bc, t, payload, amount)

    def collection(self, w=None, **kw):
        w = w or self.a
        p = {"name": "Drops", "symbol": "DRP", "max_supply": 10, "base_uri": "ipfs://drops/"} | kw
        return self.ok(self.act(w, "collection_create", p)).tx_hash()[:16]


@pytest.fixture
def env():
    return Env()


def sale(col, **kw):
    return {"collection": col, "open": True, "price": 2 * ART, "start": 0, "end": 0, "per_address": 3, "per_tx": 2} | kw


def test_public_mint_pays_the_creator_and_numbers_items(env):
    col = env.collection(provenance="ab" * 32)
    assert env.bc.assets.t["collections"][col]["provenance"] == "ab" * 32
    env.ok(env.act(env.a, "collection_sale", sale(col)))
    before = env.bc.utxo.get_balance(env.a.address)
    tx = env.ok(env.act(env.b, "public_mint", {"collection": col, "qty": 2}, 4 * ART))
    # the creator receives the whole price (no protocol fee); alice also mined the block: count only the payout
    reward = env.bc.chain[-1].transactions[0].amount
    assert env.bc.utxo.get_balance(env.a.address) - before == 4 * ART + reward
    items = env.bc.assets.t["items"]
    assert items[f"{col}:1"] == {"owner": env.b.address, "uri": "ipfs://drops/1.json", "sha256": ""}
    assert items[f"{col}:2"]["uri"] == "ipfs://drops/2.json"
    assert env.bc.assets.t["pmints"] == {f"{col}:{env.b.address}": 2}
    assert tx.amount == 4 * ART


def test_public_mint_limits(env):
    col = env.collection(max_supply=4)
    env.no(env.act(env.b, "public_mint", {"collection": col, "qty": 1}, 2 * ART), "Invalid public_mint payload")   # no sale yet
    env.ok(env.act(env.a, "collection_sale", sale(col)))
    env.no(env.act(env.b, "public_mint", {"collection": col, "qty": 1}, 2 * ART - 1), "exactly")
    env.no(env.act(env.b, "public_mint", {"collection": col, "qty": 3}, 6 * ART), "qty must be 1-2")
    env.no(env.act(env.b, "public_mint", {"collection": col, "qty": 0}, 0), "Invalid public_mint payload")
    env.ok(env.act(env.b, "public_mint", {"collection": col, "qty": 2}, 4 * ART))
    env.no(env.act(env.b, "public_mint", {"collection": col, "qty": 2}, 4 * ART), "Mint limit per address")
    env.ok(env.act(env.b, "public_mint", {"collection": col, "qty": 1}, 2 * ART))
    env.no(env.act(env.c, "public_mint", {"collection": col, "qty": 2}, 4 * ART), "Not enough items left")
    env.ok(env.act(env.c, "public_mint", {"collection": col, "qty": 1}, 2 * ART))
    assert env.bc.assets.t["collections"][col]["minted"] == 4


def test_sale_window_and_closing(env):
    col = env.collection()
    h = env.bc.height
    env.ok(env.act(env.a, "collection_sale", sale(col, start=h + 5, price=0)))
    env.no(env.act(env.b, "public_mint", {"collection": col, "qty": 1}), "not started")
    h = env.bc.height
    env.ok(env.act(env.a, "collection_sale", sale(col, price=0, end=h + 3)))           # a free mint, ends soon
    env.ok(env.act(env.b, "public_mint", {"collection": col, "qty": 1}))
    while env.bc.height + 1 < h + 3:
        env.mine()
    env.no(env.act(env.b, "public_mint", {"collection": col, "qty": 1}), "ended")
    env.ok(env.act(env.a, "collection_sale", {"collection": col, "open": False}))
    assert "sale" not in env.bc.assets.t["collections"][col]
    env.no(env.act(env.a, "collection_sale", {"collection": col, "open": False}), "no public mint")


@pytest.mark.parametrize("change, why", [
    ({"per_tx": C.MAX_MINT_PER_TX + 1}, "per_tx"), ({"per_tx": 0}, "per_tx"), ({"price": -1}, "price"),
    ({"start": -1}, "start"), ({"end": 1}, "start / end"), ({"per_address": -1}, "per_address"),
    ({"price": "1"}, "integers"), ({"extra": 1}, "Invalid collection_sale payload"),
])
def test_sale_values_are_checked(env, change, why):
    col = env.collection()
    env.no(env.act(env.a, "collection_sale", sale(col, **change)), why)


def test_sale_needs_creator_base_uri_and_open_collection(env):
    col = env.collection()
    env.no(env.act(env.b, "collection_sale", sale(col)), "Only the creator")
    bare = env.collection(base_uri="", name="Bare", symbol="BARE")
    env.no(env.act(env.a, "collection_sale", sale(bare)), "base_uri")
    shut = env.collection(mintable=False, name="Shut", symbol="SHUT")
    env.no(env.act(env.a, "collection_sale", sale(shut)), "closed")
    env.no(env.act(env.a, "collection_sale", {"collection": col, "open": "yes"}), "open must be")


def test_batch_mint_and_its_memo_limit(env):
    col = env.collection(max_supply=100)
    items = [{"to": env.b.address, "uri": f"{URI}/{i}/" + "x" * 60} for i in range(60)]
    memo_len = len(json.dumps({"collection": col, "items": items}))
    assert memo_len > 4096                       # longer than any other action may carry
    env.ok(env.act(env.a, "item_mint_batch", {"collection": col, "items": items}))
    assert env.bc.assets.t["collections"][col]["minted"] == 60
    assert env.bc.assets.t["items"][f"{col}:60"]["uri"] == items[59]["uri"]
    env.no(env.act(env.a, "item_mint_batch", {"collection": col, "items": items * 2}), "items must be a list of 1-100")
    env.no(env.act(env.a, "item_mint_batch", {"collection": col, "items": []}), "items must be")
    env.no(env.act(env.b, "item_mint_batch", {"collection": col, "items": items[:1]}), "Only the creator")
    env.no(env.act(env.a, "item_mint_batch", {"collection": col, "items": [items[0], {"to": env.b.address, "uri": "http://x"}]}),
           "Invalid uri")
    env.no(env.act(env.a, "item_mint_batch", {"collection": col, "items": [items[0]] * 100}), "Not enough items left")
    # a non-batch action keeps the 4,096-character limit
    env.no(env.act(env.a, "token_create", {"name": "x" * 5000, "symbol": "X", "decimals": 0, "supply": 1, "mintable": False}),
           "Memo too long")


def test_batch_transfer(env):
    col = env.collection()
    env.ok(env.act(env.a, "item_mint_batch", {"collection": col, "items": [{"to": env.a.address, "uri": URI}] * 3}))
    env.no(env.act(env.a, "item_transfer_batch", {"items": [{"collection": col, "token": 1, "to": env.b.address},
                                                            {"collection": col, "token": 1, "to": env.c.address}]}), "twice")
    env.no(env.act(env.b, "item_transfer_batch", {"items": [{"collection": col, "token": 1, "to": env.c.address}]}), "Not your")
    env.no(env.act(env.a, "item_transfer_batch", {"items": [{"collection": col, "token": 1, "to": env.a.address}]}), "recipient")
    env.ok(env.act(env.a, "item_transfer_batch", {"items": [{"collection": col, "token": 1, "to": env.b.address},
                                                            {"collection": col, "token": 3, "to": env.c.address}]}))
    owners = {k: v["owner"] for k, v in env.bc.assets.t["items"].items()}
    assert owners == {f"{col}:1": env.b.address, f"{col}:2": env.a.address, f"{col}:3": env.c.address}


def test_multisend(env):
    tok = env.ok(env.a.token_create_tx(env.bc, "Air", "AIR", 0, 1000)).tx_hash()[:16]
    env.no(env.act(env.a, "token_multisend", {"asset": tok, "outputs": [{"to": env.b.address, "amount": 999},
                                                                         {"to": env.c.address, "amount": 2}]}), "Insufficient")
    env.no(env.act(env.a, "token_multisend", {"asset": tok, "outputs": [{"to": env.b.address, "amount": 0}]}), "Invalid amount")
    env.ok(env.act(env.a, "token_multisend", {"asset": tok, "outputs": [{"to": env.b.address, "amount": 10},
                                                                         {"to": env.c.address, "amount": 5},
                                                                         {"to": env.b.address, "amount": 1}]}))
    st = env.bc.assets
    assert (st.bal(tok, env.a.address), st.bal(tok, env.b.address), st.bal(tok, env.c.address)) == (984, 11, 5)


def test_one_address_can_queue_several_actions(env):
    col = env.collection(max_supply=50)
    txs = []
    for i in range(5):                                   # five mints in a row, none confirmed yet
        tx = env.act(env.a, "item_mint", {"collection": col, "to": env.a.address, "uri": f"{URI}/{i}"})
        ok, msg = env.bc.add_transaction(tx)
        assert ok, msg
        txs.append(tx)
    env.mine()
    assert {t.tx_hash() for t in txs} <= {t.tx_hash() for t in env.bc.chain[-1].transactions}
    assert env.bc.assets.t["collections"][col]["minted"] == 5


def test_a_queued_action_is_checked_on_the_state_its_predecessors_leave(env):
    col = env.collection(max_supply=2)
    for i in range(2):
        assert env.bc.add_transaction(env.act(env.a, "item_mint", {"collection": col, "to": env.a.address, "uri": URI}))[0]
    env.no(env.act(env.a, "item_mint", {"collection": col, "to": env.a.address, "uri": URI}), "fully minted")
    env.mine()
    assert env.bc.assets.t["collections"][col]["minted"] == 2


def test_allowlist_mint():
    """Rules v10: a sale with an allowlist (Merkle root) takes only addresses with a valid proof."""
    from artcoin.assets_cli import allowlist_tree
    from test_assets import Env
    e = Env()
    a, b, c = e.alice, e.bob, e.carol
    cid = e.new_collection(a, "WL", "WL", max_supply=10, base_uri="ipfs://wl/")
    root, proofs = allowlist_tree([b.address, a.address, e.miner.address])
    sale = {"collection": cid, "open": True, "price": 0, "start": 0, "end": 0, "per_address": 0, "per_tx": 2}
    e.reject(a.asset_tx(e.bc, "collection_sale", dict(sale, allowlist="AB" * 32)))
    e.step([a.asset_tx(e.bc, "collection_sale", dict(sale, allowlist=root))])
    assert "allowlist" in e.reject(c.asset_tx(e.bc, "public_mint", {"collection": cid, "qty": 1}))
    assert "allowlist" in e.reject(c.asset_tx(e.bc, "public_mint", {"collection": cid, "qty": 1, "proof": proofs[b.address]}))
    e.step([b.asset_tx(e.bc, "public_mint", {"collection": cid, "qty": 2, "proof": proofs[b.address]})])
    assert e.bc.assets.t["items"][f"{cid}:2"]["owner"] == b.address
    e.step([a.asset_tx(e.bc, "collection_sale", sale)])                     # public phase: no allowlist
    e.step([c.asset_tx(e.bc, "public_mint", {"collection": cid, "qty": 1})])
