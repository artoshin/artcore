"""ArtCoin — Unit tests: validator, staking, governance"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.constants import VALIDATOR_PHASE_START, VALIDATOR_STAKE_MIN
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo
from artcoin.core.apy import calc_apy, calc_personal_apy
from artcoin.governance.proposals import Governance
from artcoin.pool.mining_pool import MiningPool


def mine_blocks(bc, miner_w, n):
    m = ArtMiner(miner_w.address, verbose=False)
    for _ in range(n):
        cand = bc.create_candidate(miner_w.address)
        res  = m.mine(cand, bc.difficulty, max_nonce=500_000)
        if res: bc.submit_block(res)
    return bc


# ── Validator Registry ────────────────────────────────────────────
def test_emission_weight_formula():
    v = ValidatorInfo(
        address="ART1test", stake=1024.0, nft_ids=[], nft_boost=40,
        registered_at=0, reputation=80.0, ema_bond=1.5)
    w = v.emission_weight()
    # (1 + 40/100) * 1.5 * (80/100) = 1.4 * 1.5 * 0.8 = 1.68
    assert abs(w - 1.68) < 0.001

def test_emission_weight_zero_reputation():
    v = ValidatorInfo(
        address="ART1bad", stake=1024.0, nft_ids=[], nft_boost=50,
        registered_at=0, reputation=0.0, ema_bond=2.0)
    assert v.emission_weight() == 0.0

def test_era_requirements_era0():
    reg = ValidatorRegistry()
    req = reg.era_requirements(0)
    assert req["nft_burn"] == 10 and req["nft_lock"] == 10 and req["nft_required"] == 20
    assert req["stake_required"] == 1024.0
    assert req["era"] == 0

def test_era_requirements_era1():
    reg = ValidatorRegistry()
    req = reg.era_requirements(210_000)
    # the NFT count is CONSTANT (10 burned + 10 locked); only the stake doubles per era
    assert req["nft_burn"] == 10 and req["nft_lock"] == 10 and req["nft_required"] == 20
    assert req["stake_required"] == 2048.0
    assert req["era"] == 1

def test_era_requirements_stake_cap():
    reg = ValidatorRegistry()
    req = reg.era_requirements(210_000 * 10)  # era 10
    assert req["stake_required"] <= 16_384.0

def test_validator_register_needs_phase():
    reg = ValidatorRegistry()
    ok, msg = reg.register("ART1val", [], [], {}, 0, lambda a: 99999.0)
    assert not ok
    assert "phase" in msg.lower() or "not started" in msg

def test_validator_register_needs_nfts():
    bc = Blockchain()
    # Add blocks until phase starts
    bc.height  # just checking
    # Rejected for having no NFT
    ok, msg = bc.registry.register(
        "ART1test", [], [], {}, VALIDATOR_PHASE_START, lambda a: 99999.0)
    assert not ok
    assert "NFT" in msg

def test_staking_basic():
    reg = ValidatorRegistry()
    reg.validators["ART1val"] = ValidatorInfo(
        address="ART1val", stake=1024.0, nft_ids=[], nft_boost=0,
        registered_at=0)
    ok, msg = reg.stake("ART1staker", "ART1val", 500.0,
                        VALIDATOR_PHASE_START, lambda a: 1000.0)
    assert ok
    assert reg.staker_balances["ART1val"]["ART1staker"] == 500.0

def test_unstake_creates_unbonding():
    reg = ValidatorRegistry()
    reg.validators["ART1val"] = ValidatorInfo(
        address="ART1val", stake=1024.0, nft_ids=[], nft_boost=0,
        registered_at=0)
    reg.staker_balances["ART1val"]["ART1staker"] = 500.0
    ok, msg = reg.unstake("ART1staker", "ART1val", 200.0, 100)
    assert ok
    assert len(reg.unbonding_queue) == 1
    assert reg.unbonding_queue[0]["amount"] == 200.0
    assert reg.staker_balances["ART1val"]["ART1staker"] == 300.0

def test_process_unbonding():
    reg = ValidatorRegistry()
    reg.unbonding_queue.append({
        "staker": "ART1test", "validator": "ART1val",
        "amount": 100.0, "unlock_block": 50
    })
    ready = reg.process_unbonding(100)
    assert len(ready) == 1
    assert ready[0]["amount"] == 100.0
    assert len(reg.unbonding_queue) == 0

def test_reward_distribution():
    reg = ValidatorRegistry()
    reg.validators["ART1val"] = ValidatorInfo(
        address="ART1val", stake=1024.0, nft_ids=[], nft_boost=20,
        registered_at=0, ema_bond=1.0, reputation=100.0)
    reg.staker_balances["ART1val"]["ART1staker"] = 500.0
    distributed = reg.distribute_rewards(block_reward=50.0, height=2000)
    assert distributed > 0
    # Staker reward accumulated
    assert reg.staker_rewards.get("ART1staker", 0) > 0


# ── APY Calculation ───────────────────────────────────────────────
def test_apy_zero_stake():
    apy = calc_apy(total_staked=0, block_reward=50, active_validators=1)
    assert apy["staker_apy"] == 0.0

def test_apy_reasonable_range():
    # 10,000 ART stake, 5 validator
    apy = calc_apy(total_staked=10_000, block_reward=50, active_validators=5)
    assert apy["staker_apy"] > 0
    assert apy["validator_apy"] > 0
    assert apy["yearly_pool"] > 0

def test_personal_apy():
    p = calc_personal_apy(
        my_stake=500.0,
        total_staked_in_validator=2000.0,
        validator_commission=0.15,
        block_reward=50.0,
        validator_nft_boost=20)
    assert p["apy"] > 0
    assert p["daily"] > 0
    assert p["monthly"] > p["daily"]
    assert p["yearly"] > p["monthly"]
    assert p["my_share_pct"] == 25.0  # 500/2000 = 25%

def test_higher_stake_lower_apy():
    apy_low  = calc_apy(total_staked=1_000, block_reward=50, active_validators=1)
    apy_high = calc_apy(total_staked=100_000, block_reward=50, active_validators=1)
    # APY decreases as stake increases (dilution)
    assert apy_low["staker_apy"] > apy_high["staker_apy"]


# ── Governance ───────────────────────────────────────────────────
def test_pool_join_leave():
    pool = MiningPool("ART1pool", "TestPool")
    ok, msg = pool.join("ART1miner")
    assert ok
    assert "ART1miner" in pool.members
    ok2, _ = pool.leave("ART1miner")
    assert ok2
    assert "ART1miner" not in pool.members

def test_pool_duplicate_join():
    pool = MiningPool("ART1pool")
    pool.join("ART1miner")
    ok, _ = pool.join("ART1miner")
    assert not ok

def test_pool_share_submit():
    pool = MiningPool("ART1pool")
    pool.join("ART1miner")
    ok, msg = pool.submit_share("ART1miner", "ab" * 32, 0.5)
    assert ok

def test_pool_reward_distribution():
    pool = MiningPool("ART1pool")
    pool.join("ART1a"); pool.join("ART1b")
    pool.submit_share("ART1a", "01" * 32, 0.5)
    pool.submit_share("ART1a", "02" * 32, 0.5)  # a: 2 shares
    pool.submit_share("ART1b", "03" * 32, 0.5)  # b: 1 share
    payouts = pool.distribute_reward(100.0)
    # a: 2/3, b: 1/3 (pool fee 1% factored in)
    assert payouts["ART1a"] > payouts["ART1b"]
    assert "ART1pool" in payouts  # pool fee


if __name__ == "__main__":
    import subprocess
    subprocess.run(["python", "-m", "pytest", __file__, "-v"])
