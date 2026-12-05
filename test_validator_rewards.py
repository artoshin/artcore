"""Validator reward distribution: the validator's OWN stake counts as a staker.

Before: v.stake (registration stake) was not in staker_balances, so
 - the validator's own 1,024+ ART earned nothing,
 - with no outside stakers 80% of the validator pool was credited to nobody
   (never minted -> supply silently below schedule),
 - a lone 50-ART outside staker got 100% of the staker pool."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from artcoin.core.regtest import RegtestConfig, mine_instant, mine_attested
from artcoin.core import constants as C
from artcoin.core.units import artoshi_to_art
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo
from artcoin.wallet.wallet import Wallet
import test_validator_lifecycle as T

H = 10_000      # far beyond MIN_ACTIVE_BLOCKS -> validators are active


def _val(addr, stake=1024.0, commission=0.20, boost=0, registered_at=0):
    v = ValidatorInfo(address=addr, stake=stake, nft_ids=[], nft_boost=boost,
                      registered_at=registered_at)
    v.commission = commission
    return v


def _credited(reg):
    return sum(reg.staker_rewards.values()) + sum(v.total_earned for v in reg.validators.values())


@pytest.mark.parametrize("commission", [0.0, 0.2, 0.5])
def test_no_outside_stakers_whole_pool_is_credited(commission):
    reg = ValidatorRegistry()
    reg.validators["V"] = _val("V", commission=commission)
    out = reg.distribute_rewards(50.0, H)                    # pool = 25
    assert out == pytest.approx(25.0)
    assert _credited(reg) == pytest.approx(25.0)             # nothing lost
    assert reg.validators["V"].total_earned == pytest.approx(25.0 * commission)
    assert reg.staker_rewards["V"] == pytest.approx(25.0 * (1 - commission))


def test_outside_staker_gets_pro_rata_share_not_everything():
    reg = ValidatorRegistry()
    reg.validators["V"] = _val("V", stake=1024.0 + 512.0)    # 1024 own + 512 outside
    reg.staker_balances["V"]["S"] = 512.0
    reg.distribute_rewards(50.0, H)                          # pool 25, commission 5, stakers 20
    assert reg.validators["V"].total_earned == pytest.approx(5.0)
    assert reg.staker_rewards["S"] == pytest.approx(20.0 * 512 / 1536)
    assert reg.staker_rewards["V"] == pytest.approx(20.0 * 1024 / 1536)
    assert _credited(reg) == pytest.approx(25.0)


def test_unstake_shrinks_outside_share_and_conserves_pool():
    reg = ValidatorRegistry()
    reg.validators["V"] = _val("V", stake=1024.0 + 300.0)
    reg.staker_balances["V"]["S1"] = 200.0
    reg.staker_balances["V"]["S2"] = 100.0
    reg.unstake("S1", "V", 150.0, H)                         # stake 1174, S1 50, S2 100
    reg.distribute_rewards(50.0, H + 1)
    assert _credited(reg) == pytest.approx(25.0)
    assert reg.staker_rewards["S1"] == pytest.approx(20.0 * 50 / 1174)
    assert reg.staker_rewards["V"] == pytest.approx(20.0 * 1024 / 1174)


def test_validator_staking_to_itself_adds_to_its_own_rewards():
    reg = ValidatorRegistry()
    reg.validators["V"] = _val("V", stake=1024.0 + 100.0)
    reg.staker_balances["V"]["V"] = 100.0                    # same wallet also staked 100
    reg.distribute_rewards(50.0, H)
    assert reg.staker_rewards["V"] == pytest.approx(20.0)    # both parts land on V
    assert _credited(reg) == pytest.approx(25.0)


def test_two_validators_pool_is_fully_distributed():
    reg = ValidatorRegistry()
    reg.validators["A"] = _val("A", stake=1024.0, boost=100)
    reg.validators["B"] = _val("B", stake=2000.0, boost=0, commission=0.5)
    reg.staker_balances["B"]["S"] = 976.0
    out = reg.distribute_rewards(50.0, H)
    assert out == pytest.approx(25.0) and _credited(reg) == pytest.approx(25.0)


def _active_chain():
    bc, w = T._chain_at_validator_phase()
    T._register_validator(bc, w)
    for _ in range(100):                                     # warm-up (MIN_ACTIVE_BLOCKS)
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert bc.registry.get_active(bc.height)
    return bc, w


_cb = lambda b: float(artoshi_to_art(sum(t.amount for t in b.transactions if t.tx_type == "coinbase")))


def test_end_to_end_miner_cut_plus_credited_equals_block_reward():
    """Real chain: once the validator is active the miner gets 25 per block and,
    when an epoch is settled with the validator attesting every block, EXACTLY the
    pool of that epoch (25 ART per block of it) is credited to validator + stakers."""
    bc, w = _active_chain()
    reg = bc.registry
    for _ in range(3 * C.EPOCH_BLOCKS):
        snap = {k: dict(v) for k, v in reg.epochs.items()}
        before = _credited(reg)
        blk = mine_attested(bc, w.address, w)
        assert bc.submit_block(blk)[0]
        assert _cb(blk) == pytest.approx(25.0)               # miner share
        settled = set(snap) - set(reg.epochs)
        if settled:
            pool = snap[settled.pop()]["pool"]
            assert pool > 0
            assert _credited(reg) - before == pytest.approx(float(artoshi_to_art(pool)))
            break
        assert _credited(reg) == before                      # nothing is paid mid-epoch
    else:
        pytest.fail("no epoch was settled")

    assert bc.add_transaction(w.claim_tx(bc))[0]             # one claim: staker reward + commission


def test_offline_validator_gets_nothing_for_unattested_blocks_and_nothing_is_minted():
    """A validator node that does not attest earns nothing; the miner still only
    gets its 25 -- the validator share of those blocks is simply never minted."""
    bc, w = _active_chain()
    reg = bc.registry
    supply0 = bc.utxo.total_supply()
    before = _credited(reg)
    n = C.ATTEST_WINDOW + 6
    miner_total = 0.0
    for _ in range(n):                                       # validator is OFFLINE
        blk = mine_instant(bc, w.address)
        assert bc.submit_block(blk)[0]
        miner_total += _cb(blk)
    assert _credited(reg) == before                          # no attestation -> no reward
    assert miner_total == pytest.approx(25.0 * n)
    minted = float(artoshi_to_art(bc.utxo.total_supply() - supply0))
    assert minted == pytest.approx(25.0 * n)                 # nothing else was created


def test_late_attestation_outside_the_window_is_rejected():
    bc, w = _active_chain()
    old = bc.last_block
    for _ in range(C.ATTEST_WINDOW + 2):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    tx = w.create_attestation(bc.chain_id, old.index, old.hash)
    ok, msg = bc.add_attestation(tx)
    assert not ok and "window" in msg
