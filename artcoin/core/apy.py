"""ArtCoin -- Staking APY calculations

Unit note: like validator/registry.py, this module works in plain ART
amounts (not artoshi) -- it produces informational/display figures for
stakers and validators, derived from the same 50/50 validator-share and
80/20 staker/validator split that validator/registry.py's
distribute_rewards() applies on-chain.
"""

from .constants import BLOCK_TIME, VALIDATOR_SHARE

SECONDS_PER_YEAR = 365 * 24 * 3600
BLOCKS_PER_YEAR  = SECONDS_PER_YEAR // BLOCK_TIME   # ~52,560 blocks/year (10 min/block)

STAKER_CUT    = 0.80   # matches distribute_rewards(): 80% of the validator pool goes to stakers
VALIDATOR_CUT = 0.20   # 20% goes to the validator itself


def calc_apy(total_staked: float, block_reward: float,
             active_validators: int) -> dict:
    """
    Approximate network-wide staker/validator APY calculation.

    total_staked:      total stake across all validators (ART)
    block_reward:      reward per block (ART)
    active_validators: number of active validators
    """
    yearly_pool           = block_reward * BLOCKS_PER_YEAR
    validator_pool_yearly = yearly_pool * VALIDATOR_SHARE
    staker_pool_yearly    = validator_pool_yearly * STAKER_CUT
    validator_own_yearly  = validator_pool_yearly * VALIDATOR_CUT

    staker_apy = (staker_pool_yearly / total_staked * 100) if total_staked > 0 else 0.0

    avg_validator_stake = (total_staked / active_validators) if active_validators > 0 else 0.0
    per_validator_yearly = (validator_own_yearly / active_validators) if active_validators > 0 else 0.0
    validator_apy = (per_validator_yearly / avg_validator_stake * 100) \
                    if avg_validator_stake > 0 else 0.0

    return {
        "staker_apy":    round(staker_apy, 4),
        "validator_apy": round(validator_apy, 4),
        "yearly_pool":   round(yearly_pool, 4),
    }


def calc_personal_apy(my_stake: float, total_staked_in_validator: float,
                      validator_commission: float, block_reward: float,
                      validator_nft_boost: int = 0) -> dict:
    """
    One staker's personal APY (for a stake with one specific validator).

    my_stake:                   my stake amount (ART)
    total_staked_in_validator:  total staker stake with that validator (ART)
    validator_commission:       the validator's commission rate (0-1)
    block_reward:                block reward (ART)
    validator_nft_boost:         the validator's total NFT boost (%)
    """
    yearly_pool           = block_reward * BLOCKS_PER_YEAR
    validator_pool_yearly = yearly_pool * VALIDATOR_SHARE
    nft_multiplier         = 1 + validator_nft_boost / 100
    staker_pool_yearly     = validator_pool_yearly * STAKER_CUT * nft_multiplier

    my_share_pct = (my_stake / total_staked_in_validator * 100) \
                   if total_staked_in_validator > 0 else 0.0

    my_gross_yearly = staker_pool_yearly * (my_stake / total_staked_in_validator) \
                      if total_staked_in_validator > 0 else 0.0
    my_net_yearly   = my_gross_yearly * (1 - validator_commission)

    yearly  = my_net_yearly
    monthly = yearly / 12
    daily   = yearly / 365
    apy     = (yearly / my_stake * 100) if my_stake > 0 else 0.0

    return {
        "apy":          round(apy, 4),
        "daily":        round(daily, 6),
        "monthly":      round(monthly, 6),
        "yearly":       round(yearly, 6),
        "my_share_pct": round(my_share_pct, 4),
    }
