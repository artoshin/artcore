//! The validator registry: a port of `artcoin/validator/registry.py` on integer artoshi.
//!
//! Python stores ART as floats but every decision goes through `to_sat`/`from_sat`, which is exact
//! for values below 2^51, so this integer model is equivalent. v4 adds equivocation slashing (docs/27-chainlocks.md):
//! `slash` sets `slash_count`, zeroes `reputation`, burns a share of the own stake (`slashed`) and the locked NFTs.

use crate::names::{name_key, validate_name};
use crate::nft_ops::NftOverlay;
use crate::params::Params;
use artcoin_primitives::json::Json;
use std::collections::BTreeMap;

pub const BPS: u128 = 10_000;
pub const MAX_COMMISSION_BPS: u64 = 5_000;
pub const COMMISSION_COOLDOWN: i128 = 1_000;
pub const DEFAULT_COMMISSION_BPS: u64 = 2_000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Validator {
    pub address: String,
    pub stake: u64,
    pub nft_ids: Vec<String>,
    pub nft_boost: u64,
    pub registered_at: i128,
    pub active: bool,
    pub reputation_pm: i64,
    pub ema_bond: u64,
    pub total_earned: u64,
    pub slash_count: i128,
    pub exited: bool,
    pub exit_at: i128,
    pub commission_bps: u64,
    pub commission_updated_at: i128,
    pub name: String,
}

impl Validator {
    pub fn is_active(&self, p: &Params, height: i128) -> bool {
        self.active && !self.exited && height >= self.registered_at + p.min_active_blocks
    }

    /// `(100 + boost) * ema_bond * max(reputation_pm, 0)`
    pub fn weight(&self) -> u128 {
        self.weight_with(0)
    }

    /// `weight_int(extra)`: `extra` = the shielded pool's time-weighted stake of the epoch being settled
    pub fn weight_with(&self, extra: u128) -> u128 {
        (100 + self.nft_boost as u128) * (self.ema_bond as u128 + extra) * self.reputation_pm.max(0) as u128
    }

    fn view(&self) -> Json {
        Json::obj([
            ("address", Json::str(&self.address)),
            ("stake_sat", Json::Int(self.stake as i128)),
            ("nft_ids", Json::Arr(self.nft_ids.iter().map(|x| Json::str(x)).collect())),
            ("nft_boost", Json::Int(self.nft_boost as i128)),
            ("registered_at", Json::Int(self.registered_at)),
            ("active", Json::Bool(self.active)),
            ("reputation_pm", Json::Int(self.reputation_pm as i128)),
            ("ema_bond_sat", Json::Int(self.ema_bond as i128)),
            ("total_earned_sat", Json::Int(self.total_earned as i128)),
            ("slash_count", Json::Int(self.slash_count)),
            ("exited", Json::Bool(self.exited)),
            ("exit_at", Json::Int(self.exit_at)),
            ("commission_bps", Json::Int(self.commission_bps as i128)),
            ("commission_updated_at", Json::Int(self.commission_updated_at)),
            ("name", Json::str(&self.name)),
        ])
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unbond {
    pub staker: String,
    pub validator: String,
    pub amount: u64,
    pub unlock_block: i128,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Epoch {
    pub pool: i128,
    pub heights: i128,
    pub attested: BTreeMap<String, i128>,
}

/// Bonded balances at the start of an epoch (audit #2, time-weighted staking): `ext[validator][staker]`, `own[validator]`.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Boundary {
    pub ext: BTreeMap<String, BTreeMap<String, u64>>,
    pub own: BTreeMap<String, u64>,
    /// shielded pools at the start of the epoch: validator -> (shares, price in artoshi per share)
    pub pool: BTreeMap<String, (i128, i128)>,
    /// (weights only, never stored) the pool's time-weighted stake in artoshi: min(shares at the start, at the end) x start price
    pub pool_w: BTreeMap<String, i128>,
    /// rules v15: least a delegation / a pool's shares were in the epoch that ended here (only those that were reduced)
    pub low: BTreeMap<String, BTreeMap<String, u64>>,
    pub pool_low: BTreeMap<String, i128>,
}

fn low_view(low: &BTreeMap<String, BTreeMap<String, u64>>) -> Json {
    Json::Obj(low.iter().map(|(v, d)| (v.clone(), Json::Obj(d.iter().map(|(s, x)| (s.clone(), Json::Int(*x as i128))).collect()))).collect())
}

#[derive(Debug, Clone, Default)]
pub struct Registry {
    pub validators: BTreeMap<String, Validator>,
    /// `staker_balances[validator][staker]` in artoshi
    pub staker_balances: BTreeMap<String, BTreeMap<String, u64>>,
    pub staker_rewards: BTreeMap<String, u64>,
    pub unbonding: Vec<Unbond>,
    pub epochs: BTreeMap<i128, Epoch>,
    /// epoch-start snapshots of the unsettled epochs (`ValidatorRegistry.boundaries`)
    pub boundaries: BTreeMap<i128, Boundary>,
    /// artoshi the last settlement gave to shielded pools (taken by the chain right after the settlement)
    pub pool_rewards_out: BTreeMap<String, i128>,
    /// artoshi of an address locked for ever by slashing (`ValidatorRegistry.slashed`)
    pub slashed: BTreeMap<String, u64>,
    /// rules v15: `ValidatorRegistry.low`, the delegations reduced in the epoch in progress
    pub low: BTreeMap<String, BTreeMap<String, u64>>,
}

type R = Result<(), String>;

impl Registry {
    pub fn view(&self) -> Json {
        let validators = self.validators.iter().map(|(a, v)| (a.clone(), v.view())).collect();
        let balances = self
            .staker_balances
            .iter()
            .filter_map(|(v, d)| {
                let m: BTreeMap<String, Json> =
                    d.iter().filter(|(_, x)| **x != 0).map(|(s, x)| (s.clone(), Json::Int(*x as i128))).collect();
                if m.is_empty() { None } else { Some((v.clone(), Json::Obj(m))) }
            })
            .collect();
        let rewards = self
            .staker_rewards
            .iter()
            .filter(|(_, x)| **x != 0)
            .map(|(a, x)| (a.clone(), Json::Int(*x as i128)))
            .collect();
        let unbonding = self
            .unbonding
            .iter()
            .map(|e| {
                Json::obj([
                    ("staker", Json::str(&e.staker)),
                    ("validator", Json::str(&e.validator)),
                    ("amount", Json::Int(e.amount as i128)),
                    ("unlock_block", Json::Int(e.unlock_block)),
                ])
            })
            .collect();
        let epochs = self
            .epochs
            .iter()
            .map(|(n, e)| {
                (
                    n.to_string(),
                    Json::obj([
                        ("pool", Json::Int(e.pool)),
                        ("heights", Json::Int(e.heights)),
                        ("attested", Json::Obj(e.attested.iter().map(|(a, c)| (a.clone(), Json::Int(*c))).collect())),
                    ]),
                )
            })
            .collect();
        let mut out = Json::obj([
            ("validators", Json::Obj(validators)),
            ("staker_balances", Json::Obj(balances)),
            ("staker_rewards", Json::Obj(rewards)),
            ("unbonding_queue", Json::Arr(unbonding)),
            ("epochs", Json::Obj(epochs)),
        ]);
        if !self.boundaries.is_empty() {
            let b: BTreeMap<String, Json> = self
                .boundaries
                .iter()
                .map(|(n, b)| {
                    let ext = b
                        .ext
                        .iter()
                        .map(|(v, d)| (v.clone(), Json::Obj(d.iter().map(|(s, x)| (s.clone(), Json::Int(*x as i128))).collect())))
                        .collect();
                    let own = b.own.iter().map(|(v, x)| (v.clone(), Json::Int(*x as i128))).collect();
                    let mut o = Json::obj([("ext", Json::Obj(ext)), ("own", Json::Obj(own))]);
                    if !b.pool.is_empty() {
                        let pool: BTreeMap<String, Json> =
                            b.pool.iter().map(|(v, (sh, pr))| (v.clone(), Json::Arr(vec![Json::Int(*sh), Json::Int(*pr)]))).collect();
                        if let Json::Obj(m) = &mut o {
                            m.insert("pool".to_string(), Json::Obj(pool));
                        }
                    }
                    if let Json::Obj(m) = &mut o {
                        if !b.low.is_empty() {
                            m.insert("low".to_string(), low_view(&b.low));
                        }
                        if !b.pool_low.is_empty() {
                            m.insert("pool_low".to_string(), Json::Obj(b.pool_low.iter().map(|(v, x)| (v.clone(), Json::Int(*x))).collect()));
                        }
                    }
                    (n.to_string(), o)
                })
                .collect();
            if let Json::Obj(m) = &mut out {
                m.insert("boundaries".to_string(), Json::Obj(b));
            }
        }
        if !self.low.is_empty() {
            if let Json::Obj(m) = &mut out {
                m.insert("low".to_string(), low_view(&self.low));
            }
        }
        let slashed: BTreeMap<String, Json> =
            self.slashed.iter().filter(|(_, x)| **x != 0).map(|(a, x)| (a.clone(), Json::Int(*x as i128))).collect();
        if !slashed.is_empty() {
            if let Json::Obj(m) = &mut out {
                m.insert("slashed".to_string(), Json::Obj(slashed));
            }
        }
        out
    }

    // ---- locked money ----
    fn external(&self, validator: &str) -> u128 {
        self.staker_balances.get(validator).map_or(0, |d| d.values().map(|&a| a as u128).sum())
    }

    fn self_stake(&self, v: &Validator) -> u128 {
        (v.stake as u128).saturating_sub(self.external(&v.address))
    }

    /// Artoshi of `address` that are locked: own stake (unless exited), delegations, unbonding.
    pub fn locked_of(&self, address: &str) -> i128 {
        let mut tot: u128 = 0;
        if let Some(v) = self.validators.get(address) {
            if !v.exited {
                tot += self.self_stake(v);
            }
        }
        for d in self.staker_balances.values() {
            if let Some(a) = d.get(address) {
                tot += *a as u128;
            }
        }
        for e in &self.unbonding {
            if e.staker == address {
                tot += e.amount as u128;
            }
        }
        tot += self.slashed.get(address).copied().unwrap_or(0) as u128;
        tot as i128
    }

    pub fn get_active<'a>(&'a self, p: &'a Params, height: i128) -> impl Iterator<Item = &'a Validator> {
        self.validators.values().filter(move |v| v.is_active(p, height))
    }

    pub fn has_active(&self, p: &Params, height: i128) -> bool {
        self.get_active(p, height).next().is_some()
    }

    fn stake_room(&self, p: &Params, validator: &str) -> Option<i128> {
        self.stake_room_with(p, validator, &BTreeMap::new())
    }

    /// `extra[address]` = stake a validator holds outside the registry (its shielded pool): it counts against the cap too.
    pub fn stake_room_with(&self, p: &Params, validator: &str, extra: &BTreeMap<String, i128>) -> Option<i128> {
        let live: Vec<(&String, &Validator)> = self.validators.iter().filter(|(_, x)| !x.exited && x.active).collect();
        if live.len() < p.stake_cap_min_validators {
            return None;
        }
        let v = self.validators.get(validator)?;
        let add = |a: &str| extra.get(a).copied().unwrap_or(0);
        let total: i128 = live.iter().map(|(a, x)| x.stake as i128 + add(a)).sum();
        let c = p.stake_cap_bps as i128;
        Some((c * total - BPS as i128 * (v.stake as i128 + add(validator))).div_euclid(BPS as i128 - c))
    }

    pub fn stake_required(p: &Params, height: i128) -> u64 {
        let era = (height / p.halving_interval as i128).max(0) as u32;
        let shifted = (p.validator_stake_min as u128) << era.min(4);
        shifted.min(p.validator_stake_min as u128 * 16) as u64
    }

    // ---- names ----
    fn check_name(&self, raw: &str, address: &str) -> Result<String, String> {
        let clean = validate_name(raw)?;
        let key = name_key(&clean);
        for (a, v) in &self.validators {
            if a != address && !v.exited && !v.name.is_empty() && name_key(&v.name) == key {
                return Err(format!("Name '{clean}' is already taken"));
            }
        }
        Ok(clean)
    }

    pub fn set_name(&mut self, address: &str, raw: &str) -> R {
        match self.validators.get(address) {
            None => return Err("Not a registered validator".into()),
            Some(v) if v.exited => return Err("Not a registered validator".into()),
            Some(v) if !v.name.is_empty() => return Err("Name already set; it cannot be changed".into()),
            _ => {}
        }
        let clean = self.check_name(raw, address)?;
        if let Some(v) = self.validators.get_mut(address) {
            v.name = clean;
        }
        Ok(())
    }

    // ---- register ----
    #[allow(clippy::too_many_arguments)]
    pub fn register(
        &mut self,
        p: &Params,
        address: &str,
        burn_ids: &[String],
        lock_ids: &[String],
        nfts: &mut NftOverlay,
        current_height: i128,
        spendable: u64,
        name: &str,
    ) -> R {
        if current_height < p.validator_phase_start as i128 {
            return Err("Validator phase not started yet".into());
        }
        let stake_req = Self::stake_required(p, current_height);
        if let Some(v) = self.validators.get(address) {
            if !v.exited {
                return Err("Already registered".into());
            }
            if v.slash_count > 0 {
                return Err("This address was slashed and can never register again".into());
            }
        }
        let clean_name = if name.is_empty() { String::new() } else { self.check_name(name, address)? };
        if spendable < stake_req {
            return Err("Insufficient stake".into());
        }
        if burn_ids.len() != p.validator_nft_burn {
            return Err("Wrong number of NFTs to burn".into());
        }
        if lock_ids.len() != p.validator_nft_lock {
            return Err("Wrong number of NFTs to lock".into());
        }
        let every: Vec<&String> = burn_ids.iter().chain(lock_ids.iter()).collect();
        let unique: std::collections::BTreeSet<&String> = every.iter().copied().collect();
        if unique.len() != every.len() {
            return Err("The same NFT is listed twice".into());
        }
        for id in &every {
            match nfts.get(id) {
                None => return Err("NFT not found".into()),
                Some(n) if n.owner != address => return Err("NFT is not your property".into()),
                Some(n) if !n.staked_to.is_empty() => return Err("NFT is already locked".into()),
                _ => {}
            }
        }
        let nft_boost: u64 = lock_ids.iter().filter_map(|id| nfts.get(id).map(|n| n.boost_pct)).sum();
        let carried = self.validators.get(address).map_or(0, |o| o.total_earned);
        self.validators.insert(
            address.to_string(),
            Validator {
                address: address.to_string(),
                stake: stake_req,
                nft_ids: lock_ids.to_vec(),
                nft_boost,
                registered_at: current_height,
                active: true,
                reputation_pm: 100_000,
                ema_bond: stake_req,
                total_earned: carried,
                slash_count: 0,
                exited: false,
                exit_at: 0,
                commission_bps: DEFAULT_COMMISSION_BPS,
                commission_updated_at: 0,
                name: clean_name,
            },
        );
        for id in burn_ids {
            nfts.remove(id);
        }
        for id in lock_ids {
            if let Some(n) = nfts.get(id) {
                let mut locked = n.clone();
                locked.staked_to = address.to_string();
                nfts.put(locked);
            }
        }
        Ok(())
    }

    // ---- stake / unstake ----
    pub fn stake(&mut self, p: &Params, staker: &str, validator: &str, amt: u64, spendable: u64) -> R {
        let (exited, active) = match self.validators.get(validator) {
            None => return Err("Validator not found".into()),
            Some(v) => (v.exited, v.active),
        };
        if amt == 0 {
            return Err("Amount must be greater than 0".into());
        }
        if exited || !active {
            return Err("Validator is not accepting stake".into());
        }
        if staker != validator && amt < p.delegator_min_stake {
            return Err("Below the minimum delegation".into());
        }
        if let Some(room) = self.stake_room(p, validator) {
            if amt as i128 > room {
                return Err("Validator is at its stake cap".into());
            }
        }
        if spendable < amt {
            return Err("Insufficient balance".into());
        }
        let e = self.staker_balances.entry(validator.to_string()).or_default().entry(staker.to_string()).or_insert(0);
        *e += amt;
        let v = self.validators.get_mut(validator).ok_or("Validator not found")?;
        v.stake += amt;
        // stake() does not touch ema_bond (time-weighted: it moves only per block, in `yuma_check`)
        Ok(())
    }

    pub fn unstake(&mut self, p: &Params, staker: &str, validator: &str, amt: u64, height: i128) -> R {
        if !self.validators.contains_key(validator) {
            return Err("Validator not found".into());
        }
        let staked = self.staker_balances.get(validator).and_then(|d| d.get(staker)).copied().unwrap_or(0);
        if amt == 0 {
            return Err("Amount must be greater than 0".into());
        }
        if amt > staked {
            return Err("Exceeds stake".into());
        }
        let left = staked - amt;
        if left > 0 && left < p.delegator_min_stake {
            return Err("Leave either nothing or at least the minimum delegation".into());
        }
        let d = self.staker_balances.entry(validator.to_string()).or_default();
        if left == 0 {
            d.remove(staker);
        } else {
            d.insert(staker.to_string(), left);
        }
        if let Some(v) = self.validators.get_mut(validator) {
            let before = v.stake;
            v.stake -= amt;
            // weight earned by time cannot outlive the stake: ema_bond shrinks in proportion to the stake that leaves
            if before > 0 {
                v.ema_bond = (v.ema_bond as u128 * v.stake as u128 / before as u128) as u64;
            }
        }
        if height + 1 >= p.epoch_low_height as i128 {
            let e = self.low.entry(validator.to_string()).or_default().entry(staker.to_string()).or_insert(left);
            *e = (*e).min(left);
        }
        self.unbonding.push(Unbond {
            staker: staker.to_string(),
            validator: validator.to_string(),
            amount: amt,
            unlock_block: height + p.unbonding_blocks,
        });
        Ok(())
    }

    pub fn exit_validator(&mut self, address: &str, height: i128, p: &Params, nfts: &mut NftOverlay) -> R {
        let v = match self.validators.get(address) {
            None => return Err("Validator not found".into()),
            Some(v) if v.exited => return Err("Already exited".into()),
            Some(v) => v.clone(),
        };
        let unlock = height + p.unbonding_blocks;
        let own = self.self_stake(&v);
        let delegations: Vec<(String, u64)> = self
            .staker_balances
            .get(address)
            .map(|d| d.iter().map(|(k, x)| (k.clone(), *x)).collect())
            .unwrap_or_default();
        for (d_addr, amt) in delegations {
            if amt > 0 {
                self.unbonding.push(Unbond { staker: d_addr, validator: address.to_string(), amount: amt, unlock_block: unlock });
            }
        }
        self.staker_balances.remove(address);
        if own > 0 {
            self.unbonding.push(Unbond { staker: address.to_string(), validator: address.to_string(), amount: own as u64, unlock_block: unlock });
        }
        for id in &v.nft_ids {
            if let Some(n) = nfts.get(id) {
                let mut released = n.clone();
                released.staked_to = String::new();
                nfts.put(released);
            }
        }
        if let Some(vm) = self.validators.get_mut(address) {
            vm.active = false;
            vm.exited = true;
            vm.exit_at = height;
            vm.stake = 0;
            vm.nft_ids = vec![];
            vm.nft_boost = 0;
        }
        for ep in self.epochs.values_mut() {
            ep.attested.remove(address);
        }
        Ok(())
    }

    /// v4 `ValidatorRegistry.slash`: equivocation penalty (the evidence is checked by the caller).
    pub fn slash(&mut self, address: &str, reporter: &str, height: i128, p: &Params, nfts: &mut NftOverlay) -> R {
        let v = match self.validators.get(address) {
            None => return Err("Validator not found".into()),
            Some(v) if v.slash_count > 0 => return Err("Validator already slashed".into()),
            Some(v) => v.clone(),
        };
        if !v.exited {
            let locked = v.nft_ids.clone();
            self.exit_validator(address, height, p, nfts)?;
            for id in &locked {
                nfts.remove(id); // burned, not released
            }
        }
        let mut cut: u64 = 0;
        for e in self.unbonding.iter_mut() {
            if e.staker == address && e.validator == address {
                let take = (e.amount as u128 * p.slash_bps as u128 / BPS) as u64;
                e.amount -= take;
                cut += take;
            }
        }
        self.unbonding.retain(|e| e.amount > 0);
        if cut > 0 {
            *self.slashed.entry(address.to_string()).or_insert(0) += cut;
        }
        let forfeit = v.total_earned as u128 + self.staker_rewards.get(address).copied().unwrap_or(0) as u128;
        self.staker_rewards.remove(address);
        if forfeit > 0 {
            *self.staker_rewards.entry(reporter.to_string()).or_insert(0) += forfeit as u64;
        }
        if let Some(vm) = self.validators.get_mut(address) {
            vm.total_earned = 0;
            vm.slash_count += 1;
            vm.reputation_pm = 0;
            vm.active = false;
        }
        for ep in self.epochs.values_mut() {
            ep.attested.remove(address);
        }
        Ok(())
    }

    pub fn set_commission(&mut self, address: &str, bps: i128, height: i128) -> R {
        let v = self.validators.get_mut(address).ok_or("Validator not found")?;
        if bps < 0 || bps > MAX_COMMISSION_BPS as i128 {
            return Err("Commission out of range".into());
        }
        let since = height - v.commission_updated_at;
        if v.commission_updated_at > 0 && since < COMMISSION_COOLDOWN {
            return Err("Commission can only change again later".into());
        }
        v.commission_bps = bps as u64;
        v.commission_updated_at = height;
        Ok(())
    }

    /// `claim`: everything owed to `who` (staker rewards + a validator's own earnings), zeroed.
    pub fn claim(&mut self, who: &str) -> Option<u64> {
        let a1 = self.staker_rewards.get(who).copied().unwrap_or(0);
        let a2 = self.validators.get(who).map_or(0, |v| v.total_earned);
        let sat = a1 as u128 + a2 as u128;
        if sat == 0 {
            return None;
        }
        self.staker_rewards.insert(who.to_string(), 0);
        if let Some(v) = self.validators.get_mut(who) {
            v.total_earned = 0;
        }
        Some(sat as u64)
    }

    // ---- epochs / rewards ----
    pub fn epoch_block(&mut self, p: &Params, height: i128, pool: i128) {
        let ep = self.epochs.entry(height / p.epoch_blocks as i128).or_default();
        ep.pool += pool;
        ep.heights += 1;
    }

    /// Rules v16: rewards nobody is left to receive join the pool of the running epoch (burned if it has none).
    pub fn epoch_return(&mut self, p: &Params, height: i128, artoshi: i128) {
        if let Some(ep) = self.epochs.get_mut(&(height / p.epoch_blocks as i128)) {
            ep.pool += artoshi.max(0);
        }
    }

    pub fn epoch_attest(&mut self, p: &Params, validator: &str, height: i128) {
        if let Some(ep) = self.epochs.get_mut(&(height / p.epoch_blocks as i128)) {
            *ep.attested.entry(validator.to_string()).or_insert(0) += 1;
        }
    }

    /// Epoch to settle when block `block_index` is processed.
    pub fn epoch_due(p: &Params, block_index: i128) -> Option<i128> {
        let k = block_index - (p.attest_window as i128 - 1);
        let e = p.epoch_blocks as i128;
        if k >= e && k % e == 0 { Some(k / e - 1) } else { None }
    }

    /// Validators of higher-scoring blocks earn more bond: `ema = (ema*95*1000 + stake*5*boost) // 100000`.
    pub fn yuma_check(&mut self, p: &Params, score_q: u64, height: i128) {
        let boost_pm = 1000u128 + (score_q as u128 + 50) / 100;
        for v in self.validators.values_mut() {
            if v.is_active(p, height) {
                v.ema_bond = ((v.ema_bond as u128 * 95 * 1000 + v.stake as u128 * 5 * boost_pm) / (100 * 1000)) as u64;
            }
        }
    }

    pub fn process_unbonding(&mut self, height: i128) {
        self.unbonding.retain(|e| height < e.unlock_block);
    }

    /// Call after block `block_index` was applied: if it closed an epoch, remember the balances the next epoch starts with.
    /// v5 governance: the bonded stake (`registry._snapshot(None)`): delegations > 0 of every validator, own stake > 0 of the
    /// validators that have not exited.
    pub fn bonded_snapshot(&self) -> crate::governance::Snap {
        let mut s = crate::governance::Snap::default();
        for (v, d) in &self.staker_balances {
            let row: BTreeMap<String, u64> = d.iter().filter(|(_, x)| **x > 0).map(|(k, x)| (k.clone(), *x)).collect();
            if !row.is_empty() {
                s.ext.insert(v.clone(), row);
            }
        }
        for (a, v) in &self.validators {
            if !v.exited {
                let own = self.self_stake(v);
                if own > 0 {
                    s.own.insert(a.clone(), own as u64);
                }
            }
        }
        s
    }

    /// v5 governance: may `address` vote? (`registry.has_bonded_stake`)
    pub fn has_bonded_stake(&self, address: &str) -> bool {
        if let Some(v) = self.validators.get(address) {
            if !v.exited && self.self_stake(v) > 0 {
                return true;
            }
        }
        self.staker_balances.values().any(|d| d.get(address).copied().unwrap_or(0) > 0)
    }

    pub fn epoch_boundary(&mut self, p: &Params, block_index: i128, pools: &BTreeMap<String, (i128, i128)>, pool_low: BTreeMap<String, i128>) {
        let e = p.epoch_blocks as i128;
        if (block_index + 1) % e != 0 {
            return;
        }
        let mut b = Boundary::default();
        for (v, d) in &self.staker_balances {
            let row: BTreeMap<String, u64> = d.iter().filter(|(_, x)| **x > 0).map(|(s, x)| (s.clone(), *x)).collect();
            if !row.is_empty() {
                b.ext.insert(v.clone(), row);
            }
        }
        for (a, v) in &self.validators {
            if !v.exited {
                let own = self.self_stake(v);
                if own > 0 {
                    b.own.insert(a.clone(), own as u64);
                }
            }
        }
        for (v, (sh, pr)) in pools {
            if *sh > 0 {
                b.pool.insert(v.clone(), (*sh, *pr));
            }
        }
        b.low = std::mem::take(&mut self.low);
        b.pool_low = pool_low;
        self.boundaries.insert((block_index + 1) / e, b);
    }

    /// min(start snapshot, end snapshot) per staker and per validator, or None when a snapshot is missing (legacy rule).
    fn time_weights(&self, epoch_no: i128) -> Option<Boundary> {
        let empty = Boundary::default();
        let a = if epoch_no == 0 { Some(&empty) } else { self.boundaries.get(&epoch_no) }?;
        let b = self.boundaries.get(&(epoch_no + 1))?;
        let mut w = Boundary::default();
        for (v, row) in &a.ext {
            let later = b.ext.get(v);
            let low = b.low.get(v);
            let m: BTreeMap<String, u64> = row
                .iter()
                .map(|(st, x)| (st.clone(), (*x).min(later.and_then(|l| l.get(st)).copied().unwrap_or(0)).min(low.and_then(|l| l.get(st)).copied().unwrap_or(*x))))
                .filter(|(_, x)| *x > 0)
                .collect();
            if !m.is_empty() {
                w.ext.insert(v.clone(), m);
            }
        }
        for (v, x) in &a.own {
            let m = (*x).min(b.own.get(v).copied().unwrap_or(0));
            if m > 0 {
                w.own.insert(v.clone(), m);
            }
        }
        for (v, (sh_a, price_a)) in &a.pool {
            let sh_b = b.pool.get(v).map(|x| x.0).unwrap_or(0);
            let m = (*sh_a).min(sh_b).min(b.pool_low.get(v).copied().unwrap_or(*sh_a)) * price_a;
            if m > 0 {
                w.pool_w.insert(v.clone(), m);
            }
        }
        Some(w)
    }

    pub fn settle_epoch(&mut self, p: &Params, epoch_no: i128) {
        let tw = self.time_weights(epoch_no);
        self.pool_rewards_out.clear();
        self.boundaries.retain(|n, _| *n > epoch_no);
        let ep = match self.epochs.remove(&epoch_no) {
            Some(e) if e.pool > 0 && e.heights > 0 => e,
            _ => return,
        };
        let need = (ep.heights * p.uptime_bps as i128 + BPS as i128 - 1).div_euclid(BPS as i128);
        let mut weights: BTreeMap<String, u128> = BTreeMap::new();
        for (addr, n) in &ep.attested {
            match self.validators.get(addr) {
                Some(v) if !v.exited && v.active && *n >= need => {
                    let extra = tw.as_ref().and_then(|t| t.pool_w.get(addr)).copied().unwrap_or(0).max(0) as u128;
                    weights.insert(addr.clone(), v.weight_with(extra) * (*n).min(ep.heights) as u128);
                }
                _ => {}
            }
        }
        if weights.is_empty() {
            return;
        }
        let total: u128 = weights.values().sum::<u128>().max(1);
        self.pay_int(ep.pool.max(0) as u128, &weights, total, tw.as_ref());
    }

    /// `_pay_int`: every step a floor division; dust is not minted.
    fn pay_int(&mut self, pool: u128, weights: &BTreeMap<String, u128>, total_w: u128, tw: Option<&Boundary>) {
        for (addr, w) in weights {
            let share = pool * w / total_w;
            let (commission, stake) = match self.validators.get(addr) {
                Some(v) => (v.commission_bps as u128, v.stake as u128),
                None => continue,
            };
            let own_cut = share * commission / BPS;
            if let Some(v) = self.validators.get_mut(addr) {
                v.total_earned += own_cut as u64;
            }
            let staker_pool = share - own_cut;
            let (stakers, external, self_stake): (Vec<(String, u64)>, u128, u128) = match tw {
                None => {
                    let st: Vec<(String, u64)> = self
                        .staker_balances
                        .get(addr)
                        .map(|d| d.iter().map(|(k, x)| (k.clone(), *x)).collect())
                        .unwrap_or_default();
                    let ext: u128 = st.iter().map(|(_, a)| *a as u128).sum();
                    (st, ext, stake.saturating_sub(ext))
                }
                // audit #2: only what stayed bonded for the whole epoch counts
                Some(t) => {
                    let st: Vec<(String, u64)> = t.ext.get(addr).map(|d| d.iter().map(|(k, x)| (k.clone(), *x)).collect()).unwrap_or_default();
                    let ext: u128 = st.iter().map(|(_, a)| *a as u128).sum();
                    (st, ext, t.own.get(addr).copied().unwrap_or(0) as u128)
                }
            };
            let pool_w: u128 = tw.and_then(|t| t.pool_w.get(addr)).copied().unwrap_or(0).max(0) as u128;
            let bonded = self_stake + external + pool_w;
            if bonded == 0 {
                if let Some(v) = self.validators.get_mut(addr) {
                    v.total_earned += staker_pool as u64;
                }
                continue;
            }
            for (st, amt) in stakers {
                let sh = staker_pool * amt as u128 / bonded;
                *self.staker_rewards.entry(st).or_insert(0) += sh as u64;
            }
            let own_share = staker_pool * self_stake / bonded;
            if own_share > 0 {
                *self.staker_rewards.entry(addr.clone()).or_insert(0) += own_share as u64;
            }
            if pool_w > 0 {
                // the shielded pool's part: handed to the pool, which streams it in (assets::spool)
                let ps = staker_pool * pool_w / bonded;
                if ps > 0 {
                    *self.pool_rewards_out.entry(addr.clone()).or_insert(0) += ps as i128;
                }
            }
        }
    }

    /// What the last settlement gave to shielded pools: {validator: artoshi}. The chain streams it into the pools.
    pub fn take_pool_rewards(&mut self) -> BTreeMap<String, i128> {
        std::mem::take(&mut self.pool_rewards_out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::Nft;
    use artcoin_primitives::ARTOSHI;

    fn params() -> Params {
        Params { validator_phase_start: 10, validator_stake_min: 100 * ARTOSHI, ..Params::mainnet() }
    }

    fn nfts(n: usize, owner: &str) -> BTreeMap<String, Nft> {
        (0..n)
            .map(|i| {
                let id = format!("n{i:02}");
                let mut x = Nft::mint(&id, i as u64, "m", 6000, 0, "Common", 5, 0);
                x.nft_id = id.clone();
                x.owner = owner.to_string();
                (id, x)
            })
            .collect()
    }

    fn ids(from: usize, to: usize) -> Vec<String> {
        (from..to).map(|i| format!("n{i:02}")).collect()
    }

    const RICH: u64 = 1_000 * ARTOSHI;

    #[test]
    fn phase_start() {
        let p = params();
        let map = nfts(20, "a");
        let mut reg = Registry::default();
        let mut ov = NftOverlay::new(&map);
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 9, RICH, "").is_err());
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, RICH, "").is_ok());
    }

    #[test]
    fn already_registered_even_when_rich_with_free_nfts() {
        let p = params();
        let map = nfts(40, "a");
        let mut reg = Registry::default();
        let mut ov = NftOverlay::new(&map);
        reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, RICH, "").unwrap();
        let e = reg.register(&p, "a", &ids(20, 30), &ids(30, 40), &mut ov, 11, RICH, "").unwrap_err();
        assert!(e.contains("Already registered"), "{e}");
    }

    #[test]
    fn stake_and_nft_list_rules() {
        let p = params();
        let map = nfts(25, "a");
        let mut reg = Registry::default();
        let mut ov = NftOverlay::new(&map);
        let req = Registry::stake_required(&p, 10);
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, req - 1, "").unwrap_err().contains("stake"));
        assert!(reg.register(&p, "a", &ids(0, 11), &ids(11, 21), &mut ov, 10, RICH, "").unwrap_err().contains("burn"));
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(10, 21), &mut ov, 10, RICH, "").unwrap_err().contains("lock"));
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(9, 19), &mut ov, 10, RICH, "").unwrap_err().contains("twice"));
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, req, "").is_ok());
        assert_eq!(reg.validators["a"].stake, req);
        assert_eq!(reg.validators["a"].nft_boost, 50);
    }

    #[test]
    fn nft_ownership_and_locks() {
        let p = params();
        let mut map = nfts(20, "a");
        map.get_mut("n03").unwrap().owner = "someone-else".into();
        let mut reg = Registry::default();
        let mut ov = NftOverlay::new(&map);
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, RICH, "").unwrap_err().contains("property"));
        let mut map = nfts(20, "a");
        map.get_mut("n15").unwrap().staked_to = "other".into();
        let mut ov = NftOverlay::new(&map);
        assert!(reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, RICH, "").unwrap_err().contains("locked"));
    }

    #[test]
    fn earnings_survive_exit_and_reregistration() {
        let p = params();
        let map = nfts(40, "a");
        let mut reg = Registry::default();
        let mut ov = NftOverlay::new(&map);
        reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, RICH, "").unwrap();
        reg.validators.get_mut("a").unwrap().total_earned = 777;
        reg.exit_validator("a", 50, &p, &mut ov).unwrap();
        assert!(reg.validators["a"].exited && reg.validators["a"].stake == 0);
        assert_eq!(ov.get("n10").unwrap().staked_to, "");
        reg.register(&p, "a", &ids(20, 30), &ids(30, 40), &mut ov, 60, RICH, "").unwrap();
        assert_eq!(reg.validators["a"].total_earned, 777);
        assert_eq!(reg.validators["a"].registered_at, 60);
    }

    #[test]
    fn stake_required_doubles_per_era_up_to_16x() {
        let p = params();
        let h = p.halving_interval as i128;
        let base = p.validator_stake_min;
        assert_eq!(Registry::stake_required(&p, 0), base);
        assert_eq!(Registry::stake_required(&p, h), 2 * base);
        assert_eq!(Registry::stake_required(&p, 3 * h), 8 * base);
        assert_eq!(Registry::stake_required(&p, 4 * h), 16 * base);
        assert_eq!(Registry::stake_required(&p, 9 * h), 16 * base);
    }

    #[test]
    fn uptime_epochs() {
        let p = Params { epoch_blocks: 12, attest_window: 3, ..Params::mainnet() };
        assert_eq!(Registry::epoch_due(&p, 13), None);
        assert_eq!(Registry::epoch_due(&p, 14), Some(0));
        assert_eq!(Registry::epoch_due(&p, 26), Some(1));
        assert_eq!(Registry::epoch_due(&p, 27), None);
    }

    #[test]
    fn a_late_delegator_earns_nothing_for_the_epoch_audit_2() {
        let (mut p, mut reg) = registered();
        p.epoch_blocks = 12;
        p.attest_window = 3;
        let own = reg.validators["v"].stake;
        reg.staker_balances.entry("v".into()).or_default().insert("L".into(), 100 * ARTOSHI);
        reg.validators.get_mut("v").unwrap().stake += 100 * ARTOSHI;
        reg.epoch_boundary(&p, 11, &BTreeMap::new(), BTreeMap::new()); // epoch 1 starts: L is bonded
        reg.staker_balances.get_mut("v").unwrap().insert("W".into(), 10_000 * ARTOSHI);
        reg.validators.get_mut("v").unwrap().stake += 10_000 * ARTOSHI;
        reg.epoch_boundary(&p, 23, &BTreeMap::new(), BTreeMap::new()); // epoch 2 starts: W is in, but was not there for epoch 1
        assert_eq!(reg.boundaries.len(), 2);
        let mut att = BTreeMap::new();
        att.insert("v".to_string(), 12i128);
        reg.epochs.insert(1, Epoch { pool: 1000 * ARTOSHI as i128, heights: 12, attested: att });
        reg.settle_epoch(&p, 1);
        assert_eq!(reg.staker_rewards.get("W").copied().unwrap_or(0), 0);
        let l = reg.staker_rewards["L"] as u128;
        let o = reg.staker_rewards["v"] as u128;
        assert!(l > 0 && o > 0);
        // pro rata to what was bonded for the whole epoch: L : own stake = 100 ART : own (integer floors allowed)
        let (lhs, rhs) = (l * own as u128, o * (100 * ARTOSHI) as u128);
        assert!(lhs.abs_diff(rhs) <= own as u128 + 100 * ARTOSHI as u128, "{lhs} vs {rhs}");
        assert_eq!(reg.boundaries.keys().copied().collect::<Vec<_>>(), vec![2]); // epoch 1's start snapshot is spent
    }

    #[test]
    fn the_pool_gets_a_time_weighted_part_and_a_late_whale_adds_none() {
        let (mut p, mut reg) = registered();
        p.epoch_blocks = 12;
        p.attest_window = 3;
        let own = reg.validators["v"].stake;
        let mut start = BTreeMap::new();
        start.insert("v".to_string(), (100i128, 100_000_000i128)); // epoch 1 starts with 100 shares at 1 ART
        reg.epoch_boundary(&p, 11, &start, BTreeMap::new());
        let mut end = BTreeMap::new();
        end.insert("v".to_string(), (100i128 + 10_000, 100_000_000i128)); // a whale arrived DURING epoch 1
        reg.epoch_boundary(&p, 23, &end, BTreeMap::new());
        let mut att = BTreeMap::new();
        att.insert("v".to_string(), 12i128);
        reg.epochs.insert(1, Epoch { pool: 1000 * ARTOSHI as i128, heights: 12, attested: att });
        reg.settle_epoch(&p, 1);
        let got = reg.take_pool_rewards()["v"] as u128;
        let o = reg.staker_rewards["v"] as u128;
        // weights: own stake vs the pool's 100 ART (the whale's 10 000 do not count)
        let (lhs, rhs) = (got * own as u128, o * 100 * ARTOSHI as u128);
        assert!(lhs.abs_diff(rhs) <= own as u128 + 100 * ARTOSHI as u128, "{lhs} vs {rhs}");
        assert!(reg.take_pool_rewards().is_empty()); // taken once
    }

    #[test]
    fn the_stake_cap_counts_pool_money_like_the_python_reference() {
        let (mut p, mut reg) = registered();
        p.stake_cap_min_validators = 2;
        p.stake_cap_bps = 6000;
        let mut a = reg.validators["v"].clone();
        a.stake = 102_400_000_000; // 1024 ART
        reg.validators.insert("v".into(), a.clone());
        reg.validators.insert("w".into(), a);
        assert_eq!(reg.stake_room_with(&p, "v", &BTreeMap::new()), Some(51_200_000_000)); // 512 ART
        let mut extra = BTreeMap::new();
        extra.insert("v".to_string(), 10_000_000_000i128); // its pool already holds 100 ART
        assert_eq!(reg.stake_room_with(&p, "v", &extra), Some(41_200_000_000)); // 412 ART
    }

    fn registered() -> (Params, Registry) {
        let p = params();
        let map = nfts(20, "v");
        let mut reg = Registry::default();
        let mut ov = NftOverlay::new(&map);
        reg.register(&p, "v", &ids(0, 10), &ids(10, 20), &mut ov, 10, RICH, "").unwrap();
        (p, reg)
    }

    #[test]
    fn min_delegation_applies_to_others_but_not_to_the_validator_itself() {
        let (p, mut reg) = registered();
        let tiny = p.delegator_min_stake - 1;
        assert!(reg.stake(&p, "someone", "v", tiny, RICH).unwrap_err().contains("minimum"));
        assert!(reg.stake(&p, "v", "v", tiny, RICH).is_ok());
        assert!(reg.stake(&p, "someone", "v", p.delegator_min_stake, RICH).is_ok());
    }

    #[test]
    fn stake_rules() {
        let (p, mut reg) = registered();
        assert!(reg.stake(&p, "s", "nobody", ARTOSHI, RICH).is_err());
        assert!(reg.stake(&p, "s", "v", 0, RICH).is_err());
        assert!(reg.stake(&p, "s", "v", ARTOSHI, ARTOSHI - 1).unwrap_err().contains("balance"));
        reg.stake(&p, "s", "v", 5 * ARTOSHI, RICH).unwrap();
        let v = &reg.validators["v"];
        assert_eq!(v.stake, p.validator_stake_min + 5 * ARTOSHI);
        // stake() leaves ema_bond alone (it is time-weighted: only `yuma_check` moves it, once per block)
        assert_eq!(v.ema_bond, p.validator_stake_min);
        assert_eq!(reg.locked_of("s"), 5 * ARTOSHI as i128);
        // unstake: all of it, or leave at least the minimum
        assert!(reg.unstake(&p, "s", "v", 5 * ARTOSHI + 1, 20).is_err());
        assert!(reg.unstake(&p, "s", "v", 5 * ARTOSHI - p.delegator_min_stake / 2, 20).is_err());
        reg.unstake(&p, "s", "v", 2 * ARTOSHI, 20).unwrap();
        assert_eq!(reg.unbonding[0].unlock_block, 20 + p.unbonding_blocks);
        assert_eq!(reg.locked_of("s"), 5 * ARTOSHI as i128); // 3 staked + 2 unbonding
        reg.process_unbonding(20 + p.unbonding_blocks - 1);
        assert_eq!(reg.unbonding.len(), 1);
        reg.process_unbonding(20 + p.unbonding_blocks);
        assert!(reg.unbonding.is_empty());
        assert_eq!(reg.locked_of("s"), 3 * ARTOSHI as i128);
    }

    #[test]
    fn exit_unbonds_everyone_and_releases_nfts() {
        let (p, mut reg) = registered();
        reg.stake(&p, "s", "v", 5 * ARTOSHI, RICH).unwrap();
        let map = nfts(20, "v");
        let mut ov = NftOverlay::new(&map);
        reg.exit_validator("v", 100, &p, &mut ov).unwrap();
        assert!(reg.unbonding.iter().any(|u| u.staker == "s" && u.amount == 5 * ARTOSHI));
        assert!(reg.unbonding.iter().any(|u| u.staker == "v" && u.amount == p.validator_stake_min));
        assert_eq!(reg.locked_of("v"), p.validator_stake_min as i128); // only the unbonding part
        assert!(reg.staker_balances.get("v").is_none());
        assert!(reg.exit_validator("v", 101, &p, &mut ov).is_err());
        assert!(reg.stake(&p, "s", "v", ARTOSHI, RICH).is_err());
    }

    #[test]
    fn commission_rules() {
        let (_p, mut reg) = registered();
        assert!(reg.set_commission("v", 5_001, 100).is_err());
        assert!(reg.set_commission("v", -1, 100).is_err());
        reg.set_commission("v", 5_000, 100).unwrap();
        assert!(reg.set_commission("v", 10, 100 + COMMISSION_COOLDOWN - 1).is_err());
        reg.set_commission("v", 10, 100 + COMMISSION_COOLDOWN).unwrap();
        assert_eq!(reg.validators["v"].commission_bps, 10);
    }

    #[test]
    fn names_are_unique_but_an_exited_validators_name_is_free_again() {
        let p = params();
        let mut map = nfts(40, "a");
        for i in 20..40 {
            map.get_mut(&format!("n{i:02}")).unwrap().owner = "b".into();
        }
        let mut reg = Registry::default();
        let mut ov = NftOverlay::new(&map);
        reg.register(&p, "a", &ids(0, 10), &ids(10, 20), &mut ov, 10, RICH, "Acme Corp").unwrap();
        // same name, different spelling -> taken
        let e = reg.register(&p, "b", &ids(20, 30), &ids(30, 40), &mut ov, 10, RICH, "acme-corp").unwrap_err();
        assert!(e.contains("taken"), "{e}");
        reg.exit_validator("a", 20, &p, &mut ov).unwrap();
        reg.register(&p, "b", &ids(20, 30), &ids(30, 40), &mut ov, 21, RICH, "acme-corp").unwrap();
        assert_eq!(reg.validators["b"].name, "acme-corp");
    }
}
