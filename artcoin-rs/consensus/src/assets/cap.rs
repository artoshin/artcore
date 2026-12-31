//! Private-custody cap: the Rust twin of `artcoin/core/private_cap.py` (docs/25-post-quantum.md section 3.3).
//!
//! Everything the shield pool and the private staking pools hold is protected by secp256k1 only, so the amount they may hold is
//! capped (one cap per product, SHIELD_CAP_BPS / SPOOL_CAP_BPS) at a share of the supply that exists at the END of the halving cycle a block is in. Deposits above the
//! cap are rejected; withdrawals never are. Pure integer arithmetic of the parameters, identical on every node.

use super::*;

pub const SHIELD_CAP_MESSAGE: &str = "Shield custody cap reached: shield deposits are paused until others withdraw";
pub const SPOOL_CAP_MESSAGE: &str = "Private staking custody cap reached: private staking deposits are paused until others withdraw";

/// Artoshi minted by the end of the halving cycle block `index` belongs to, at most `max_supply`.
pub fn supply_at_cycle_end(index: i128, block_reward: u64, halving_interval: u64, max_supply: u64) -> i128 {
    let cycle = index / halving_interval as i128;
    let (mut total, mut reward) = (0i128, block_reward as i128);
    for _ in 0..=cycle {
        total += reward * halving_interval as i128;
        reward >>= 1;
        if reward == 0 {
            break;
        }
    }
    total.min(max_supply as i128)
}

/// The cap for a block at `index`; `None` = no cap (bps = 0).
pub fn cap_sat(index: i128, block_reward: u64, halving_interval: u64, max_supply: u64, cap_bps: u64) -> Option<i128> {
    if cap_bps == 0 {
        return None;
    }
    Some(supply_at_cycle_end(index, block_reward, halving_interval, max_supply) * cap_bps as i128 / 10_000)
}

/// ART the shield pool holds (its unspent notes).
pub fn shield_custody_sat(st: &AssetState) -> i128 {
    shield::DENOMS.iter().map(|&d| d * (shield::count(st, d) - shield::spent(st, d))).sum()
}

/// ART the private staking pools hold for their note owners: principal + rewards streamed in + rewards still streaming.
pub fn spool_custody_sat(st: &AssetState) -> i128 {
    spool::names_of_pools(st).iter().map(|v| spool::principal(st, v) + spool::reserve(st, v) + spool::streaming(st, v) + spool::waiting_art(st, v)).sum()
}

/// Artoshi a deposit of `kind` ("shield_deposit" / "spool_deposit") at `index` may still add (`None` = no cap).
/// Computed before the action runs, like `stake_room`.
pub fn room(st: &AssetState, kind: &str, index: i128, block_reward: u64, halving_interval: u64, max_supply: u64, shield_bps: u64, spool_bps: u64) -> Option<i128> {
    if kind == "shield_deposit" {
        cap_sat(index, block_reward, halving_interval, max_supply, shield_bps).map(|c| c - shield_custody_sat(st))
    } else {
        cap_sat(index, block_reward, halving_interval, max_supply, spool_bps).map(|c| c - spool_custody_sat(st))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const ART: u64 = 100_000_000;

    #[test]
    fn schedule_is_ten_percent_of_the_supply_at_the_end_of_the_cycle() {
        let (reward, halving, max) = (50 * ART, 210_000u64, 21_000_000 * ART);
        let cap = |i: i128| cap_sat(i, reward, halving, max, 1_000).unwrap();
        for (cycle, want) in [1_050_000u64, 1_575_000, 1_837_500, 1_968_750].iter().enumerate() {
            let c = cycle as i128 * halving as i128;
            for i in [c, c + 123, c + halving as i128 - 1] {
                assert_eq!(cap(i), *want as i128 * ART as i128, "cycle {cycle} index {i}");
            }
        }
        let last = cap(69 * halving as i128);
        assert!(last <= 2_100_000 * ART as i128 && last > 2_099_000 * ART as i128);
        assert_eq!(cap_sat(5, reward, halving, max, 0), None);
    }
}
