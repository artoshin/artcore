"""Audit #2: time-weighted staking. An epoch is paid to stakers by min(balance at epoch start, balance at epoch end)."""
import os
import pytest
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.units import art_to_artoshi
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo

def _e():
    return C.EPOCH_BLOCKS


def _reg(external):
    reg = ValidatorRegistry()
    v = ValidatorInfo(address="A", stake=1024.0 + sum(external.values()), nft_ids=[], nft_boost=0, registered_at=0, ema_bond=1024.0)
    v.commission = 0.0
    reg.validators["A"] = v
    reg.staker_balances["A"] = dict(external)
    return reg


def _epoch(reg, no, pool_art):
    reg.epochs[no] = {"pool": art_to_artoshi(pool_art), "heights": 144, "attested": {"A": 144}}


def test_a_whale_that_arrives_just_before_settlement_earns_nothing():
    reg = _reg({"L": 100.0})
    reg.epoch_boundary(_e() - 1)                                 # epoch 1 starts with L = 100 bonded
    reg.staker_balances["A"]["W"] = 10_000.0                  # the whale delegates late in epoch 1
    reg.validators["A"].stake += 10_000.0
    reg.epoch_boundary(2 * _e() - 1)                             # epoch 2 starts: W is in, but he was not there for epoch 1
    _epoch(reg, 1, 1000.0)
    reg.settle_epoch(1)
    assert reg.staker_rewards.get("W", 0) == 0
    assert reg.staker_rewards["L"] > 0 and reg.staker_rewards["A"] > 0          # long-term bonders and the node itself are paid
    assert abs(reg.staker_rewards["L"] + reg.staker_rewards["A"] - 1000.0) < 1e-6    # the whole pool still reaches them
    assert reg.staker_rewards["L"] / reg.staker_rewards["A"] == pytest.approx(100.0 / 1024.0, rel=1e-6)    # pro rata to what was bonded all epoch


def test_the_legacy_rule_would_have_paid_the_whale():
    reg = _reg({"L": 100.0, "W": 10_000.0})                   # no snapshots at all -> legacy balances at settlement
    _epoch(reg, 1, 1000.0)
    reg.settle_epoch(1)
    assert reg.staker_rewards["W"] > 800.0


def test_stake_that_stays_for_the_epoch_is_paid_and_a_leaver_is_not():
    reg = _reg({"L": 100.0, "Q": 100.0})
    reg.epoch_boundary(_e() - 1)
    del reg.staker_balances["A"]["Q"]                          # Q unstakes during epoch 1
    reg.validators["A"].stake -= 100.0
    reg.epoch_boundary(2 * _e() - 1)
    _epoch(reg, 1, 1000.0)
    reg.settle_epoch(1)
    assert reg.staker_rewards.get("Q", 0) == 0 and reg.staker_rewards["L"] > 0


def test_snapshots_are_kept_only_until_settled_and_survive_serialisation():
    reg = _reg({"L": 100.0})
    for n in range(1, 4):
        reg.epoch_boundary(n * _e() - 1)
    assert set(reg.boundaries) == {1, 2, 3}
    clone = ValidatorRegistry.from_dict(reg.to_dict())
    assert clone.boundaries == reg.boundaries
    assert reg.fast_copy().boundaries == reg.boundaries
    _epoch(reg, 1, 10.0)
    reg.settle_epoch(1)
    assert set(reg.boundaries) == {2, 3}                       # epoch 1's start snapshot is spent, epoch 2's is still needed
    assert ValidatorRegistry.from_dict(reg.to_dict()).boundaries == reg.boundaries


def test_epoch_zero_has_an_empty_start():
    reg = _reg({"L": 100.0})
    reg.epoch_boundary(_e() - 1)
    _epoch(reg, 0, 100.0)
    reg.settle_epoch(0)
    assert reg.staker_rewards.get("L", 0) == 0                 # nobody was bonded when epoch 0 started
