""" a validator's bond weight (`ema_bond`) is TIME-weighted: stake() does not move it (it used to jump 10% of the way to the new stake
per call, so many tiny stakes pumped it at once); only the per-block Yuma update moves it. unstake() shrinks it in proportion."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo

BIG = lambda addr: 10 ** 15 * 1.0


def _reg():
    reg = ValidatorRegistry()
    reg.validators["V"] = ValidatorInfo(address="V", stake=1024.0, ema_bond=1024.0, nft_ids=[], nft_boost=0, registered_at=0)
    return reg


def test_repeated_small_stakes_do_not_pump_the_bond():
    reg = _reg()
    for i in range(60):
        ok, msg = reg.stake(f"S{i}", "V", 1.0, 10, lambda a: 1_000.0)
        assert ok, msg
    v = reg.validators["V"]
    assert v.stake == 1084.0
    assert v.ema_bond == 1024.0                        # unchanged: only time (blocks) moves it


def test_a_big_stake_gains_weight_only_as_blocks_pass():
    reg = _reg()
    assert reg.stake("S", "V", 1024.0, 150, lambda a: 5_000.0)[0]
    v = reg.validators["V"]
    assert v.ema_bond == 1024.0 and v.stake == 2048.0
    w0 = v.emission_weight()
    for h in range(200, 220):                            # 20 blocks later it has moved only part of the way
        reg.yuma_check("h", 0.0, h)
    assert 1024.0 < v.ema_bond < 2048.0 and v.emission_weight() > w0
    for h in range(220, 700):                           # and it converges to the stake after a long time
        reg.yuma_check("h", 0.0, h)
    assert abs(v.ema_bond - 2048.0) < 1.0


def test_unstake_shrinks_the_bond_in_proportion():
    reg = _reg()
    reg.staker_balances["V"]["S"] = 1000.0
    reg.validators["V"].stake = 2024.0
    reg.validators["V"].ema_bond = 2024.0
    ok, msg = reg.unstake("S", "V", 500.0, 100)
    assert ok, msg
    v = reg.validators["V"]
    assert v.stake == 1524.0
    assert abs(v.ema_bond - 1524.0) < 1e-6              # the weight left with the stake at once
