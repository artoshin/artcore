"""ArtCoin -- ArtMiner unit tests (Step 6 coverage gap)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig
from artcoin.miner.miner import ArtMiner
from artcoin.wallet.wallet import Wallet


def _regtest_chain():
    """difficulty=0 must actually land on bc.difficulty too, so
    RegtestConfig.apply() is required -- otherwise m.mine(cand,0,..)
    succeeds but bc.submit_block() rejects it against bc.difficulty=4
    (a bug hidden in my early tests: submit_block()'s result went
    unchecked, so it silently failed while the test still looked 'green')."""
    RegtestConfig.apply()
    return Blockchain(testnet=True)


def test_mine_succeeds_at_difficulty_zero():
    RegtestConfig.apply()
    bc = _regtest_chain()
    w  = Wallet("m")
    cand = bc.create_candidate(w.address)
    m = ArtMiner(w.address)
    result = m.mine(cand, 0, max_nonce=10)
    assert result is not None
    assert result.hash == result.compute_hash()

def test_mine_returns_none_when_exhausted():
    """Too-hard difficulty + a low max_nonce -> must return None (not crash)."""
    bc = _regtest_chain()
    w  = Wallet("m")
    cand = bc.create_candidate(w.address)
    m = ArtMiner(w.address)
    result = m.mine(cand, difficulty=64, max_nonce=20)   # nearly impossibly hard
    assert result is None

def test_mine_updates_stats():
    bc = _regtest_chain()
    w  = Wallet("m")
    m = ArtMiner(w.address)
    cand = bc.create_candidate(w.address)
    m.mine(cand, 0, max_nonce=10)
    stats = m.get_stats()
    assert stats["total_blocks"] == 1
    assert stats["total_hashes"] >= 1
    assert stats["hashrate"] >= 0
    assert stats["best_art_score"] >= 0

def test_mine_multiple_blocks_accumulates_stats():
    bc = _regtest_chain()
    w  = Wallet("m")
    m = ArtMiner(w.address)
    for _ in range(3):
        cand = bc.create_candidate(w.address)
        # To avoid colliding with the MTP (median-time-past) rule across
        # rapid iterations, force the timestamp at least 1 second ahead of
        # the previous block (same principle as regtest.mine_instant()).
        cand.timestamp = max(cand.timestamp, bc.last_block.timestamp + 1)
        res = m.mine(cand, 0, max_nonce=10)
        assert res is not None
        ok, msg = bc.submit_block(res)
        assert ok, msg
    assert m.get_stats()["total_blocks"] == 3
    assert bc.height == 3

def test_reset_stats_zeroes_counters():
    bc = _regtest_chain()
    w  = Wallet("m")
    m = ArtMiner(w.address)
    cand = bc.create_candidate(w.address)
    m.mine(cand, 0, max_nonce=10)
    assert m.get_stats()["total_blocks"] == 1
    m.reset_stats()
    stats = m.get_stats()
    assert stats["total_blocks"] == 0
    assert stats["total_hashes"] == 0
    assert stats["best_art_score"] == 0

def test_mine_verbose_does_not_crash(capsys):
    bc = _regtest_chain()
    w  = Wallet("m")
    m = ArtMiner(w.address, verbose=True)
    cand = bc.create_candidate(w.address)
    result = m.mine(cand, 0, max_nonce=10)
    assert result is not None
    out = capsys.readouterr().out
    assert "Nonce" in out

def test_mine_verbose_prints_failure_message(capsys):
    bc = _regtest_chain()
    w  = Wallet("m")
    m = ArtMiner(w.address, verbose=True)
    cand = bc.create_candidate(w.address)
    result = m.mine(cand, difficulty=64, max_nonce=5)
    assert result is None
    out = capsys.readouterr().out
    assert "not found" in out

def test_get_stats_miner_address_truncated():
    w = Wallet("m")
    m = ArtMiner(w.address)
    stats = m.get_stats()
    assert stats["miner"].endswith("...")
    assert len(stats["miner"]) == 23   # 20 + "..."

def test_best_score_tracks_maximum_across_blocks():
    bc = _regtest_chain()
    w  = Wallet("m")
    m = ArtMiner(w.address)
    scores = []
    for _ in range(5):
        cand = bc.create_candidate(w.address)
        cand.timestamp = max(cand.timestamp, bc.last_block.timestamp + 1)
        res = m.mine(cand, 0, max_nonce=10)
        ok, msg = bc.submit_block(res)
        assert ok, msg
        scores.append(res.art_score["total"])
    assert m.get_stats()["best_art_score"] == round(max(scores), 4)
