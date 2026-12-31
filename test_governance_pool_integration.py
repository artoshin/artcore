"""ArtCoin -- Governance & mining-pool Blockchain-level integration tests.

Governance/MiningPool existed as fully-tested standalone modules
but were never actually wired into Blockchain -- no way to use them from
the CLI, REST API, or anywhere else. This file tests the new wrapper
methods that bridge them (ART-float internals) into the real int-artoshi
ledger, the same pattern used for validator/registry.py.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.units import art_to_artoshi
from artcoin.wallet.wallet import Wallet


def _funded_chain():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("proposer")
    for _ in range(6):                     # past GOV_START_HEIGHT (regtest: 5)
        bc.submit_block(mine_instant(bc, w.address))
    return bc, w


# -- Governance (on-chain: propose / vote are signed txs, the chain finalizes) --

from artcoin.core.regtest import do_action


def test_start_pool_and_join():
    bc, w = _funded_chain()
    ok, msg = bc.start_mining_pool(w.address, fee_pct=0.02)
    assert ok, msg
    ok2, msg2 = bc.start_mining_pool(w.address)   # start it a second time -- reject
    assert not ok2

    miner1 = Wallet("m1")
    ok3, msg3 = bc.pool_join(miner1.address)
    assert ok3, msg3


def test_pool_actions_fail_without_pool():
    bc, w = _funded_chain()
    ok, msg = bc.pool_join("someone")
    assert not ok
    assert bc.pool_distribute(1000) is None


def test_pool_distribute_returns_artoshi_amounts():
    bc, w = _funded_chain()
    bc.start_mining_pool(w.address)
    m1, m2 = Wallet("m1"), Wallet("m2")
    bc.pool_join(m1.address); bc.pool_join(m2.address)
    bc.pool_submit_share(m1.address, "01" * 32)      # every accepted share counts 1 (member weights are ignored)
    bc.pool_submit_share(m1.address, "02" * 32)
    bc.pool_submit_share(m2.address, "03" * 32)

    payouts = bc.pool_distribute(art_to_artoshi(100))
    assert isinstance(payouts, dict)
    assert all(isinstance(v, int) for v in payouts.values())
    assert payouts[m1.address] > payouts[m2.address]   # 2:1 ratio
    assert w.address in payouts   # pool fee


# -- Persistence round-trip (governance + pool survive save/load) --------------

def test_save_load_preserves_governance_and_pool(tmp_path):
    bc, w = _funded_chain()
    assert do_action(bc, w.address, w.propose_tx(bc, "Persisted proposal"))[0]
    bc.start_mining_pool(w.address)
    m1 = Wallet("m1")
    bc.pool_join(m1.address)

    path = str(tmp_path / "chain.json")
    bc.save(path)
    bc2 = Blockchain.load(path, testnet=True)

    assert len(bc2.governance.proposals) == 1
    prop = next(iter(bc2.governance.proposals.values()))
    assert prop["title"] == "Persisted proposal" and bc2.governance.view() == bc.governance.view()
    assert bc2.mining_pool is not None
    assert m1.address in bc2.mining_pool.members
    assert bc2.store is None   # load() -- no SQLite attached, no AttributeError


def test_open_db_preserves_governance_and_pool(tmp_path):
    RegtestConfig.apply()
    db_path = str(tmp_path / "chain.db")
    bc2 = Blockchain(testnet=True, db_path=db_path)
    w = Wallet("dbowner")
    for _ in range(6):
        bc2.submit_block(mine_instant(bc2, w.address))
    assert do_action(bc2, w.address, w.propose_tx(bc2, "DB-persisted", "desc"))[0]
    bc2.start_mining_pool(w.address)
    other_miner = Wallet("other")
    bc2.submit_block(mine_instant(bc2, other_miner.address))   # the snapshot gets written
    bc2.close()

    bc3 = Blockchain.open_db(db_path, testnet=True)
    assert len(bc3.governance.proposals) == 1
    assert bc3.mining_pool is not None
    # store was restored, so mining the next block raises no AttributeError
    ok, msg = bc3.submit_block(mine_instant(bc3, w.address))
    assert ok, msg
