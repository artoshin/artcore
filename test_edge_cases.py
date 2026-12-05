"""ArtCoin -- Consensus edge-case tests (Step 5)

Integration tests covering reorg, checkpoints, cross-block double-spend,
and replace-chain validation -- these catch bugs that only surface from
multi-block interactions, which are hard to test at the unit level.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet


def _fresh_chain():
    RegtestConfig.apply()
    return Blockchain(testnet=True)


def _mine(bc, addr, n=1):
    for _ in range(n):
        blk = mine_instant(bc, addr)
        ok, msg = bc.submit_block(blk)
        assert ok, msg


# -- Cross-block double-spend -----------------------------------------------

def test_double_spend_across_blocks_rejected():
    """
    Naive double-spend: after tx1 is confirmed in a block, an attempt to
    include the exact same tx1 again in a different block should be
    rejected (checks that replay/double-spend protection works across
    real chain blocks -- not just within a single block).
    """
    bc = _fresh_chain()
    w  = Wallet("alice"); w2 = Wallet("bob")
    _mine(bc, w.address, 1)

    tx = w.create_tx(bc, w2.address, 1.0, fee=0.001)
    ok, msg = bc.add_transaction(tx)
    assert ok, msg
    _mine(bc, w.address, 1)   # tx gets confirmed

    # Attempt to resubmit the exact same tx
    ok2, msg2 = bc.add_transaction(tx)
    assert not ok2
    assert "Replay" in msg2 or "Duplicate" in msg2 or "already" in msg2


def test_double_spend_two_different_tx_same_funds():
    """
    The same sender sends two different tx (different recipients) from the
    same balance -- both should never confirm at once. The second one
    either replaces the first (same nonce, RBF) or is rejected for
    insufficient balance.
    """
    bc = _fresh_chain()
    w  = Wallet("alice"); w2 = Wallet("bob"); w3 = Wallet("carol")
    _mine(bc, w.address, 1)

    bal = bc.get_balance(w.address)
    from artcoin.core.units import artoshi_to_art
    whole_balance_art = float(artoshi_to_art(bal))

    tx1 = w.create_tx(bc, w2.address, whole_balance_art * 0.9, fee=0.001)
    ok1, msg1 = bc.add_transaction(tx1)
    assert ok1, msg1

    # Different tx from the same balance (same nonce -> either RBF or reject)
    tx2 = w.create_tx(bc, w3.address, whole_balance_art * 0.9, fee=0.001)
    tx2.nonce = tx1.nonce   # exact same nonce -- both should never confirm
    tx2.signature = w.sign(tx2.tx_hash())
    ok2, msg2 = bc.add_transaction(tx2)
    # No higher RBF fee, so it can't replace -- rejected as a duplicate nonce
    assert not ok2 or "RBF" in msg2


# -- Reorg / checkpoint protection --------------------------------------------

def test_reorg_deeper_than_the_finality_depth_is_rejected(monkeypatch):
    """ ONE finality rule. A competing chain whose common ancestor is more than MAX_REORG_DEPTH blocks below our tip is
    never accepted, however much work it has; exactly at the depth it is.
    """
    from artcoin.core import constants as C
    monkeypatch.setattr(C, "MAX_REORG_DEPTH", 3)
    mine_a, mine_b = Wallet("miner-a"), Wallet("miner-b")

    def fork(shared, extra):
        a = _fresh_chain(); _mine(a, mine_a.address, 8)              # our chain: blocks 0..8 (len 9)
        b = _fresh_chain()
        for blk in a.chain[1:shared + 1]:                           # share blocks 1..shared, then diverge
            ok, msg = b.submit_block(blk); assert ok, msg
        _mine(b, mine_b.address, extra)
        return a, [x.to_dict() for x in b.chain]

    a, cand = fork(shared=5, extra=5)          # fork point = block 6 = len(9) - depth(3): allowed
    ok, msg = a.try_replace_chain(cand)
    assert ok, msg
    a, cand = fork(shared=4, extra=6)          # fork point = block 5 < 6: finality
    ok, msg = a.try_replace_chain(cand)
    assert not ok and "finality" in msg, msg


def test_checkpoint_manager_blocks_deep_reorg_directly():
    """Pure unit test of CheckpointManager.can_reorg_to()."""
    from artcoin.core.security import CheckpointManager
    cm = CheckpointManager()
    cm.HARDCODED[1000] = "abc"*21 + "a"      # a release checkpoint
    assert not cm.can_reorg_to(500)     # before the checkpoint -- blocked
    assert cm.can_reorg_to(1000)        # exactly at the checkpoint -- allowed
    assert cm.can_reorg_to(1500)        # after the checkpoint -- allowed


# -- Orphan chain (multiple out-of-order blocks) -------------------------------

def test_multiple_orphans_resolve_in_order():
    """When 3 blocks arrive out of order, they must all eventually link up in the right order."""
    bc_src = _fresh_chain()
    w = Wallet("miner")
    blocks = []
    for _ in range(4):
        blk = mine_instant(bc_src, w.address)
        ok, msg = bc_src.submit_block(blk)
        assert ok, msg
        blocks.append(blk)

    bc = _fresh_chain()
    # blocks[0] is the first block after genesis -- feed the remaining 3 in reverse order
    ok0, _ = bc.submit_block(blocks[0])
    assert ok0
    ok3, msg3 = bc.submit_block(blocks[3])   # the last one arrives first -> orphan
    assert not ok3 and msg3 == "Orphan block"
    ok2, msg2 = bc.submit_block(blocks[2])   # the middle one -- also an orphan
    assert not ok2 and msg2 == "Orphan block"
    ok1, msg1 = bc.submit_block(blocks[1])   # once the parent arrives, the whole chain should link up
    assert ok1, msg1
    # Cascading resolve: blocks[1] -> blocks[2] -> blocks[3] should all link
    # up automatically in sequence, ending with all 4 blocks on the chain.
    assert bc.height == 4, f"orphan chain resolve incomplete: height={bc.height}"


# -- BIP34-style coinbase hash-collision regression (Step 6) -------------------

def test_coinbase_transactions_never_collide_across_blocks():
    """
    regression test: coinbase tx nonce used to be FIXED at 0, so two
    coinbase tx with the same amount to the same address, in different
    blocks (especially with regtest instant-mining producing many blocks
    per second), produced the identical tx_hash() -- COLLIDING in the UTXO
    set (a dict key collision) and silently WIPING OUT the previous
    block's reward (exactly Bitcoin's historical BIP34 issue).
    """
    bc = _fresh_chain()
    w = Wallet("sameminer")
    for _ in range(10):
        blk = mine_instant(bc, w.address)
        ok, msg = bc.submit_block(blk)
        assert ok, msg

    coinbase_hashes = [
        tx.tx_hash() for blk in bc.chain[1:] for tx in blk.transactions
        if tx.tx_type == "coinbase"
    ]
    assert len(coinbase_hashes) == len(set(coinbase_hashes)), \
        "coinbase tx hashes collided -- UTXO wipeout risk!"

    # The critical guarantee: after mining 10 blocks, NO MONEY WENT MISSING
    expected_total = sum(bc.block_reward(i) for i in range(1, 11))
    assert bc.get_balance(w.address) == expected_total


# -- Difficulty retarget: proportional adjustment (Step: user-reported fast blocks) --

# (difficulty tests moved to test_difficulty.py -- ASERT replaced the 2016-block retarget)
