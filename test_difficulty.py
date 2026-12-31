"""ArtCoin -- difficulty tests: compact targets, ASERT, stall rule, timestamp bound.

Replaces the old 2016-block retarget tests. The consensus functions are pure
integer math (core/difficulty.py), so most checks here are exact.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import time
import pytest

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.difficulty import (
    compact_to_target, target_to_compact, compact_from_bits, bits_to_target,
    difficulty_bits, asert_target, stall_eased_target, scale_target,
    max_target, initial_target,
)
from artcoin.core.models import Block, merkle_root
from artcoin.core.poaw import meets_difficulty
from artcoin.core.regtest import RegtestConfig
from artcoin.core.testnet import TestnetConfig
from artcoin.miner.miner import ArtMiner
from artcoin.wallet.wallet import Wallet

T = 600
HALF = 43_200


# -- compact encoding -----------------------------------------------------------

@pytest.mark.parametrize("bits", [1, 2, 4, 20, 26, 29, 64, 128, 255])
def test_compact_roundtrip_is_close(bits):
    t = bits_to_target(bits)
    c = target_to_compact(t)
    back = compact_to_target(c)
    assert back <= t                                  # encoding only rounds DOWN (never easier)
    assert back >= t - (t >> 22)                      # 23 bits of mantissa precision
    assert abs(difficulty_bits(c) - bits) < 0.01


def test_compact_never_sets_sign_bit_and_rejects_negative():
    for bits in range(1, 200):
        c = target_to_compact(bits_to_target(bits))
        assert not (c & 0x00800000)
        assert compact_to_target(c) > 0
    assert compact_to_target(0x04923456) == 0         # sign bit set => invalid


def test_max_target_encodes_exactly():
    mt = max_target()
    assert compact_to_target(target_to_compact(mt)) == mt
    assert difficulty_bits(target_to_compact(mt)) == C.MIN_DIFFICULTY_BITS


def test_meets_difficulty_uses_integer_target():
    c = compact_from_bits(8)
    tgt = compact_to_target(c)
    ok_hash  = format(tgt, "064x")
    bad_hash = format(tgt + 1, "064x")
    assert meets_difficulty(ok_hash, c)
    assert not meets_difficulty(bad_hash, c)
    assert meets_difficulty("f" * 64, 0)              # 0 = PoW disabled (regtest)
    assert not meets_difficulty("zz", c)              # garbage never passes


def test_fractional_difficulty_is_possible():
    """The old bit-count could only move in whole-bit (2x) steps."""
    a = compact_to_target(compact_from_bits(26))
    b = compact_to_target(compact_from_bits(26.5))
    c = compact_to_target(compact_from_bits(27))
    assert a > b > c
    assert abs(a / b - 2 ** 0.5) < 0.001


# -- ASERT ------------------------------------------------------------------------

def test_asert_on_schedule_keeps_target_constant():
    at = initial_target() or bits_to_target(26)
    t1 = 1_700_000_000
    for h in (1, 2, 3, 144, 5000, 100_000):
        assert asert_target(at, t1, h, t1 + T * (h - 1)) == at


def test_asert_one_halflife_off_schedule_is_exactly_one_bit():
    at = bits_to_target(26)
    t1 = 1_700_000_000
    h = 500
    due = t1 + T * (h - 1)
    assert asert_target(at, t1, h, due + HALF) == at * 2          # 12 h late  -> 2x easier
    assert asert_target(at, t1, h, due - HALF) == at // 2         # 12 h early -> 2x harder
    assert asert_target(at, t1, h, due + 3 * HALF) == at * 8


def test_asert_is_stateless_and_monotonic_in_lateness():
    at = bits_to_target(26)
    t1, h = 1_700_000_000, 100
    due = t1 + T * (h - 1)
    prev = 0
    for late in range(-86_400, 86_400, 997):
        cur = asert_target(at, t1, h, due + late)
        assert cur >= prev
        prev = cur


def test_asert_clamps_to_floor_and_ceiling():
    at = bits_to_target(26)
    t1, h = 1_700_000_000, 10
    assert asert_target(at, t1, h, t1 + 10 ** 12) == max_target()   # absurdly late
    assert asert_target(at, t1, h, t1 - 10 ** 12) == 1              # absurdly early


def test_scale_target_matches_float_within_polynomial_error():
    base = 1 << 200
    for x in range(-70_000, 200_000, 3331):
        exact = base * 2 ** (x / 65536)
        got = scale_target(base, x, 1 << 255)
        assert abs(got - exact) / exact < 3e-4


# -- stall rule -------------------------------------------------------------------

def test_stall_rule_thresholds():
    base = bits_to_target(26)
    assert stall_eased_target(base, 0) == base
    assert stall_eased_target(base, C.STALL_THRESHOLD) == base           # not yet
    assert stall_eased_target(base, C.STALL_THRESHOLD + 1) >= base
    assert stall_eased_target(base, C.STALL_THRESHOLD + C.STALL_STEP) == base * 2
    assert stall_eased_target(base, C.STALL_THRESHOLD + 10 * C.STALL_STEP) == base * 1024


def test_stall_rule_never_eases_beyond_the_floor():
    base = bits_to_target(26)
    assert stall_eased_target(base, 10 ** 9) == max_target()


def test_pure_stall_recovery_from_999_per_mille_loss_is_bounded():
    """Expected-value model, no randomness: after hashrate falls 1000x the
    first block (needing ~1000x more work) arrives once the eased target has
    paid for it: threshold + log2(1000)*step."""
    import math
    gap = C.STALL_THRESHOLD + math.log2(1000) * C.STALL_STEP
    assert gap < 12 * 3600                               # requirement R2 (<= 12 h)


# -- chain integration (real PoW at a tiny difficulty) ---------------------------

def _mine_block(bc, addr, ts):
    """Mine a real block with an explicit timestamp (may lie in the past)."""
    cand = bc.create_candidate(addr)
    cand.timestamp = ts
    cand.difficulty = bc.required_difficulty(ts)
    cand.hash = cand.compute_hash()
    res = ArtMiner(addr).mine(cand, cand.difficulty, max_nonce=2_000_000)
    assert res is not None, "no nonce found"
    return res


def _chain_at_bits(bits=4):
    C.INITIAL_DIFFICULTY = bits
    return Blockchain(testnet=True)


def test_first_block_uses_initial_difficulty_and_sets_anchor():
    bc = _chain_at_bits(4)
    assert difficulty_bits(bc.difficulty) == 4.0
    t0 = int(time.time()) - 100_000
    blk = _mine_block(bc, Wallet("m").address, t0)
    assert blk.difficulty == bc.difficulty
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    assert bc.anchor_time == t0
    # block 1 is "on schedule" by definition -> next target unchanged
    assert bc.difficulty == blk.difficulty


def test_blocks_arriving_too_fast_make_difficulty_rise_smoothly():
    bc = _chain_at_bits(4)
    w = Wallet("m")
    t = int(time.time()) - 100_000
    seen = []
    for i in range(12):
        ok, msg = bc.submit_block(_mine_block(bc, w.address, t))
        assert ok, msg
        seen.append(bc.difficulty)
        t += 60                                        # 10x faster than the 600 s target
    bits = [difficulty_bits(c) for c in seen]
    assert bits == sorted(bits) and bits[-1] > bits[0]          # monotone harder
    assert bits[-1] - bits[0] < 0.2                              # smooth: no 2-bit jumps


def test_blocks_arriving_too_slowly_make_difficulty_fall():
    bc = _chain_at_bits(8)
    w = Wallet("m")
    t = int(time.time()) - 1_000_000
    first = None
    for i in range(6):
        ok, msg = bc.submit_block(_mine_block(bc, w.address, t))
        assert ok, msg
        first = first or bc.difficulty
        t += 6_000                                     # 10x slower than 600 s
    assert difficulty_bits(bc.difficulty) < difficulty_bits(first)


def test_block_must_carry_exactly_the_required_difficulty():
    bc = _chain_at_bits(8)
    w = Wallet("m")
    t = int(time.time()) - 50_000
    assert bc.submit_block(_mine_block(bc, w.address, t))[0]
    cand = bc.create_candidate(w.address)
    cand.timestamp = t + 600
    # a miner "choosing" an easier target than the rules demand
    cand.difficulty = compact_from_bits(1)
    cand.hash = cand.compute_hash()
    ok, msg = bc.submit_block(cand)
    assert not ok and "Wrong difficulty" in msg


def test_stall_rule_in_a_real_chain():
    bc = _chain_at_bits(10)
    w = Wallet("m")
    t = int(time.time()) - 200_000
    assert bc.submit_block(_mine_block(bc, w.address, t))[0]
    normal = bc.required_difficulty(t + 600)
    assert normal == bc.difficulty                     # on time -> no easing
    late_ts = t + C.STALL_THRESHOLD + 4 * C.STALL_STEP # 2 h + 4 steps => ~4 bits easier
    eased = bc.required_difficulty(late_ts)
    assert 3.9 < difficulty_bits(normal) - difficulty_bits(eased) < 4.1
    # not eased -> rejected, eased -> accepted
    cand = bc.create_candidate(w.address)
    cand.timestamp = late_ts
    cand.difficulty = normal
    cand.hash = cand.compute_hash()
    assert "Wrong difficulty" in bc.submit_block(cand)[1]
    assert bc.submit_block(_mine_block(bc, w.address, late_ts))[0]


def test_future_timestamp_bound_is_five_minutes():
    bc = _chain_at_bits(4)
    w = Wallet("m")
    now = int(time.time())
    assert C.MAX_FUTURE_DRIFT == 300
    ok, msg = bc.submit_block(_mine_block(bc, w.address, now + 600))
    assert not ok and "future" in msg.lower()
    ok, msg = bc.submit_block(_mine_block(bc, w.address, now + 200))
    assert ok, msg


def test_timestamp_trick_gains_at_most_a_fraction_of_a_bit():
    """A miner stamping the block `drift` seconds ahead can only claim the
    stall easing that corresponds to those seconds."""
    bc = _chain_at_bits(10)
    w = Wallet("m")
    t = int(time.time()) - 100_000
    assert bc.submit_block(_mine_block(bc, w.address, t))[0]
    base = bc.required_difficulty(t + C.STALL_THRESHOLD)
    cheat = bc.required_difficulty(t + C.STALL_THRESHOLD + C.MAX_FUTURE_DRIFT)
    gain = difficulty_bits(base) - difficulty_bits(cheat)
    assert gain <= C.MAX_FUTURE_DRIFT / C.STALL_STEP + 0.01     # <= 0.17 bit
    assert gain < 0.25                                         # requirement R4


def test_regtest_keeps_pow_disabled_and_difficulty_zero():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    assert bc.difficulty == 0 and not bc.pow_enabled
    assert bc.required_difficulty(10 ** 10) == 0       # no stall maths either


def test_mainnet_defaults_match_the_agreed_profile():
    import importlib
    import artcoin.core.constants as consts
    fresh = importlib.reload(consts) if False else consts
    # (conftest lowers INITIAL_DIFFICULTY for unit tests; the shipped default is 30)
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "artcoin", "core", "constants.py")).read()
    assert "INITIAL_DIFFICULTY  = 30" in src
    assert (C.BLOCK_TIME, C.ASERT_HALFLIFE, C.STALL_THRESHOLD, C.STALL_STEP,
            C.MAX_FUTURE_DRIFT) == (600, 43_200, 7_200, 1_800, 300)


def test_testnet_profile_is_mainnet_scaled_by_20():
    mainnet = (C.BLOCK_TIME, C.ASERT_HALFLIFE, C.STALL_THRESHOLD, C.STALL_STEP)
    TestnetConfig.apply()
    scaled = (C.BLOCK_TIME, C.ASERT_HALFLIFE, C.STALL_THRESHOLD, C.STALL_STEP)
    assert tuple(a // 20 for a in mainnet) == scaled
    assert C.MAX_FUTURE_DRIFT == 15


# -- persistence / reorg keep the difficulty state ------------------------------

def test_difficulty_state_survives_snapshot_restart(tmp_path):
    C.INITIAL_DIFFICULTY = 6
    db = str(tmp_path / "d.db")
    bc = Blockchain(testnet=True, db_path=db)
    w = Wallet("m")
    t = int(time.time()) - 50_000
    for _ in range(5):
        assert bc.submit_block(_mine_block(bc, w.address, t))[0]
        t += 400
    expected = (bc.difficulty, bc.anchor_time, bc.anchor_target)
    bc.flush_state(); bc.close()
    re = Blockchain.open_db(db, testnet=True)
    assert (re.difficulty, re.anchor_time, re.anchor_target) == expected
    # and it keeps accepting blocks with the right difficulty
    assert re.submit_block(_mine_block(re, w.address, t))[0]
    re.close()


def test_snapshot_without_difficulty_fields_falls_back_to_block_one(tmp_path):
    """Chain DBs written before ASERT have no anchor in the snapshot."""
    C.INITIAL_DIFFICULTY = 6
    db = str(tmp_path / "old.db")
    bc = Blockchain(testnet=True, db_path=db)
    w = Wallet("m")
    t = int(time.time()) - 50_000
    for _ in range(3):
        assert bc.submit_block(_mine_block(bc, w.address, t))[0]
        t += 600
    anchor = bc.anchor_time
    snap = bc._state_snapshot_dict()
    for k in ("anchor_target", "anchor_time"):
        snap.pop(k)
    bc.store.save_state_snapshot(bc.height, snap)
    bc.close()
    re = Blockchain.open_db(db, testnet=True)
    assert re.anchor_time == anchor
    re.close()


def test_try_replace_chain_reproduces_difficulty():
    C.INITIAL_DIFFICULTY = 6
    a = Blockchain(testnet=True)
    b = Blockchain(testnet=True)
    w = Wallet("m")
    t = int(time.time()) - 50_000
    for _ in range(6):
        assert a.submit_block(_mine_block(a, w.address, t))[0]
        t += 500
    assert b.height == 0
    ok, msg = b.try_replace_chain([blk.to_dict() for blk in a.chain])
    assert ok, msg
    assert (b.difficulty, b.anchor_time) == (a.difficulty, a.anchor_time)


def test_orphan_cache_is_bounded():
    from artcoin.core.blockchain import MAX_ORPHANS
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    from artcoin.core.models import Block
    for i in range(MAX_ORPHANS + 50):
        blk = Block(index=50 + i, transactions=[], previous_hash=f"{i:064x}",
                    timestamp=int(time.time()), nonce=i, miner="x", difficulty=0,
                    merkle_root="0" * 64)
        blk.hash = blk.compute_hash()
        assert bc.submit_block(blk) == (False, "Orphan block")
    assert len(bc.orphan_blocks) <= MAX_ORPHANS


def test_a_reorg_from_an_anchor_keeps_the_difficulty_of_the_next_block():
    """Testnet blocks 219 and 1522: two miners found the same height; the node could not adopt the heavier branch because
    the in-memory anchor (state copy every 72 blocks) was taken BEFORE the ASERT update and carried the previous block's
    target. The replay from that anchor refused the next (common!) block with "Wrong difficulty", the branch was
    blacklisted and the node stayed on its own fork until a restart (which drops the anchors)."""
    C.INITIAL_DIFFICULTY = 4
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    w, other = Wallet("a"), Wallet("b")
    t = int(time.time()) - 100_000
    step = Blockchain.ANCHOR_STEP
    for i in range(step + 3):
        blk = _mine_block(a, w.address, t)
        assert a.submit_block(blk)[0] and b.submit_block(blk)[0]
        t += 3 + (i * 7) % 23                    # uneven gaps: ASERT changes the target at almost every block
    assert [x[0] for x in a.__dict__["_anchors"]] == [step]
    # the anchor holds the target of block step+1, not of block step
    import json as _json
    assert _json.loads(a.__dict__["_anchors"][0][2])["difficulty"] == a.chain[step + 1].difficulty
    # race: a mines one block, b two; a must switch to b
    assert a.submit_block(_mine_block(a, w.address, t))[0]
    for k in range(2):
        assert b.submit_block(_mine_block(b, other.address, t + 1 + k))[0]
    res = [a.submit_block(Block.from_dict(blk.to_dict())) for blk in b.chain[-2:]]
    assert a.last_block.hash == b.last_block.hash, res
    assert not a.__dict__.get("_bad_blocks")
