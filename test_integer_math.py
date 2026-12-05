"""Consensus money maths is EXACT integer maths (spec for the Rust port)."""
import sys, os, random
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from hypothesis import given, settings, strategies as st

from artcoin.core import constants as C
from artcoin.core.fixed import to_sat, from_sat, to_bps
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo

H = 100_000      # a height at which every validator below is active


def _a(i):                       # a syntactic address is enough for the registry
    return f"ART1{i:040x}"


def _reg(specs, seed=None):
    """specs: [(stake_sat, commission, boost, ema_sat, rep, {staker_i: sat})]"""
    r = ValidatorRegistry()
    order = list(range(len(specs)))
    if seed is not None:
        random.Random(seed).shuffle(order)       # dict insertion order must not matter
    for i in order:
        stake, com, boost, ema, rep, ext = specs[i]
        v = ValidatorInfo(address=_a(i), stake=from_sat(stake), nft_boost=boost,
                          ema_bond=from_sat(ema), reputation=rep, registered_at=0)
        v.commission = to_bps(com) / 10_000
        r.validators[v.address] = v
        for si, sat in ext.items():
            r.staker_balances[v.address][_a(1000 + si)] = from_sat(sat)
    return r


def _reference(specs, pool_sat):
    """Straight integer re-statement of the rules (the spec)."""
    ws = [(100 + b) * e * int(round(rep * 1000)) for (_, _, b, e, rep, _) in specs]
    tot = sum(ws) or 1
    earned, rewards = {}, {}
    for i, (stake, com, b, e, rep, ext) in enumerate(specs):
        share = pool_sat * ws[i] // tot
        cut = share * to_bps(com) // 10_000
        earned[i] = cut
        rest = share - cut
        ext_sum = sum(ext.values())
        selfs = max(stake - ext_sum, 0)
        bonded = selfs + ext_sum
        if bonded <= 0:
            earned[i] += rest
            continue
        for si in sorted(ext):
            rewards[1000 + si] = rewards.get(1000 + si, 0) + rest * ext[si] // bonded
        if rest * selfs // bonded:
            rewards[i] = rewards.get(i, 0) + rest * selfs // bonded
    return earned, rewards


SPECS = [
    (1_024 * 10**8, 0.20, 0, 1_024 * 10**8, 100.0, {1: 5 * 10**8, 2: 123_456_789}),
    (2_000 * 10**8, 0.10, 250, 1_900 * 10**8, 80.0, {3: 77 * 10**8}),
    (1_500 * 10**8, 0.50, 40, 1_500 * 10**8, 55.5, {}),
]


def test_distribution_equals_the_integer_reference_exactly():
    pool = 25 * 10**8 + 7
    r = _reg(SPECS)
    paid = r.distribute_pool(from_sat(pool), H, None)
    earned, rewards = _reference(SPECS, pool)
    for i, e in earned.items():
        assert to_sat(r.validators[_a(i)].total_earned) == e
    got = {int(a[4:], 16): to_sat(x) for a, x in r.staker_rewards.items() if x}
    assert got == {k: v for k, v in rewards.items() if v}
    assert to_sat(paid) == sum(earned.values()) + sum(rewards.values())
    assert to_sat(paid) <= pool                      # never mints more than the pool


@given(st.integers(1, 21_000_000 * 10**8))
@settings(max_examples=200, deadline=None)
def test_pool_never_over_distributed_for_any_amount(pool):
    r = _reg(SPECS)
    assert to_sat(r.distribute_pool(from_sat(pool), H, None)) <= pool


def test_result_does_not_depend_on_validator_insertion_order():
    pool = 5_000_000_001
    base = _reg(SPECS)
    base.distribute_pool(from_sat(pool), H, None)
    want = (sorted((a, v.total_earned) for a, v in base.validators.items()),
            sorted(base.staker_rewards.items()))
    for seed in range(8):
        r = _reg(SPECS, seed)
        r.distribute_pool(from_sat(pool), H, None)
        assert (sorted((a, v.total_earned) for a, v in r.validators.items()),
                sorted(r.staker_rewards.items())) == want


def test_an_absent_validators_share_is_not_given_to_the_others():
    pool = 1_000 * 10**8
    r = _reg(SPECS)
    r.distribute_pool(from_sat(pool), H, {_a(0)})
    assert r.validators[_a(1)].total_earned == 0.0 and r.validators[_a(2)].total_earned == 0.0
    assert to_sat(r.validators[_a(0)].total_earned) > 0


@given(st.integers(0, 21_000_000 * 10**8))
@settings(max_examples=300, deadline=None)
def test_artoshi_float_roundtrip_is_exact_up_to_max_supply(n):
    assert to_sat(from_sat(n)) == n


def test_roundtrip_boundaries():
    for n in (0, 1, 99_999_999, 10**8, 2**50, C.MAX_SUPPLY - 1, C.MAX_SUPPLY):
        assert to_sat(from_sat(n)) == n


def test_stake_unstake_are_exact_and_keep_the_books_balanced():
    r = _reg(SPECS)
    v = r.validators[_a(0)]
    before = to_sat(v.stake)
    ok, msg = r.stake(_a(1500), _a(0), 12.345678914, H, lambda a: 1e6)   # 9th decimal rounds away
    assert ok, msg
    assert to_sat(v.stake) == before + 1_234_567_891
    got = to_sat(r.staker_balances[_a(0)][_a(1500)])
    assert got == 1_234_567_891
    assert r.external_stake(_a(0)) == from_sat(5 * 10**8 + 123_456_789 + got)
    ok, msg = r.unstake(_a(1500), _a(0), from_sat(got), H)
    assert ok and _a(1500) not in r.staker_balances[_a(0)]
    assert to_sat(v.stake) == before


def test_commission_is_stored_in_whole_basis_points():
    v = ValidatorInfo(address=_a(0), stake=1.0)
    ok, _ = v.set_commission(0.123456, 5000)
    assert ok and v.commission == 0.1235            # 1235 bps
    ok, _ = v.set_commission(0.51, 99_999)
    assert not ok


def test_epoch_uptime_threshold_is_integer_ceil():
    r = _reg(SPECS[:1])
    r.epochs[0] = {"pool": 10**9, "heights": 7, "attested": {_a(0): 6}}      # need = ceil(7*0.8) = 6
    assert _a(0) in r.settle_epoch(0)
    r.epochs[1] = {"pool": 10**9, "heights": 7, "attested": {_a(0): 5}}
    assert r.settle_epoch(1) == {}


