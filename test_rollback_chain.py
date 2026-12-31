"""tools/rollback_chain.py: a stopped node's chain rolled back to a block, from the newest anchor, state as a fresh replay."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig
from artcoin.core.state_hash import state_hash
from artcoin.wallet.wallet import Wallet
from test_reorg_anchors import _mine
import importlib.util

spec = importlib.util.spec_from_file_location("rollback_chain", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "rollback_chain.py"))
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)


def test_rollback_keeps_the_chain_up_to_the_block_and_its_state(tmp_path, monkeypatch):
    RegtestConfig.apply()
    monkeypatch.setattr(C, "COINBASE_MATURITY", 1)
    db = str(tmp_path / "chain.db")
    a = Blockchain(testnet=True, db_path=db)
    fresh = Blockchain(testnet=True)
    m, u = Wallet("rb-m"), Wallet("rb-u")
    for i in range(240):
        txs = [m.create_tx(a, u.address, 1.0, fee=0.001)] if i > 3 and i % 7 == 0 else []
        blk = _mine(a, m.address, txs)
        if blk.index <= 200:
            assert fresh.submit_block(blk)[0]
    a.flush_state()
    a.store.close()
    RegtestConfig.apply()
    monkeypatch.setattr(C, "COINBASE_MATURITY", 1)
    from artcoin.core import testnet as T
    monkeypatch.setattr(T.TestnetConfig, "apply", staticmethod(lambda: None))      # (keep the regtest constants)
    rb.main(["--db", db, "--to", "200", "--testnet", "--yes"])
    b = Blockchain.open_db(db, testnet=True)
    assert b.height == 200 and b.chain[-1].hash == fresh.chain[-1].hash
    assert state_hash(b) == state_hash(fresh)
    assert any(f.startswith("chain.db.bad-") for f in os.listdir(tmp_path))
    _mine(b, m.address)                                 # and it goes on from there
    b.store.close()
