"""Epoch uptime rewards, stake cap, delegator minimum, NFT boost table.

Parameters under test (core/constants.py):
  EPOCH_BLOCKS 144 (regtest: 12)    ~1 day
  UPTIME_THRESHOLD 0.80             116 of 144 blocks
  DELEGATOR_MIN_STAKE 1 ART         VALIDATOR_STAKE_MIN 1024 ART
  STAKE_CAP_PCT 15% (enforced from 7 validators)
  entry: 10 NFT burned + 10 ART burned + 10 NFT locked; boost: 10 Mythic = +500%
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from artcoin.core import constants as C
from artcoin.core.regtest import RegtestConfig, mine_instant, mine_attested, do_action
from artcoin.core.units import art_to_artoshi
from artcoin.core.nft import RARITY_BOOST, MAX_VALIDATOR_BOOST_PCT, RARITY_ORDER
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo
from artcoin.wallet.wallet import Wallet
import test_validator_lifecycle as T

H = 10_000


def _val(addr, stake=1024.0, commission=0.0, boost=0):
    v = ValidatorInfo(address=addr, stake=stake, nft_ids=[], nft_boost=boost, registered_at=0,
                      ema_bond=stake)
    v.commission = commission
    return v


def _credited(reg):
    return sum(reg.staker_rewards.values()) + sum(v.total_earned for v in reg.validators.values())


def _epoch(reg, no, heights, pool_art, attested):
    reg.epochs[no] = {"pool": art_to_artoshi(pool_art), "heights": heights,
                      "attested": dict(attested)}


# -- constants as specified ----------------------------------------------------------------

def test_mainnet_constants():
    import importlib, artcoin.core.constants as K
    RegtestConfig.apply()
    importlib.reload(K)                      # the real mainnet values, not regtest's
    try:
        assert K.EPOCH_BLOCKS == 144
        assert K.UPTIME_THRESHOLD == 0.80
        assert -(-144 * 80 // 100) == 116    # the 116 / 144 example of the spec
        assert K.VALIDATOR_STAKE_MIN == 1024 * K.ARTOSHI
        assert K.DELEGATOR_MIN_STAKE == 1 * K.ARTOSHI
        assert K.STAKE_CAP_PCT == 0.15
        assert (K.VALIDATOR_NFT_BURN, K.VALIDATOR_NFT_LOCK, K.VALIDATOR_BURN) == (10, 10, 10 * K.ARTOSHI)
    finally:
        RegtestConfig.apply()


def test_boost_table_max_500_and_decreasing_by_rarity():
    assert MAX_VALIDATOR_BOOST_PCT == 500 == 10 * RARITY_BOOST["Mythic"]
    boosts = [RARITY_BOOST[r] for r in RARITY_ORDER]          # Common ... Mythic
    assert boosts == sorted(boosts) and len(set(boosts)) == len(boosts)
    from artcoin.core.poaw import RARITY_TABLE
    assert {r: b for _, r, b in RARITY_TABLE} == RARITY_BOOST  # minted boost == validator boost


def test_registration_nft_count_is_constant_in_every_era():
    reg = ValidatorRegistry()
    for h in (0, C.HALVING_INTERVAL, 5 * C.HALVING_INTERVAL, 40 * C.HALVING_INTERVAL):
        r = reg.era_requirements(h)
        assert (r["nft_burn"], r["nft_lock"], r["nft_required"]) == (10, 10, 20)


def test_ten_mythic_locked_gives_plus_500_percent_and_weight():
    bc, w = T._chain_at_validator_phase()
    T._register_validator(bc, w, "Mythic", 50)
    v = bc.registry.get_info(w.address)
    assert v.nft_boost == 500 and v.emission_weight() == pytest.approx(6.0 * v.ema_bond)


# -- epoch settlement ---------------------------------------------------------------------

def test_epoch_due_schedule():
    reg = ValidatorRegistry()
    E, W = C.EPOCH_BLOCKS, C.ATTEST_WINDOW
    due = [(i, reg.epoch_due(i)) for i in range(0, 3 * E + W) if reg.epoch_due(i) is not None]
    assert due == [(E + W - 1, 0), (2 * E + W - 1, 1), (3 * E + W - 1, 2)]


def test_validator_at_or_above_80_percent_is_paid_below_is_not():
    reg = ValidatorRegistry()
    reg.validators["A"] = _val("A"); reg.validators["B"] = _val("B")
    _epoch(reg, 0, 10, 250.0, {"A": 10, "B": 7})              # B: 70%
    paid = reg.settle_epoch(0)
    assert set(paid) == {"A"}
    assert _credited(reg) == pytest.approx(250.0)             # A takes the WHOLE pool
    assert reg.staker_rewards.get("B", 0) == 0 and reg.validators["B"].total_earned == 0


def test_the_share_of_a_failing_validator_goes_to_the_qualifying_ones():
    reg = ValidatorRegistry()
    for a in "ABC":
        reg.validators[a] = _val(a)
    _epoch(reg, 0, 144, 3600.0, {"A": 144, "B": 116, "C": 115})   # 115/144 = 79.86% -> out
    paid = reg.settle_epoch(0)
    assert set(paid) == {"A", "B"}
    assert _credited(reg) == pytest.approx(3600.0)
    # weight = emission weight x uptime: A (100%) earns more than B (80.6%)
    a = reg.staker_rewards["A"]; b = reg.staker_rewards["B"]
    assert a / b == pytest.approx(144 / 116)
    assert reg.staker_rewards.get("C", 0) == 0


def test_116_of_144_is_the_exact_threshold():
    reg = ValidatorRegistry()
    reg.validators["A"] = _val("A")
    _epoch(reg, 0, 144, 100.0, {"A": 115})
    assert reg.settle_epoch(0) == {}
    _epoch(reg, 1, 144, 100.0, {"A": 116})
    assert set(reg.settle_epoch(1)) == {"A"}


def test_nobody_qualifies_nothing_is_credited():
    reg = ValidatorRegistry()
    reg.validators["A"] = _val("A")
    _epoch(reg, 0, 12, 300.0, {"A": 5})
    assert reg.settle_epoch(0) == {} and _credited(reg) == 0
    assert 0 not in reg.epochs                                  # and the epoch is closed


def test_delegators_share_the_epoch_reward_pro_rata():
    reg = ValidatorRegistry()
    reg.validators["V"] = _val("V", stake=1000.0 + 500.0, commission=0.2)
    reg.staker_balances["V"]["D"] = 500.0
    _epoch(reg, 0, 10, 100.0, {"V": 10})
    reg.settle_epoch(0)
    assert reg.validators["V"].total_earned == pytest.approx(20.0)           # commission
    assert reg.staker_rewards["D"] == pytest.approx(80.0 * 500 / 1500)
    assert reg.staker_rewards["V"] == pytest.approx(80.0 * 1000 / 1500)


def test_a_validator_that_exited_forfeits_the_open_epoch():
    reg = ValidatorRegistry()
    reg.validators["A"] = _val("A"); reg.validators["B"] = _val("B")
    _epoch(reg, 0, 10, 100.0, {"A": 10, "B": 10})
    reg.exit_validator("B", 5, {})
    paid = reg.settle_epoch(0)
    assert set(paid) == {"A"} and _credited(reg) == pytest.approx(100.0)


def test_chain_settles_exactly_at_the_scheduled_block_and_pays_a_full_uptime_validator():
    bc, w = T._chain_at_validator_phase()
    T._register_validator(bc, w)
    for _ in range(100):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    reg = bc.registry
    seen = []
    for _ in range(2 * C.EPOCH_BLOCKS):
        before = _credited(reg)
        assert bc.submit_block(mine_attested(bc, w.address, w))[0]
        if _credited(reg) != before:
            seen.append(bc.last_block.index)
    assert seen, "an epoch was settled"
    assert all((i - (C.ATTEST_WINDOW - 1)) % C.EPOCH_BLOCKS == 0 for i in seen)


def test_half_uptime_on_a_real_chain_pays_nothing_and_mints_nothing():
    bc, w = T._chain_at_validator_phase()
    T._register_validator(bc, w)
    for _ in range(100):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    reg = bc.registry
    # phase 1: full attendance until the first (partial) epoch has been settled
    for _ in range(4 * C.EPOCH_BLOCKS):
        assert bc.submit_block(mine_attested(bc, w.address, w))[0]
        if _credited(reg) > 0:
            break
    assert _credited(reg) > 0
    base, supply0, h0 = _credited(reg), bc.utxo.total_supply(), bc.height
    # phase 2: attest only every second block (a pattern the 3-block window cannot
    # repair because we sign just the tip, never the older heights)
    for i in range(3 * C.EPOCH_BLOCKS):
        tip = bc.last_block
        if i % 2 == 0:
            bc.add_attestation(w.create_attestation(bc.chain_id, tip.index, tip.hash))
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert _credited(reg) == base                              # ~50% uptime: nothing paid
    miner = sum(bc.block_reward(i) // 2 for i in range(h0 + 1, bc.height + 1))
    assert bc.utxo.total_supply() - supply0 == miner           # only the miner's half was minted


# -- stake cap & delegator minimum ---------------------------------------------------------

def _many(n, stake=1000.0):
    reg = ValidatorRegistry()
    for i in range(n):
        reg.validators[f"V{i}"] = _val(f"V{i}", stake=stake)
    return reg


def test_stake_cap_15_percent_applies_from_7_validators():
    reg = _many(7)                                              # 7000 ART in total
    room = reg.stake_room("V0")
    assert room == pytest.approx((0.15 * 7000 - 1000) / 0.85)
    ok, msg = reg.stake("S", "V0", room + 1, H, lambda a: 1e9)
    assert not ok and "cap" in msg.lower()
    ok, msg = reg.stake("S", "V0", room - 0.01, H, lambda a: 1e9)
    assert ok, msg
    v = reg.validators["V0"]
    assert v.stake / sum(x.stake for x in reg.validators.values()) <= 0.15 + 1e-9


def test_no_cap_with_fewer_than_7_validators():
    reg = _many(6)
    assert reg.stake_room("V0") is None
    ok, msg = reg.stake("S", "V0", 1_000_000.0, H, lambda a: 1e9)
    assert ok, msg


def test_a_validator_at_its_cap_keeps_earning():
    reg = _many(7)
    ok, _ = reg.stake("S", "V0", reg.stake_room("V0") - 0.01, H, lambda a: 1e9)
    assert ok
    assert not reg.stake("S2", "V0", 50.0, H, lambda a: 1e9)[0]   # closed to new stake
    _epoch(reg, 0, 10, 700.0, {f"V{i}": 10 for i in range(7)})
    reg.settle_epoch(0)
    assert reg.staker_rewards["S"] > 0                            # ...but it is still paid


def test_delegator_minimum_stake():
    reg = _many(1)
    assert not reg.stake("S", "V0", 0.99, H, lambda a: 1e9)[0]
    assert reg.stake("S", "V0", 1.0, H, lambda a: 1e9)[0]
    # leaving less than the minimum behind is refused (all or >= 1 ART remains)
    assert not reg.unstake("S", "V0", 0.5, H)[0]
    assert reg.unstake("S", "V0", 1.0, H)[0]
    assert "S" not in reg.staker_balances["V0"]
