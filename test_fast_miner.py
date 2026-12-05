"""The node's built-in miner and the standalone miner use the same fast nonce search."""
import sys, os, time, random, importlib.util
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.difficulty import compact_from_bits
from artcoin.core.models import Block
from artcoin.core.poaw import meets_difficulty
from artcoin.core.regtest import RegtestConfig
from artcoin.miner import fastpow
from artcoin.miner.miner import ArtMiner
from artcoin.wallet.wallet import Wallet
import pytest


@pytest.fixture(autouse=True)
def _pure_python_search(monkeypatch):
    """These tests describe the pure-Python search (its chunk size, its speed relative to the standalone miner). The
    Rust accelerator has its own parity / speed tests in test_rust_parity.py."""
    monkeypatch.setattr(fastpow, "HAVE_RUST", False)


def _standalone():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artcoin", "miner", "standalone.py")
    spec = importlib.util.spec_from_file_location("standalone_miner_fast", p)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


MINER = Wallet("fixed-miner").address       # ONE address: every block built below must have an identical header


def _block(bits, index=5, ts=1_792_000_123):
    return Block(index=index, transactions=[], previous_hash="ef" * 32, merkle_root="12" * 32,
                 timestamp=ts, nonce=0, miner=MINER, difficulty=compact_from_bits(bits))


def test_fast_search_hash_is_the_consensus_block_hash():
    rnd = random.Random(11)
    for _ in range(300):
        b = _block(rnd.choice([0, 6, 20, 26]), index=rnd.randrange(1, 10**7), ts=rnd.randrange(1_700_000_000, 1_900_000_000))
        prefix, suffix = fastpow.header_parts(b.index, b.previous_hash, b.merkle_root, b.timestamp, b.miner, b.difficulty)
        n = rnd.choice([0, 7, 10, 255, 99_999, rnd.randrange(10**9)])
        import hashlib
        b.nonce = n
        assert hashlib.sha256(prefix + b"%d" % n + suffix).hexdigest() == b.compute_hash()


def test_node_miner_finds_the_first_valid_nonce_like_brute_force():
    for bits in (5, 9, 12):
        b = _block(bits)
        want = None
        for n in range(400_000):
            b.nonce = n
            h = b.compute_hash()
            if meets_difficulty(h, b.difficulty):
                want = (n, h); break
        got = ArtMiner(b.miner).mine(_block(bits))
        assert got is not None and (got.nonce, got.hash) == want
        assert got.compute_hash() == got.hash and meets_difficulty(got.hash, got.difficulty)


def test_node_miner_and_standalone_miner_agree_on_every_header():
    sa = _standalone()
    for bits in (6, 10, 13):
        b = _block(bits)
        cand = {"index": b.index, "previous_hash": b.previous_hash, "merkle_root": b.merkle_root,
                "timestamp": b.timestamp, "miner": b.miner, "difficulty": b.difficulty, "transactions": []}
        node_res = ArtMiner(b.miner).mine(_block(bits))
        sa_res = sa.mine_block_local(cand, cand["difficulty"])
        assert (node_res.nonce, node_res.hash) == (sa_res["nonce"], sa_res["hash"])
    # and the two copies of the search code are the same function
    p1, s1 = fastpow.header_parts(9, "a" * 64, "b" * 64, 1_792_000_000, "ART1x", 12345)
    p2, s2, _ = sa.header_parts({"index": 9, "previous_hash": "a" * 64, "merkle_root": "b" * 64,
                                 "timestamp": 1_792_000_000, "miner": "ART1x"}, 12345)
    assert (p1, s1) == (p2, s2)
    t = fastpow.target_of(compact_from_bits(11))
    assert t == sa.target_of(compact_from_bits(11))
    assert fastpow.search_range(p1, s1, t, 0, 100_000) == sa.search_range(p2, s2, t, 0, 100_000)


def test_node_miner_stops_when_told_to_and_counts_only_real_hashes():
    b = _block(60)                                          # unreachable difficulty
    m = ArtMiner(b.miner)
    calls = []
    def stale():
        calls.append(1)
        return len(calls) >= 3
    assert m.mine(b, b.difficulty, max_nonce=10_000_000, stale_check=stale) is None
    assert len(calls) == 3 and m._total_hashes == 3 * fastpow.CHUNK          # stopped after 3 chunks, not 10M nonces


def test_node_miner_speed_is_close_to_the_standalone_miner():
    sa = _standalone()
    b = _block(60)
    prefix, suffix = fastpow.header_parts(b.index, b.previous_hash, b.merkle_root, b.timestamp, b.miner, b.difficulty)
    t0 = time.time(); ArtMiner(b.miner).mine(b, b.difficulty, max_nonce=400_000)
    node_hs = 400_000 / (time.time() - t0)
    t0 = time.time(); sa.search_range(prefix, suffix, sa.target_of(b.difficulty), 0, 400_000)
    sa_hs = 400_000 / (time.time() - t0)
    assert 0.5 < node_hs / sa_hs < 2.0, (node_hs, sa_hs)        # same algorithm -> same speed (was 8x apart)


def test_node_mining_loop_obeys_stop_and_mines_valid_blocks():
    """The real node loop: a short run produces blocks the chain accepts; switching mining off ends it."""
    import threading
    from artcoin.network.node import create_node
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("n")
    state = {"active": True}
    _app, _p2p, _sync, _sf, loop = create_node([bc], set(), w, ArtMiner(w.address), state, testnet=True, port=5999)
    th = threading.Thread(target=loop, daemon=True); th.start()
    t0 = time.time()
    while bc.height < 3 and time.time() - t0 < 20:
        time.sleep(0.05)
    state["active"] = False
    th.join(timeout=5)
    assert bc.height >= 3 and not th.is_alive()
