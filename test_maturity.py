"""Newly minted money (coinbase, claim) cannot be spent for COINBASE_MATURITY blocks."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.state_hash import state_view
from artcoin.core.utxo import UTXOSet
from artcoin.wallet.wallet import Wallet

ART = 10 ** 8


def _chain(maturity):
    RegtestConfig.apply()
    C.COINBASE_MATURITY = maturity
    return Blockchain(testnet=True)


def test_a_coinbase_is_locked_until_the_maturity_block():
    bc = _chain(3)
    m, r = Wallet("m"), Wallet("r")
    assert bc.submit_block(mine_instant(bc, m.address))[0]               # block 1: coinbase of 1
    assert bc.get_balance(m.address) == 0 and bc.get_immature(m.address) > 0
    tx = m.create_tx(bc, r.address, 1.0, fee=0.001)
    ok, msg = bc.add_transaction(tx)
    assert not ok and "Insufficient" in msg                              # mempool: refused
    assert bc.submit_block(mine_instant(bc, Wallet("x").address))[0]     # block 2
    assert bc.get_balance(m.address) == 0                                # still locked (spendable in block 4)
    assert bc.submit_block(mine_instant(bc, Wallet("x").address))[0]     # block 3
    assert bc.get_balance(m.address) > 0 and bc.get_immature(m.address) == 0     # next block = 4 = 1 + 3
    ok, msg = bc.add_transaction(m.create_tx(bc, r.address, 1.0, fee=0.001))
    assert ok, msg
    blk = mine_instant(bc, Wallet("x").address)
    assert bc.submit_block(blk)[0] and bc.get_balance(r.address) == ART


def test_a_block_that_spends_immature_money_is_invalid():
    """The mempool is not the only line of defence: a block carrying such a transaction is refused by validation."""
    bc = _chain(5)
    m, r = Wallet("m"), Wallet("r")
    assert bc.submit_block(mine_instant(bc, m.address))[0]
    mature_bc = _chain(1)                                                # a node with another rule builds the transaction
    assert mature_bc.submit_block(mine_instant(mature_bc, m.address))[0]
    tx = m.create_tx(mature_bc, r.address, 1.0, fee=0.001)
    C.COINBASE_MATURITY = 5
    bc.pending_tx = [tx]                                                 # bypass the mempool check
    cand = bc.create_candidate(Wallet("x").address)
    assert not any(t.tx_hash() == tx.tx_hash() for t in cand.transactions)    # not even selected
    blk = mine_instant(bc, Wallet("x").address)
    blk.transactions.append(tx)
    from artcoin.core.models import merkle_root
    blk.merkle_root = merkle_root([t.tx_hash() for t in blk.transactions])
    blk.hash = blk.compute_hash()
    ok, msg = bc.submit_block(blk)
    assert not ok and "Insufficient" in msg


def test_change_of_a_mature_mint_is_spendable_at_once_and_other_outputs_never_lock():
    u = UTXOSet()
    C.COINBASE_MATURITY = 10
    u.add("cb", 0, "a", 50, 1, mint=True)
    u.add("pay", 0, "a", 7, 2)                                           # an ordinary output: always spendable
    assert u.get_spendable("a", 5) == 7 and u.immature("a", 5) == 50
    assert u.get_spendable("a", 11) == 57                                # 1 + 10 = 11: matured
    u._deduct("a", 10, 11, ref="t1")                                     # FIFO: the (now mature) mint first, 40 change back
    assert u.get_balance("a") == 47
    assert u.immature("a", 11) == 0 and u.get_spendable("a", 11) == 47   # the change is an ordinary output
    # an immature mint is skipped, the mature output after it pays
    u.add("cb2", 0, "a", 100, 20, mint=True)
    u._deduct("a", 5, 21, ref="t2")
    assert u.immature("a", 21) == 100 and u.get_balance("a") == 142


def test_the_mint_flag_survives_a_snapshot_and_is_part_of_the_state_view():
    bc = _chain(3)
    m = Wallet("m")
    for _ in range(2):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    rows = [r for r in state_view(bc)["utxo"] if r[2] == m.address]
    assert rows and all(len(r) == 6 and r[5] == 1 for r in rows)         # minted outputs carry the marker
    clone = UTXOSet.from_dict(bc.utxo.to_dict())
    assert clone.immature(m.address, 3) == bc.utxo.immature(m.address, 3) > 0
    assert clone.get_spendable(m.address, 4) == bc.utxo.get_spendable(m.address, 4)


def test_the_balance_of_an_address_reports_what_is_still_maturing():
    bc = _chain(4)
    m = Wallet("m")
    for _ in range(2):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    assert bc.get_balance(m.address) == 0
    assert bc.get_immature(m.address) == bc.utxo.get_balance(m.address) > 0


def test_the_address_endpoint_reports_the_maturing_amount():
    from artcoin.network.node import create_node
    bc = _chain(4)
    m = Wallet("m")
    for _ in range(2):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    out = create_node([bc], set(), m, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    info = app.test_client().get(f"/address/{m.address}").get_json()
    assert info["balance"] == 0 and info["breakdown"]["immature"] == bc.utxo.get_balance(m.address) > 0
    assert info["breakdown"]["utxo"] == info["breakdown"]["immature"]
