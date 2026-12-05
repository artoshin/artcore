"""A poisoned mempool entry must not stop block production forever."""
import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
from artcoin.core.regtest import RegtestConfig
from artcoin.core.blockchain import Blockchain
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import create_node


def _wait_until(pred, timeout=10.0, interval=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if pred(): return True
        time.sleep(interval)
    return pred()


def test_evict_pending_removes_tx_by_hash_prefix():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True); a = Wallet("a"); b = Wallet("b")
    from artcoin.core.regtest import mine_instant
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, a.address))[0]
    tx = a.create_tx(bc, b.address, 1.0, fee=0.01)
    assert bc.add_transaction(tx)[0]
    assert bc.evict_pending("abc") == 0                      # too short: refused
    assert bc.evict_pending(tx.tx_hash()[:12]) == 1
    assert bc.pending_tx == []


def test_mining_loop_recovers_when_a_pool_entry_makes_every_block_invalid():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True); w = Wallet("m"); b = Wallet("b")
    from artcoin.core.regtest import mine_instant
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    tx = w.create_tx(bc, b.address, 1.0, fee=0.01)
    assert bc.add_transaction(tx)[0]
    bad = tx.tx_hash()[:12]

    real_submit = bc.submit_block
    def poisoned_submit(block, *a, **k):                     # the node refuses any block carrying that tx
        if any(t.tx_hash().startswith(bad) for t in block.transactions):
            return False, f"Invalid transaction {bad}: Duplicate transaction"
        return real_submit(block, *a, **k)
    bc.submit_block = poisoned_submit

    state = {"active": True}
    app, p2p, syncer, sync_fn, mining_loop = create_node([bc], set(), w, ArtMiner(w.address, verbose=False), state, testnet=True)
    h0 = bc.height
    t = threading.Thread(target=mining_loop, daemon=True); t.start()
    try:
        assert _wait_until(lambda: bc.height >= h0 + 2, timeout=15.0), f"chain stayed stuck at {bc.height}"
        assert all(not x.tx_hash().startswith(bad) for x in bc.pending_tx)
    finally:
        state["active"] = False; t.join(timeout=3)
