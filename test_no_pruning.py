""" pruning corrupted the chain (finding 32), so it is refused; the default configuration keeps indices consistent."""
import os, sys
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from artcoin.core.regtest import mine_instant
from artcoin.core.blockchain import Blockchain
from artcoin.wallet.wallet import Wallet


def test_pruning_is_refused():
    with pytest.raises(ValueError, match="pruning is not supported"):
        Blockchain(testnet=True, prune_blocks=20)


def test_block_indices_stay_consistent_past_the_old_pruning_threshold(monkeypatch):
    from artcoin.core import constants as C
    monkeypatch.setattr(C, "INITIAL_DIFFICULTY", 0)       # other test modules change the global constants; PoW off for this one
    # the old code truncated `chain` once len > prune_blocks + CHECKPOINT_INTERVAL (20 + 100 here)
    bc = Blockchain(testnet=True); w = Wallet("np")
    for _ in range(130):
        ok, msg = bc.submit_block(mine_instant(bc, w.address)); assert ok, msg
    assert bc.height == 130 and bc.chain[0].index == 0
    assert all(b.index == i for i, b in enumerate(bc.chain))
