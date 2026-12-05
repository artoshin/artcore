"""ArtCoin — Unit tests: blockchain, security, UTXO

amounts are now int artoshi (1 ART = ARTOSHI artoshi) everywhere in
the ledger, matching the rest of the determinism work -- literals below
were updated from raw ART floats to artoshi ints accordingly.
"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction, merkle_root
from artcoin.core.security import validate_timestamp, CheckpointManager, verify_coinbase_amount
from artcoin.core.utxo import UTXOSet
from artcoin.core.units import ARTOSHI, art_to_artoshi
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner


# ── Fixtures ──────────────────────────────────────────────────────
def make_chain_with_blocks(n=2):
    bc = Blockchain()
    w  = Wallet("miner")
    m  = ArtMiner(w.address, verbose=False)
    for _ in range(n):
        cand = bc.create_candidate(w.address)
        res  = m.mine(cand, bc.difficulty, max_nonce=500_000)
        if res: bc.submit_block(res)
    return bc, w


# ── Blockchain core ───────────────────────────────────────────────
def test_genesis_block():
    bc = Blockchain()
    assert bc.height == 0
    assert bc.chain[0].index == 0
    assert bc.is_valid()

def test_mine_and_submit():
    bc, w = make_chain_with_blocks(1)
    assert bc.height == 1
    assert bc.is_valid()

def test_balance_after_mining():
    bc, w = make_chain_with_blocks(1)
    bal = bc.get_balance(w.address)
    assert bal > 0

def test_utxo_matches_balance():
    bc, w = make_chain_with_blocks(2)
    utxo_bal  = bc.utxo.get_balance(w.address)
    chain_bal = bc.get_balance(w.address)
    assert abs(utxo_bal - chain_bal) < 1000   # < 0.00001 ART, int artoshi tolerance

def test_chain_validity():
    bc, w = make_chain_with_blocks(2)
    assert bc.is_valid()

def test_tamper_detection():
    bc, w = make_chain_with_blocks(2)
    bc.chain[1].transactions[0].amount += 9999
    assert not bc.is_valid()


# ── Transaction ───────────────────────────────────────────────────
def test_add_transaction():
    bc, w = make_chain_with_blocks(1)
    w2 = Wallet("bob")
    tx = w.create_tx(bc, w2.address, 1.0, fee=0.01)
    ok, msg = bc.add_transaction(tx)
    assert ok, msg


def test_double_spend_prevention():
    bc, w = make_chain_with_blocks(1)
    w2 = Wallet("bob")
    tx1 = w.create_tx(bc, w2.address, 1.0)
    bc.add_transaction(tx1)
    # Attempt to add the identical tx again
    ok, msg = bc.add_transaction(tx1)
    assert not ok  # duplicate

def test_insufficient_balance():
    bc = Blockchain()
    w  = Wallet("poor")
    w2 = Wallet("bob")
    tx = w.create_tx(bc, w2.address, 99999.0)
    ok, _ = bc.add_transaction(tx)
    assert not ok

def test_dust_attack_prevention():
    bc, w = make_chain_with_blocks(1)
    w2 = Wallet("bob")
    tx = w.create_tx(bc, w2.address, 0.00000001)  # too small (1 artoshi)
    ok, msg = bc.add_transaction(tx)
    assert not ok
    assert "too small" in msg

def test_rbf_replace():
    bc, w = make_chain_with_blocks(1)
    w2 = Wallet("bob")
    n = bc.account_nonces[w.address] + 1
    tx1 = Transaction(sender=w.address, recipient=w2.address,
                      amount=art_to_artoshi(1.0), fee=art_to_artoshi(0.001),
                      nonce=n, public_key=w.public_key_hex, chain_id=bc.chain_id)
    tx1.signature = w.sign(tx1.tx_hash())
    bc.add_transaction(tx1)
    # RBF: bump the fee (needs a >=10% increase)
    tx2 = Transaction(sender=w.address, recipient=w2.address,
                      amount=art_to_artoshi(1.0), fee=art_to_artoshi(0.002),
                      nonce=n, public_key=w.public_key_hex, chain_id=bc.chain_id)
    tx2.signature = w.sign(tx2.tx_hash())
    ok, msg = bc.add_transaction(tx2)
    assert ok, msg
    assert "RBF" in msg


# ── Security: Timestamp ───────────────────────────────────────────
def test_future_timestamp_rejected():
    ok, msg = validate_timestamp(
        block_ts=int(time.time()) + 10_000,
        prev_ts=int(time.time()) - 600,
        last_11_timestamps=[])
    assert not ok

def test_valid_timestamp_accepted():
    ok, msg = validate_timestamp(
        block_ts=int(time.time()),
        prev_ts=int(time.time()) - 600,
        last_11_timestamps=[int(time.time()) - i*600 for i in range(11)])
    assert ok

def test_median_past_time():
    # Reject a timestamp below the median
    past = [int(time.time()) - i*600 for i in range(11)]
    ok, msg = validate_timestamp(
        block_ts=past[-1] - 1,  # below the median
        prev_ts=past[0] - 600,
        last_11_timestamps=past)
    assert not ok


# ── Security: Checkpoint ─────────────────────────────────────────
def test_checkpoint_valid():
    cm = CheckpointManager()
    cm.HARDCODED[100] = "abc123"      # a release checkpoint
    ok, _ = cm.verify(100, "abc123")
    assert ok

def test_checkpoint_tamper():
    cm = CheckpointManager()
    cm.HARDCODED[100] = "abc123"
    ok, _ = cm.verify(100, "HACKED")
    assert not ok

def test_reorg_blocked_before_checkpoint():
    cm = CheckpointManager()
    cm.HARDCODED[100] = "abc"
    assert not cm.can_reorg_to(50)
    assert cm.can_reorg_to(150)


# ── Security: Inflation guard ─────────────────────────────────────
def test_inflation_guard_ok():
    bc, w = make_chain_with_blocks(0)
    cand = bc.create_candidate(w.address)
    m = ArtMiner(w.address, verbose=False)
    res = m.mine(cand, bc.difficulty, max_nonce=500_000)
    if res:
        ok, msg = verify_coinbase_amount(res, bc.block_reward(1), 0)
        assert ok

def test_inflation_guard_blocks_excess():
    from artcoin.core.models import Block, Transaction
    bc, w = make_chain_with_blocks(0)
    # Inflate the coinbase (9,999,999 ART -- obviously way too much)
    fake_cb = Transaction(sender="0"*64, recipient=w.address,
                          amount=art_to_artoshi(9_999_999), fee=0, nonce=0,
                          tx_type="coinbase")
    from artcoin.core.models import merkle_root as mr
    fake_block = Block(index=1, transactions=[fake_cb],
                       previous_hash=bc.last_block.hash,
                       timestamp=int(time.time()), nonce=0,
                       miner=w.address, difficulty=1,
                       merkle_root=mr([fake_cb.tx_hash()]))
    fake_block.hash = fake_block.compute_hash()
    ok, msg = verify_coinbase_amount(fake_block, bc.block_reward(1), 0)
    assert not ok


# ── UTXO Set ─────────────────────────────────────────────────────
def test_utxo_add_and_balance():
    us = UTXOSet()
    us.add("tx1", 0, "alice", 50 * ARTOSHI, 1)
    assert us.get_balance("alice") == 50 * ARTOSHI

def test_utxo_spend():
    us = UTXOSet()
    us.add("tx1", 0, "alice", 50 * ARTOSHI, 1)
    us.spend("tx1", 0)
    assert us.get_balance("alice") == 0

def test_utxo_double_spend():
    us = UTXOSet()
    us.add("tx1", 0, "alice", 50 * ARTOSHI, 1)
    us.spend("tx1", 0)
    result = us.spend("tx1", 0)  # a second time
    assert result is None

def test_utxo_rebuild():
    bc, w = make_chain_with_blocks(2)
    us2 = UTXOSet()
    us2.rebuild_from_chain(bc.chain)
    bal1 = bc.utxo.get_balance(w.address)
    bal2 = us2.get_balance(w.address)
    assert abs(bal1 - bal2) < 1000   # int artoshi tolerance


# ── Merkle ───────────────────────────────────────────────────────
def test_merkle_single():
    import hashlib
    h = merkle_root([hashlib.sha256(b'abc').hexdigest()])
    assert len(h) == 64

def test_merkle_tamper():
    h1 = merkle_root(["tx1","tx2"])
    h2 = merkle_root(["tx1","tx3"])
    assert h1 != h2

def test_merkle_order_matters():
    h1 = merkle_root(["tx1","tx2"])
    h2 = merkle_root(["tx2","tx1"])
    assert h1 != h2


if __name__ == "__main__":
    import subprocess
    subprocess.run(["python","-m","pytest",__file__,"-v"])
