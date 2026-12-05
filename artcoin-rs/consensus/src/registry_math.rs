//! Validator / staking arithmetic (docs/15-consensus-math-spec.md), on integers only.
//! Amounts are artoshi (`u64`); weights use `u128` and checked arithmetic.
//!
//! This is the arithmetic core of `ValidatorRegistry`; the surrounding state machine
//! (registration, NFT locks, unbonding queue, names) is not ported yet.

use artcoin_primitives::{MathError, MathResult, BPS};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ValidatorRec {
    pub stake_sat: u64,
    pub nft_boost: u64,
    pub ema_bond_sat: u64,
    /// reputation in per-mille (100.0 -> 100_000)
    pub reputation_pm: i64,
    pub commission_bps: u64,
    pub total_earned_sat: u64,
}

impl ValidatorRec {
    /// `(100 + boost) * ema_bond_sat * max(reputation_pm, 0)`.
    pub fn weight(&self) -> MathResult<u128> {
        (100u128 + self.nft_boost as u128)
            .checked_mul(self.ema_bond_sat as u128)
            .and_then(|x| x.checked_mul(self.reputation_pm.max(0) as u128))
            .ok_or(MathError::Overflow)
    }
}

/// External stake per validator: `delegations[validator][staker] = sat`.
pub type Delegations = BTreeMap<String, BTreeMap<String, u64>>;

fn add_u64(a: u64, b: u128) -> MathResult<u64> {
    u64::try_from(b)
        .ok()
        .and_then(|b| a.checked_add(b))
        .ok_or(MathError::Overflow)
}

/// Pay `pool_sat` pro rata to `weights` (`ValidatorRegistry._pay_int`). Every step is a floor
/// division; dust is not minted. Validators are processed sorted by address.
/// `only` restricts payment to those addresses (an absent validator's share is not
/// redistributed). Returns the artoshi credited.
pub fn pay_int(
    pool_sat: u64,
    weights: &BTreeMap<String, u128>,
    total_w: u128,
    only: Option<&BTreeSet<String>>,
    validators: &mut BTreeMap<String, ValidatorRec>,
    delegations: &Delegations,
    staker_rewards: &mut BTreeMap<String, u64>,
) -> MathResult<u128> {
    if total_w == 0 {
        return Err(MathError::DivByZero);
    }
    let empty = BTreeMap::new();
    let mut distributed: u128 = 0;
    for (addr, w) in weights.iter() {
        if let Some(set) = only {
            if !set.contains(addr) {
                continue;
            }
        }
        let share = (pool_sat as u128).checked_mul(*w).ok_or(MathError::Overflow)? / total_w;
        let v = match validators.get_mut(addr) {
            Some(v) => v,
            None => continue,
        };
        let own_cut = share * v.commission_bps as u128 / BPS as u128;
        v.total_earned_sat = add_u64(v.total_earned_sat, own_cut)?;
        distributed += own_cut;
        let staker_pool = share - own_cut;
        let stakers = delegations.get(addr).unwrap_or(&empty);
        let external: u128 = stakers.values().map(|&a| a as u128).sum();
        let self_stake = (v.stake_sat as u128).saturating_sub(external);
        let bonded = self_stake + external;
        if bonded == 0 {
            v.total_earned_sat = add_u64(v.total_earned_sat, staker_pool)?;
            distributed += staker_pool;
            continue;
        }
        for (st, amt) in stakers.iter() {
            let sh = staker_pool * (*amt as u128) / bonded;
            let e = staker_rewards.entry(st.clone()).or_insert(0);
            *e = add_u64(*e, sh)?;
            distributed += sh;
        }
        let own_share = staker_pool * self_stake / bonded;
        if own_share > 0 {
            let e = staker_rewards.entry(addr.clone()).or_insert(0);
            *e = add_u64(*e, own_share)?;
            distributed += own_share;
        }
    }
    Ok(distributed)
}

/// Room left under the per-validator stake cap, `None` when the cap does not apply yet.
/// `(c*total - 10000*stake) // (10000 - c)` with floor division (may be negative).
pub fn stake_room(
    live_validator_stakes: &[u64],
    this_stake: u64,
    cap_bps: u64,
    cap_min_validators: usize,
) -> Option<i128> {
    if live_validator_stakes.len() < cap_min_validators {
        return None;
    }
    let total: i128 = live_validator_stakes.iter().map(|&s| s as i128).sum();
    let c = cap_bps as i128;
    let num = c * total - BPS as i128 * this_stake as i128;
    Some(num.div_euclid(BPS as i128 - c))
}

/// Yuma EMA of the bond: `(ema*95*1000 + stake*5*boost_pm) // (100*1000)` with
/// `boost_pm = 1000 + (score_q + 50) // 100`.
pub fn yuma_ema(ema_bond_sat: u64, stake_sat: u64, score_q: u64) -> MathResult<u64> {
    let boost_pm = 1000u128 + (score_q as u128 + 50) / 100;
    let v = (ema_bond_sat as u128)
        .checked_mul(95 * 1000)
        .and_then(|a| (stake_sat as u128).checked_mul(5 * boost_pm).and_then(|b| a.checked_add(b)))
        .ok_or(MathError::Overflow)?
        / (100 * 1000);
    u64::try_from(v).map_err(|_| MathError::Overflow)
}

/// Blocks a validator must have attested in an epoch of `heights` blocks:
/// `ceil(heights * uptime_bps / 10000)`.
pub fn epoch_attest_needed(heights: u64, uptime_bps: u64) -> u64 {
    let num = heights as u128 * uptime_bps as u128;
    ((num + BPS as u128 - 1) / BPS as u128) as u64
}

/// Epoch weight of a validator that qualified: `weight * min(attested, heights)`.
pub fn epoch_weight(weight: u128, attested: u64, heights: u64) -> MathResult<u128> {
    weight.checked_mul(attested.min(heights) as u128).ok_or(MathError::Overflow)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn needed_attestations() {
        assert_eq!(epoch_attest_needed(144, 8_000), 116);
        assert_eq!(epoch_attest_needed(12, 8_000), 10);
        assert_eq!(epoch_attest_needed(0, 8_000), 0);
    }

    #[test]
    fn stake_cap() {
        assert_eq!(stake_room(&[1; 3], 1, 1500, 7), None);
        let stakes = [100u64; 7];
        let r = stake_room(&stakes, 100, 1500, 7).unwrap();
        assert_eq!(r, (1500 * 700 - 10_000 * 100) / 8500);
    }

    #[test]
    fn pay_splits_exactly_and_never_exceeds_pool() {
        let mut vs = BTreeMap::new();
        vs.insert(
            "v1".to_string(),
            ValidatorRec { stake_sat: 1_000, nft_boost: 50, ema_bond_sat: 1_000, reputation_pm: 100_000, commission_bps: 2_000, total_earned_sat: 0 },
        );
        vs.insert(
            "v2".to_string(),
            ValidatorRec { stake_sat: 3_000, nft_boost: 0, ema_bond_sat: 3_000, reputation_pm: 100_000, commission_bps: 0, total_earned_sat: 0 },
        );
        let mut w = BTreeMap::new();
        let mut total = 0u128;
        for (a, v) in vs.iter() {
            let x = v.weight().unwrap();
            total += x;
            w.insert(a.clone(), x);
        }
        let mut del: Delegations = BTreeMap::new();
        del.entry("v1".into()).or_default().insert("s1".into(), 400);
        let mut rew = BTreeMap::new();
        let paid = pay_int(1_000_003, &w, total, None, &mut vs, &del, &mut rew).unwrap();
        assert!(paid <= 1_000_003);
        let credited: u128 = vs.values().map(|v| v.total_earned_sat as u128).sum::<u128>()
            + rew.values().map(|&x| x as u128).sum::<u128>();
        assert_eq!(credited, paid);
    }
}
