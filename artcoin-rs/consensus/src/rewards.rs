//! Halving, block reward, validator pool and NFT mint schedule
//! (Blockchain.era / block_reward / validator_pool_amount / miner_base_reward / nft_*).

use crate::params::Params;

pub fn era(p: &Params, idx: u64) -> u64 {
    idx / p.halving_interval
}

/// `BLOCK_REWARD // 2**era` in artoshi (0 once the shift would remove every bit).
pub fn block_reward(p: &Params, idx: u64) -> u64 {
    let e = era(p, idx);
    if e >= 64 {
        0
    } else {
        p.block_reward >> e
    }
}

/// Validator pool of block `idx`: `reward * share_bps // 10_000` (integer, never a float).
pub fn validator_pool_amount(p: &Params, idx: u64) -> u64 {
    ((block_reward(p, idx) as u128 * p.validator_share_bps as u128) / 10_000) as u64
}

/// What the miner may take (fees come on top). While the validator pool applies, its
/// share is reserved for validators and is NOT minted for anybody else.
pub fn miner_base_reward(p: &Params, idx: u64, pool_applies: bool) -> u64 {
    let r = block_reward(p, idx);
    if pool_applies {
        r - validator_pool_amount(p, idx)
    } else {
        r
    }
}

/// NFT mint interval: 1 in era 0, then `8 * 2^(era-1)`.
pub fn nft_mint_interval(era: u64) -> u128 {
    if era == 0 {
        1
    } else {
        // a shift beyond 120 bits is far above any possible halving interval
        8u128 << (era - 1).min(120)
    }
}

pub fn nft_should_mint(p: &Params, block_index: u64, era: u64) -> bool {
    let interval = nft_mint_interval(era);
    let into_era = (block_index % p.halving_interval) as u128;
    into_era % interval == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn halving() {
        let p = Params::mainnet();
        assert_eq!(block_reward(&p, 0), 5_000_000_000);
        assert_eq!(block_reward(&p, 209_999), 5_000_000_000);
        assert_eq!(block_reward(&p, 210_000), 2_500_000_000);
        assert_eq!(block_reward(&p, 210_000 * 64), 0);
        assert_eq!(validator_pool_amount(&p, 0), 2_500_000_000);
        assert_eq!(miner_base_reward(&p, 0, true), 2_500_000_000);
        assert_eq!(miner_base_reward(&p, 0, false), 5_000_000_000);
    }

    #[test]
    fn nft_schedule() {
        let p = Params::mainnet();
        assert!(nft_should_mint(&p, 12345, 0));
        assert!(nft_should_mint(&p, 210_000, 1));
        assert!(!nft_should_mint(&p, 210_001, 1));
        assert!(nft_should_mint(&p, 210_008, 1));
        assert_eq!(nft_mint_interval(2), 16);
    }
}
