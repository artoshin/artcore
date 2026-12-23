"""Rules v15 (C.EPOCH_LOW_HEIGHT): an epoch pays a delegation, and a staking pool's shares, for the LEAST that was bonded at any moment
of it. The two snapshots alone paid a full epoch to whoever was there at its two ends only (unstake right after one, 10 blocks to unlock,
stake again right before the next). Python and Rust agree on it through golden_chain_a (delegations) and golden_chain_spool (pools)."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pytest

from artcoin.core import constants as C
from artcoin.core import spool
from artcoin.core.state_hash import _registry_view
from artcoin.validator.registry import ValidatorInfo, ValidatorRegistry
from test_spool import Env

RICH = lambda _a: 1e9


def _epoch(jumper, low_height, monkeypatch, back=1000.0):
    monkeypatch.setattr(C, "EPOCH_LOW_HEIGHT", low_height)
    e = C.EPOCH_BLOCKS
    r = ValidatorRegistry()
    r.validators["V"] = ValidatorInfo(address="V", stake=1024.0, ema_bond=1024.0, commission=0.0)
    for who in ("honest", "other"):
        r.stake(who, "V", 1000.0, 0, RICH)
    r.epoch_boundary(e - 1)
    if jumper:
        assert r.unstake("other", "V", 1000.0, e + 1)[0]
        assert r.stake("other", "V", back, 2 * e - 3, RICH)[0]
        r = ValidatorRegistry.from_dict(json.loads(json.dumps(r.to_dict())))        # a node restarted in the middle of the epoch
    r.epoch_boundary(2 * e - 1)
    r = ValidatorRegistry.from_dict(json.loads(json.dumps(r.to_dict())))            # ... and between its end and its settlement
    r.epochs[1] = {"pool": 3600 * 10 ** 8, "heights": e, "attested": {"V": e}}
    r.settle_epoch(1)
    return r


def test_leaving_in_the_middle_of_an_epoch_earns_nothing_for_it(monkeypatch):
    always = _epoch(False, 0, monkeypatch).staker_rewards
    assert always["honest"] == always["other"] > 0
    jump = _epoch(True, 0, monkeypatch).staker_rewards
    assert jump.get("other", 0) == 0 and jump["honest"] > always["honest"]          # the honest delegator gets what he earned
    old = _epoch(True, 10 ** 9, monkeypatch).staker_rewards                         # before the activation height: the old rule
    assert old["other"] == old["honest"] == always["honest"]


def test_the_next_epoch_starts_with_a_clean_slate(monkeypatch):
    r = _epoch(True, 0, monkeypatch)
    e = C.EPOCH_BLOCKS
    assert r.low == {}
    r.epoch_boundary(3 * e - 1)
    r.epochs[2] = {"pool": 3600 * 10 ** 8, "heights": e, "attested": {"V": e}}
    before = dict(r.staker_rewards)
    r.settle_epoch(2)
    assert r.staker_rewards["other"] == pytest.approx(r.staker_rewards["honest"] - before["honest"])


def test_a_partial_unstake_counts_the_rest(monkeypatch):
    monkeypatch.setattr(C, "EPOCH_LOW_HEIGHT", 0)
    e = C.EPOCH_BLOCKS
    r = ValidatorRegistry()
    r.validators["V"] = ValidatorInfo(address="V", stake=1024.0, ema_bond=1024.0, commission=0.0)
    r.stake("d", "V", 1000.0, 0, RICH)
    r.epoch_boundary(e - 1)
    r.unstake("d", "V", 600.0, e + 1)
    r.stake("d", "V", 600.0, e + 5, RICH)
    r.unstake("d", "V", 100.0, e + 9)
    r.epoch_boundary(2 * e - 1)
    assert r._time_weights(1)[0]["V"]["d"] == 400 * 10 ** 8


def test_the_record_is_part_of_the_state_and_of_copies(monkeypatch):
    monkeypatch.setattr(C, "EPOCH_LOW_HEIGHT", 0)
    r = ValidatorRegistry()
    r.validators["V"] = ValidatorInfo(address="V", stake=1024.0, ema_bond=1024.0, commission=0.0)
    r.stake("d", "V", 10.0, 0, RICH)
    assert "low" not in _registry_view(r)
    r.unstake("d", "V", 10.0, 5)
    assert _registry_view(r)["low"] == {"V": {"d": 0}}
    c = r.fast_copy()
    c.low["V"]["d"] = 7
    assert r.low == {"V": {"d": 0}}


def test_pool_shares_that_left_and_came_back_do_not_count_for_the_epoch():
    env = Env()
    C.EPOCH_BLOCKS = 40                                      # long enough to do it all inside one epoch
    while (env.bc.height + 2) % C.EPOCH_BLOCKS:
        env.step([])
    [note] = env.deposit(env.alice, 100)                     # in the epoch's last block: bonded when the next one starts
    n = (env.bc.height + 1) // C.EPOCH_BLOCKS
    v = env.val.address
    assert env.bc.registry.boundaries[n]["pool"][v][0] == 100
    env.step([env.relay.spool_withdraw_tx(env.bc, env.withdraw_payload(note, env.bob.address))])
    env.deposit(env.alice, 100)
    assert env.bc.assets.t["spool"][f"w:{v}"] == 0
    while (env.bc.height + 1) % C.EPOCH_BLOCKS:
        env.step([])
    b = env.bc.registry.boundaries
    assert b[n + 1]["pool"][v][0] == 100 and b[n + 1]["pool_low"][v] == 0
    assert f"w:{v}" not in env.bc.assets.t["spool"]          # forgotten for the new epoch
    assert v not in env.bc.registry._time_weights(n)[2]


def test_the_golden_chains_exercise_both_records():
    assert '"low":' in open(os.path.join(HERE, "docs", "golden_chain_a.json")).read()
    assert '"pool_low":' in open(os.path.join(HERE, "docs", "golden_chain_spool.json")).read()
