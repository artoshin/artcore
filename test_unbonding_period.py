"""Unbonding (unstake / validator exit) takes exactly 10 blocks, in EVERY era,
on mainnet AND testnet. (It used to be max(UNBONDING // (era+1), min(UNBONDING, 2100))
-- an era-dependent formula with a 2,100-block clamp, and testnet overrode it to 100.)"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from artcoin.core import constants as C
from artcoin.core.testnet import TestnetConfig
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo

HEIGHTS = [0, 1_000, 209_999, 210_000, 420_000, 633_000, 840_000, 2_100_000, 21_000_000]


def _reg():
    reg = ValidatorRegistry()
    reg.validators["ART1val"] = ValidatorInfo(
        address="ART1val", stake=1024.0, nft_ids=[], nft_boost=0, registered_at=0)
    reg.staker_balances["ART1val"]["ART1staker"] = 500.0
    return reg


def _check_all_eras():
    assert C.VALIDATOR_UNBONDING == 10
    for h in HEIGHTS:
        reg = _reg()
        ok, _ = reg.unstake("ART1staker", "ART1val", 100.0, h)
        assert ok and reg.unbonding_queue[-1]["unlock_block"] == h + 10, f"unstake @ {h}"
        reg = _reg()
        ok, _ = reg.exit_validator("ART1val", h, {})
        assert ok and reg.unbonding_queue[-1]["unlock_block"] == h + 10, f"exit @ {h}"


def test_mainnet_unbonding_is_10_blocks_in_every_era():
    _check_all_eras()


def test_testnet_unbonding_is_10_blocks_in_every_era():
    TestnetConfig.apply()
    _check_all_eras()                 # testnet must NOT override it (was 100)


def test_unbonding_releases_exactly_at_unlock_block():
    reg = _reg()
    reg.unstake("ART1staker", "ART1val", 100.0, 1000)       # unlock = 1010
    assert reg.process_unbonding(1009) == []
    assert len(reg.process_unbonding(1010)) == 1
