"""ArtCoin -- halving / era tests with a SHRUNK HALVING_INTERVAL (real mining).

Mainnet needs 210,000 blocks to cross a halving, which is impractical to
mine in a test (timestamps can't run more than ~2h ahead of the wall clock,
so instant mining is capped at a few thousand blocks). These tests shrink
C.HALVING_INTERVAL and mine real blocks through submit_block(), so every
consensus rule (coinbase amount, supply cap, NFT schedule) is exercised
across several era boundaries. conftest.py restores constants afterwards.

Covered:
  1. block reward halves exactly at each era boundary (real coinbase txs)
  2. total supply == sum of rewards, never above the theoretical limit
  3. reward floors to 0 after enough halvings; supply cap still holds
  4. NFT mint count per era follows interval 1 / 8 / 16 / 32
  5. validator era requirements follow HALVING_INTERVAL (not a hardcoded 210000)
  6. state survives save()/load() across a halving boundary
  7. mainnet constants: reward values at the real 210,000 boundaries
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core import constants as C
from artcoin.wallet.wallet import Wallet


def _setup(halving):
    RegtestConfig.apply()
    C.HALVING_INTERVAL = halving
    return Blockchain(testnet=True), Wallet("miner")


def _mine(bc, w, n):
    """Mine n real blocks; return list of (index, coinbase_amount, minted_nft)."""
    out = []
    for _ in range(n):
        before = len(bc.nfts)
        blk = mine_instant(bc, w.address)
        ok, msg = bc.submit_block(blk)
        assert ok, f"block {blk.index} rejected: {msg}"
        coinbase = sum(t.amount for t in blk.transactions if t.tx_type == "coinbase")
        out.append((blk.index, coinbase, len(bc.nfts) > before))
    return out


# -- 1. Reward halves at every boundary -----------------------------------------

def test_coinbase_halves_exactly_at_each_era_boundary():
    H = 20
    bc, w = _setup(H)
    rows = _mine(bc, w, 4 * H + 5)          # crosses era 1, 2, 3, 4
    by_idx = {i: cb for i, cb, _ in rows}

    for idx, cb in by_idx.items():
        era = idx // H
        assert cb == C.BLOCK_REWARD // (2 ** era), f"block {idx} era {era}: {cb}"

    # explicit boundary checks: last block of an era vs first of the next
    for era in range(1, 5):
        last_prev, first_new = era * H - 1, era * H
        assert by_idx[first_new] == by_idx[last_prev] // 2, f"era {era} boundary"


def test_block_reward_function_matches_artoshi_values():
    bc, _ = _setup(20)
    assert bc.block_reward(0)  == 50 * C.ARTOSHI
    assert bc.block_reward(20) == 25 * C.ARTOSHI
    assert bc.block_reward(40) == 12 * C.ARTOSHI + C.ARTOSHI // 2   # 12.5 ART
    assert bc.block_reward(60) == 6 * C.ARTOSHI + C.ARTOSHI // 4    # 6.25 ART


# -- 2. Supply accounting --------------------------------------------------------

def test_total_supply_equals_sum_of_rewards():
    H = 20
    bc, w = _setup(H)
    n = 3 * H + 7
    _mine(bc, w, n)
    expected = sum(bc.block_reward(i) for i in range(1, n + 1))
    assert bc.utxo.total_supply() == expected


def test_theoretical_supply_limit_never_exceeds_geometric_sum():
    """Sum over ALL eras of reward*H must stay <= 2 * BLOCK_REWARD * H
    (integer floor can only lower it). Mainnet: 2*50*210000 = 21M ART."""
    for H in (20, 1000, 210_000):
        total = 0
        era = 0
        while C.BLOCK_REWARD // (2 ** era) > 0:
            total += (C.BLOCK_REWARD // (2 ** era)) * H
            era += 1
        assert total <= 2 * C.BLOCK_REWARD * H
    # mainnet constants must not exceed the hard cap
    assert 2 * C.BLOCK_REWARD * 210_000 <= C.MAX_SUPPLY


# -- 3. Reward reaches zero -------------------------------------------------------

def test_reward_reaches_zero_and_supply_stays_under_cap():
    """With H=1 the reward halves every block, so it hits 0 after ~33 blocks.
    The chain must keep working and supply must never exceed the cap."""
    bc, w = _setup(1)
    rows = _mine(bc, w, 45)
    rewards = [cb for _, cb, _ in rows]
    assert rewards[0] == C.BLOCK_REWARD // 2          # block 1 = era 1
    assert rewards[-1] == 0                           # long past the last halving
    assert all(a >= b for a, b in zip(rewards, rewards[1:])), "reward must never increase"
    assert bc.utxo.total_supply() == sum(rewards)
    assert bc.utxo.total_supply() <= C.MAX_SUPPLY


# -- 4. NFT schedule across eras --------------------------------------------------

def test_nft_mints_per_era_follow_interval_1_8_16_32():
    H = 64
    bc, w = _setup(H)
    rows = _mine(bc, w, 4 * H - 1)          # blocks 1 .. 4H-1 (genesis is index 0)
    counts = {}
    for idx, _, minted in rows:
        if minted:
            counts[idx // H] = counts.get(idx // H, 0) + 1

    assert counts[0] == H - 1          # era0: every block (genesis not mined)
    assert counts[1] == H // 8         # era1: every 8th
    assert counts[2] == H // 16        # era2: every 16th
    assert counts[3] == H // 32        # era3: every 32nd


# -- 5. Validator era follows HALVING_INTERVAL -----------------------------------

def test_validator_era_requirements_follow_halving_interval():
    H = 20
    bc, _ = _setup(H)
    reg = bc.registry
    base = float(C.VALIDATOR_STAKE_MIN) / C.ARTOSHI

    r = reg.era_requirements(H - 1)
    assert r["era"] == 0 and r["nft_required"] == 20 and r["stake_required"] == base

    r = reg.era_requirements(H)
    assert r["era"] == 1 and r["nft_required"] == 20 and r["stake_required"] == base * 2

    r = reg.era_requirements(2 * H)
    assert r["era"] == 2 and r["nft_required"] == 20 and r["stake_required"] == base * 4

    # stake requirement is capped at 16x
    r = reg.era_requirements(10 * H)
    assert r["era"] == 10 and r["stake_required"] == base * 16


# -- 6. Persistence across a halving ----------------------------------------------

def test_save_load_across_halving_boundary(tmp_path):
    H = 20
    bc, w = _setup(H)
    _mine(bc, w, H + 5)                      # now in era 1
    path = str(tmp_path / "chain.json")
    bc.save(path)

    loaded = Blockchain.load(path, testnet=True)
    assert loaded.height == bc.height
    assert loaded.utxo.total_supply() == bc.utxo.total_supply()
    assert loaded.block_reward(loaded.height + 1) == C.BLOCK_REWARD // 2

    # the reloaded chain must still accept the next real block
    blk = mine_instant(loaded, w.address)
    ok, msg = loaded.submit_block(blk)
    assert ok, msg


# -- 7. Mainnet constants (no mining, instant) -----------------------------------

def test_mainnet_constants_at_real_halving_boundaries():
    bc = Blockchain(testnet=False)
    assert C.HALVING_INTERVAL == 210_000
    A = C.ARTOSHI
    assert bc.block_reward(209_999) == 50 * A
    assert bc.block_reward(210_000) == 25 * A
    assert bc.block_reward(419_999) == 25 * A
    assert bc.block_reward(420_000) == 12 * A + A // 2
    assert bc.nft_mint_interval(bc.era(210_000)) == 8
    assert bc.era(209_999) == 0 and bc.era(210_000) == 1
