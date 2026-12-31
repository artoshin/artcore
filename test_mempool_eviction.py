"""A waiting transaction that a new block made impossible must leave the mempool.

Testnet finding: two buyers sent `listing_buy` for the same listing; the first got the item, the second transaction stayed
in the mempool for ever (it can never confirm). Because an address may have only one waiting action, the losing buyer could
not send any other action again. After every block the node now drops a sender's first waiting transaction when the new
state refuses it, together with that sender's later waiting transactions (mempool policy, not consensus).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.units import art_to_artoshi
from artcoin.wallet.wallet import Wallet


def _mine(bc, who):
    ok, msg = bc.submit_block(mine_instant(bc, who.address))
    assert ok, msg


def _setup():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    alice, bob, carol = Wallet("alice"), Wallet("bob"), Wallet("carol")
    for _ in range(3):
        _mine(bc, alice)
    for w in (bob, carol):
        assert bc.add_transaction(alice.create_tx(bc, w.address, 20.0))[0]
        _mine(bc, alice)
    tx = alice.collection_create_tx(bc, "Race", "RACE")
    assert bc.add_transaction(tx)[0]
    _mine(bc, alice)
    col = tx.tx_hash()[:16]
    tx = alice.item_mint_tx(bc, col, alice.address, "ipfs://x/1.json")
    assert bc.add_transaction(tx)[0]
    _mine(bc, alice)
    price = art_to_artoshi(5)
    tx = alice.listing_create_tx(bc, price, collection=col, token=1)
    assert bc.add_transaction(tx)[0]
    _mine(bc, alice)
    return bc, alice, bob, carol, col, tx.tx_hash()[:16], price


def test_losing_buyer_is_not_stuck_after_the_race():
    bc, alice, bob, carol, col, listing, price = _setup()
    assert bc.add_transaction(bob.listing_buy_tx(bc, listing, price))[0]
    assert bc.add_transaction(carol.listing_buy_tx(bc, listing, price))[0]     # both looked valid when sent
    _mine(bc, alice)
    owner = bc.assets.get("items", f"{col}:1")["owner"]
    assert owner in (bob.address, carol.address)
    loser = carol if owner == bob.address else bob
    assert not [t for t in bc.pending_tx if t.sender == loser.address], "the losing buy stayed in the mempool"
    ok, msg = bc.add_transaction(loser.collection_create_tx(bc, "Next", "NEXT"))     # the loser can act again
    assert ok, msg


def test_only_the_doomed_transaction_goes():
    bc, alice, bob, carol, col, listing, price = _setup()
    assert bc.add_transaction(bob.listing_buy_tx(bc, listing, price))[0]
    blk = mine_instant(bc, alice.address)                 # the block holds bob's buy only
    assert bc.add_transaction(carol.listing_buy_tx(bc, listing, price))[0]
    keep = alice.create_tx(bc, bob.address, 1.0)          # still valid, just not in this block
    assert bc.add_transaction(keep)[0]
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    assert bc.assets.get("items", f"{col}:1")["owner"] == bob.address
    assert not [t for t in bc.pending_tx if t.sender == carol.address]
    assert any(t.tx_hash() == keep.tx_hash() for t in bc.pending_tx), "a still-valid waiting transfer was dropped"


def test_valid_waiting_actions_are_kept():
    bc, alice, bob, carol, col, listing, price = _setup()
    blk = mine_instant(bc, alice.address)
    tx = carol.collection_create_tx(bc, "Mine", "MINE")
    assert bc.add_transaction(tx)[0]
    assert bc.submit_block(blk)[0]
    assert any(t.tx_hash() == tx.tx_hash() for t in bc.pending_tx)
