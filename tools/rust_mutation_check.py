"""Mutation check for the Rust consensus rules: break one rule at a time and make sure the golden-chain
replay FAILS. A surviving mutant means a rule no vector isolates (or a redundant defence).

Run from the repo root:   python3 tools/rust_mutation_check.py
Expected survivors (reviewed, see docs/16-rust-core.md section "Mutation check"): rules that a second rule
always catches first (duplicate tx vs nonce, empty recipient vs address check, ...), the action
dispatch (no actions in stage A) and the arithmetic-identity mutants.
"""
import os, sys
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "artcoin-rs"))
import subprocess, sys
MUTS = [
 ("consensus/src/chain.rs","tx.amount < 0 || tx.fee < 0 ||","false || tx.fee < 0 ||"),
 ("consensus/src/chain.rs","tx.amount > max_supply || tx.fee > max_supply","tx.fee > max_supply"),
 ("consensus/src/chain.rs","if tx.recipient.is_empty() {","if false {"),
 ("consensus/src/chain.rs","&& !is_valid_address(&tx.recipient)","&& false"),
 ("consensus/src/chain.rs","if seen.contains(&h) || self.confirmed.contains(&h) {","if seen.contains(&h) {"),
 ("consensus/src/chain.rs","if seen.contains(&h) || self.confirmed.contains(&h) {","if self.confirmed.contains(&h) {"),
 ("consensus/src/chain.rs","if tx.sender == ZERO_ADDR || tx.sender.is_empty() {","if false {"),
 ("consensus/src/chain.rs","if tx.signature.is_empty() || tx.public_key.is_empty() {","if false {"),
 ("consensus/src/chain.rs","Some(a) if a != tx.sender =>","Some(a) if false && a != tx.sender =>"),
 ("consensus/src/chain.rs","if let Err(e) = verify_signature(&tx.public_key, &tx.signature, &h) {","if let Err(e) = Err::<(), artcoin_crypto::SigError>(artcoin_crypto::SigError::NotHex).or(Ok::<(), artcoin_crypto::SigError>(())) {"),
 ("consensus/src/chain.rs","if !self.state.chain_id.is_empty() && tx.chain_id != self.state.chain_id {","if false {"),
 ("consensus/src/chain.rs","if tx.memo.chars().count() > max_memo {","if false {"),
 ("consensus/src/chain.rs","tx.amount < self.p.min_tx_amount as i128 {","tx.amount < 0 {"),
 ("consensus/src/chain.rs","if (tx.fee as u128) < tx.calc_min_fee(&self.p) {","if false {"),
 ("consensus/src/chain.rs","if tx.nonce <= last_n {","if false {"),
 ("consensus/src/chain.rs","if self.balance(&tx.sender) - *sp < need {","if false {"),
 ("consensus/src/chain.rs","if t != \"transfer\" {\n                return Err(BlockError::Unsupported","if false {\n                return Err(BlockError::Unsupported"),
 ("consensus/src/chain.rs","            return bad(\"Unknown transaction type\");","            seen.insert(h.clone());"),
 ("consensus/src/chain.rs","if cb.tx_type != \"coinbase\" {","if false {"),
 ("consensus/src/chain.rs","if cb.sender != ZERO_ADDR ||","if false ||"),
 ("consensus/src/chain.rs","cb.recipient.is_empty() {","false {"),
 ("consensus/src/chain.rs","|| cb.fee != 0 ||","|| false ||"),
 ("consensus/src/chain.rs","if cb.nonce != block.index {","if false {"),
 ("consensus/src/chain.rs","if tx.tx_type == \"coinbase\" {\n                return Err(BlockError::Invalid(\"More than one","if false {\n                return Err(BlockError::Invalid(\"More than one"),
 ("consensus/src/chain.rs","if self.state.utxo.total_supply() + minted > self.p.max_supply as i128 {","if false {"),
 ("consensus/src/chain.rs","*e = (*e).max(tx.nonce);","*e = tx.nonce;"),
 ("consensus/src/block_check.rs","if block.hash != block.compute_hash() {","if false {"),
 ("consensus/src/block_check.rs","if block.difficulty < 0 {","if false {"),
 ("consensus/src/block_check.rs","if block.index != ctx.chain_len as i128 {","if false {"),
 ("consensus/src/block_check.rs","if block.difficulty != required as i128 {","if false {"),
 ("consensus/src/block_check.rs","if !meets_difficulty(&block.hash, required as i128) {","if false {"),
 ("consensus/src/block_check.rs","if block.merkle_root != block.expected_merkle_root() {","if false {"),
 ("consensus/src/block_check.rs","if !block.transactions.iter().any(|t| t.tx_type == \"coinbase\") {","if false {"),
 ("consensus/src/block_check.rs","if coinbase_total > max_allowed {","if false {"),
 ("consensus/src/block_check.rs","if block_ts < prev_ts {","if false {"),
 ("consensus/src/block_check.rs","if 2 * block_ts <= twice_median {","if false {"),
 ("consensus/src/chain.rs","let expected = rewards::miner_base_reward(&self.p, block.index.max(0) as u64, false);","let expected = rewards::miner_base_reward(&self.p, block.index.max(0) as u64, false) + 1;"),
 ("consensus/src/rewards.rs","p.block_reward >> e","p.block_reward >> (e + 0) >> 0 | 0"),
]
MUTS_NFT = [
 ("consensus/src/chain.rs","if tx.amount != want as i128 {","if false {"),
 ("consensus/src/chain.rs","if t != \"nft_transfer\" && tx.recipient != ZERO_ADDR {","if false {"),
 ("consensus/src/chain.rs","if !is_valid_address(&tx.recipient) || tx.recipient == who {","if tx.recipient == who {"),
 ("consensus/src/chain.rs","if !is_valid_address(&tx.recipient) || tx.recipient == who {","if !is_valid_address(&tx.recipient) {"),
 ("consensus/src/chain.rs","None => return bad(\"NFT not found\"),\n            };\n            if nft.owner != who {","None => return bad(\"NFT not found\"),\n            };\n            if false {"),
 ("consensus/src/chain.rs","if unique.len() != ids.len() {","if false {"),
 ("consensus/src/chain.rs",".filter(|s| !s.is_empty() && s.chars().count() <= 128)",".filter(|s| s.chars().count() <= 128)"),
 ("consensus/src/chain.rs",".filter(|s| !s.is_empty() && s.chars().count() <= 128)",".filter(|s| !s.is_empty())"),
 ("consensus/src/chain.rs",".filter(|ids| !ids.is_empty())",""),
 ("consensus/src/chain.rs","for id in &ids {\n            nfts.remove(id);\n        }","for _id in &ids {\n        }"),
 ("consensus/src/chain.rs","    } else {\n        MAX_ACTION_MEMO\n    }","    } else {\n        100_000\n    }"),
 ("consensus/src/chain.rs","    } else if crate::assets::is_batch_type(t) {\n        crate::assets::MAX_BATCH_MEMO","    } else if crate::assets::is_batch_type(t) {\n        100_000"),
 ("consensus/src/assets/mod.rs","if sale.per_address != 0 && had + qty > sale.per_address {","if false {"),
 ("consensus/src/assets/mod.rs","if moves.iter().any(|(k, _)| *k == key) {","if false {"),
 ("consensus/src/assets/mod.rs","    if col.minted + entries.len() as i128 > col.max_supply {","    if false {"),
 ("consensus/src/nft_ops.rs","if !nfts.iter().all(|n| n.rarity == rarity) {","if false {"),
 ("consensus/src/nft_ops.rs","if needed == 0 {","if false {"),
 ("consensus/src/nft_ops.rs","if nfts.len() != needed {","if nfts.len() < needed {"),
 ("consensus/src/nft_ops.rs","if n.owner != owner {","if false {"),
 ("consensus/src/nft_ops.rs","generation: parents.iter().map(|n| n.generation).max().unwrap_or(0) + 1,","generation: parents.iter().map(|n| n.generation).max().unwrap_or(0),"),
 ("consensus/src/nft_ops.rs","burned_count: parents.iter().map(|n| n.burned_count + 1).sum(),","burned_count: parents.iter().map(|n| n.burned_count).sum(),"),
 ("consensus/src/nft_ops.rs","((2 * v.iter().sum::<u128>() + n) / (2 * n)) as u64","(v.iter().sum::<u128>() / n) as u64"),
 ("consensus/src/nft_ops.rs","if n.block_idx < best.block_idx { n } else { best }","if n.block_idx <= best.block_idx { n } else { best }"),
 ("consensus/src/nft_ops.rs","sorted.concat()","ids.concat()"),
 ("consensus/src/nft_ops.rs","\"Common\" => 10 * ARTOSHI,","\"Common\" => 11 * ARTOSHI,"),
 ("consensus/src/nft_ops.rs","\"Uncommon\" => 25 * ARTOSHI,","\"Uncommon\" => 26 * ARTOSHI,"),
 ("consensus/src/nft_ops.rs","\"Rare\" => 60 * ARTOSHI,","\"Rare\" => 61 * ARTOSHI,"),
 ("consensus/src/nft_ops.rs","\"Epic\" => 150 * ARTOSHI,","\"Epic\" => 151 * ARTOSHI,"),
 ("consensus/src/nft_ops.rs","\"Legendary\" => 400 * ARTOSHI,","\"Legendary\" => 401 * ARTOSHI,"),
 ("consensus/src/nft_ops.rs","\"Uncommon\" => 5,\n        \"Rare\" => 3,","\"Uncommon\" => 6,\n        \"Rare\" => 3,"),
 ("consensus/src/pyjson.rs","if depth > MAX_DEPTH {\n            return None;\n        }\n        self.i += 1;\n        let mut v","if false {\n            return None;\n        }\n        self.i += 1;\n        let mut v"),
 ("consensus/src/pyjson.rs","b'N' if self.lit(\"NaN\") => Some(PyJson::Float),","b'N' if false => Some(PyJson::Float),"),
 ("consensus/src/pyjson.rs","m.insert(k, v);","m.entry(k).or_insert(v);"),
]
MUTS_REG = [
 # ---- registry.rs ----
 ("consensus/src/registry.rs","if current_height < p.validator_phase_start as i128 {","if false {"),
 ("consensus/src/registry.rs","if !v.exited {\n                return Err(\"Already registered\".into());","if false {\n                return Err(\"Already registered\".into());"),
 ("consensus/src/registry.rs","if spendable < stake_req {","if false {"),
 ("consensus/src/registry.rs","if burn_ids.len() != p.validator_nft_burn {","if burn_ids.len() < p.validator_nft_burn {"),
 ("consensus/src/registry.rs","if lock_ids.len() != p.validator_nft_lock {","if lock_ids.len() < p.validator_nft_lock {"),
 ("consensus/src/registry.rs","if unique.len() != every.len() {","if false {"),
 ("consensus/src/registry.rs","None => return Err(\"NFT not found\".into()),\n                Some(n) if n.owner != address","None => {},\n                Some(n) if n.owner != address"),
 ("consensus/src/registry.rs","Some(n) if n.owner != address => return Err(\"NFT is not your property\".into()),","Some(n) if false && n.owner != address => return Err(\"NFT is not your property\".into()),"),
 ("consensus/src/registry.rs","Some(n) if !n.staked_to.is_empty() => return Err(\"NFT is already locked\".into()),","Some(n) if false && !n.staked_to.is_empty() => return Err(\"NFT is already locked\".into()),"),
 ("consensus/src/registry.rs","let carried = self.validators.get(address).map_or(0, |o| o.total_earned);","let carried = 0;"),
 ("consensus/src/registry.rs","ema_bond: stake_req,","ema_bond: stake_req + 1,"),
 ("consensus/src/registry.rs","commission_bps: DEFAULT_COMMISSION_BPS,","commission_bps: 2_001,"),
 ("consensus/src/registry.rs","for id in burn_ids {\n            nfts.remove(id);\n        }","for _id in burn_ids {\n        }"),
 ("consensus/src/registry.rs","locked.staked_to = address.to_string();","locked.staked_to = String::new();"),
 ("consensus/src/registry.rs","if exited || !active {","if false {"),
 ("consensus/src/registry.rs","if staker != validator && amt < p.delegator_min_stake {","if amt < p.delegator_min_stake {"),
 ("consensus/src/registry.rs","if staker != validator && amt < p.delegator_min_stake {","if false {"),
 ("consensus/src/registry.rs","if amt as i128 > room {","if false {"),
 ("consensus/src/registry.rs","if spendable < amt {","if false {"),
 ("consensus/src/registry.rs","v.ema_bond = ((v.ema_bond as u128 * 9 + v.stake as u128) / 10) as u64;","v.ema_bond = ((v.ema_bond as u128 * 8 + v.stake as u128 * 2) / 10) as u64;"),
 ("consensus/src/registry.rs","if amt > staked {","if false {"),
 ("consensus/src/registry.rs","if left > 0 && left < p.delegator_min_stake {","if false {"),
 ("consensus/src/registry.rs","unlock_block: height + p.unbonding_blocks,\n        });\n        Ok(())","unlock_block: height + p.unbonding_blocks + 1,\n        });\n        Ok(())"),
 ("consensus/src/registry.rs","if left == 0 {\n            d.remove(staker);","if false {\n            d.remove(staker);"),
 ("consensus/src/registry.rs","Some(v) if v.exited => return Err(\"Already exited\".into()),","Some(v) if false && v.exited => return Err(\"Already exited\".into()),"),
 ("consensus/src/registry.rs","self.staker_balances.remove(address);\n        if own > 0 {","if own > 0 {"),
 ("consensus/src/registry.rs","if own > 0 {\n            self.unbonding.push","if false {\n            self.unbonding.push"),
 ("consensus/src/registry.rs","released.staked_to = String::new();","released.staked_to = address.to_string();"),
 ("consensus/src/registry.rs","for ep in self.epochs.values_mut() {\n            ep.attested.remove(address);\n        }","for _ep in self.epochs.values_mut() {\n        }"),
 ("consensus/src/registry.rs","vm.nft_boost = 0;","vm.nft_boost = vm.nft_boost;"),
 ("consensus/src/registry.rs","if bps < 0 || bps > MAX_COMMISSION_BPS as i128 {","if bps < 0 || bps > 10_000 {"),
 ("consensus/src/registry.rs","if v.commission_updated_at > 0 && since < COMMISSION_COOLDOWN {","if false {"),
 ("consensus/src/registry.rs","if v.commission_updated_at > 0 && since < COMMISSION_COOLDOWN {","if since < COMMISSION_COOLDOWN {"),
 ("consensus/src/registry.rs","v.commission_updated_at = height;\n        Ok(())","Ok(())"),
 ("consensus/src/registry.rs","self.staker_rewards.insert(who.to_string(), 0);\n        if let Some(v)","if let Some(v)"),
 ("consensus/src/registry.rs","v.total_earned = 0;\n        }\n        Some(sat as u64)","}\n        Some(sat as u64)"),
 ("consensus/src/registry.rs","if k >= e && k % e == 0 { Some(k / e - 1) } else { None }","if k >= e && k % e == 0 { Some(k / e) } else { None }"),
 ("consensus/src/registry.rs","let k = block_index - (p.attest_window as i128 - 1);","let k = block_index - p.attest_window as i128;"),
 ("consensus/src/registry.rs","(v.ema_bond as u128 * 95 * 1000 + v.stake as u128 * 5 * boost_pm)","(v.ema_bond as u128 * 94 * 1000 + v.stake as u128 * 6 * boost_pm)"),
 ("consensus/src/registry.rs","let boost_pm = 1000u128 + (score_q as u128 + 50) / 100;","let boost_pm = 1000u128 + (score_q as u128) / 100;"),
 ("consensus/src/registry.rs","if v.is_active(p, height) {\n                v.ema_bond","if v.active {\n                v.ema_bond"),
 ("consensus/src/registry.rs","self.unbonding.retain(|e| height < e.unlock_block);","self.unbonding.retain(|e| height <= e.unlock_block);"),
 ("consensus/src/registry.rs","let need = (ep.heights * p.uptime_bps as i128 + BPS as i128 - 1).div_euclid(BPS as i128);","let need = (ep.heights * p.uptime_bps as i128).div_euclid(BPS as i128);"),
 ("consensus/src/registry.rs","Some(v) if !v.exited && v.active && *n >= need => {","Some(v) if !v.exited && v.active => {"),
 ("consensus/src/registry.rs","weights.insert(addr.clone(), v.weight() * (*n).min(ep.heights) as u128);","weights.insert(addr.clone(), v.weight());"),
 ("consensus/src/registry.rs","let own_cut = share * commission / BPS;","let own_cut = share * commission / BPS + 1;"),
 ("consensus/src/registry.rs","let self_stake = stake.saturating_sub(external);\n            let bonded","let self_stake = stake;\n            let bonded"),
 ("consensus/src/registry.rs","if !v.exited {\n                tot += self.self_stake(v);","if true {\n                tot += self.self_stake(v);"),
 ("consensus/src/registry.rs","if e.staker == address {\n                tot += e.amount as u128;\n            }","if false {\n                tot += e.amount as u128;\n            }"),
 ("consensus/src/registry.rs","if let Some(a) = d.get(address) {\n                tot += *a as u128;","if let Some(_a) = d.get(address) {\n                tot += 0;"),
 ("consensus/src/registry.rs","self.active && !self.exited && height >= self.registered_at + p.min_active_blocks","self.active && !self.exited && height > self.registered_at + p.min_active_blocks"),
 ("consensus/src/registry.rs","if live.len() < p.stake_cap_min_validators {","if live.len() <= p.stake_cap_min_validators {"),
 ("consensus/src/registry.rs","let live: Vec<&Validator> = self.validators.values().filter(|x| !x.exited && x.active).collect();","let live: Vec<&Validator> = self.validators.values().collect();"),
 ("consensus/src/registry.rs","(c * total - BPS as i128 * v.stake as i128).div_euclid(BPS as i128 - c)","(c * total - BPS as i128 * v.stake as i128) / (BPS as i128 - c) + 1"),
 ("consensus/src/registry.rs","Some(v) if !v.name.is_empty() => return Err(\"Name already set; it cannot be changed\".into()),","Some(v) if false && !v.name.is_empty() => return Err(\"Name already set; it cannot be changed\".into()),"),
 ("consensus/src/registry.rs","if a != address && !v.exited && !v.name.is_empty() && name_key(&v.name) == key {","if a != address && !v.name.is_empty() && name_key(&v.name) == key {"),
 ("consensus/src/registry.rs","if a != address && !v.exited && !v.name.is_empty() && name_key(&v.name) == key {","if a != address && !v.exited && !v.name.is_empty() && v.name == clean {"),
 # ---- chain.rs ----
 ("consensus/src/chain.rs","if tx.amount != 0 || tx.fee != 0 || tx.timestamp != 0 {","if tx.amount != 0 || tx.fee != 0 {"),
 ("consensus/src/chain.rs","if tx.amount != 0 || tx.fee != 0 || tx.timestamp != 0 {","if tx.fee != 0 || tx.timestamp != 0 {"),
 ("consensus/src/chain.rs","if tx.amount != 0 || tx.fee != 0 || tx.timestamp != 0 {","if tx.amount != 0 || tx.timestamp != 0 {"),
 ("consensus/src/chain.rs","if tx.recipient != ZERO_ADDR {\n            return bad(\"Invalid attestation: recipient","if false {\n            return bad(\"Invalid attestation: recipient"),
 ("consensus/src/chain.rs","if !(sc.block_index - w <= height && height <= sc.block_index - 1) {","if !(height <= sc.block_index - 1) {"),
 ("consensus/src/chain.rs","if !(sc.block_index - w <= height && height <= sc.block_index - 1) {","if !(sc.block_index - w <= height) {"),
 ("consensus/src/chain.rs","if height < self.p.validator_phase_start as i128 {","if false {"),
 ("consensus/src/chain.rs","if !matches {","if false {"),
 ("consensus/src/chain.rs","if sc.attest.contains(&key) || self.state.attest_book.get(&height).map_or(false, |s| s.contains(&tx.sender)) {","if sc.attest.contains(&key) {"),
 ("consensus/src/chain.rs","if sc.attest.contains(&key) || self.state.attest_book.get(&height).map_or(false, |s| s.contains(&tx.sender)) {","if self.state.attest_book.get(&height).map_or(false, |s| s.contains(&tx.sender)) {"),
 ("consensus/src/chain.rs","Some(v) if v.is_active(&self.p, height) => {}","Some(_) => {}"),
 ("consensus/src/chain.rs","Some(v) if v.is_active(&self.p, height) => {}","Some(v) if v.is_active(&self.p, sc.block_index) => {}"),
 ("consensus/src/chain.rs","let pool_applies = tip >= self.p.validator_phase_start as i128 && self.state.registry.has_active(&self.p, tip);","let pool_applies = tip >= self.p.validator_phase_start as i128 && self.state.registry.has_active(&self.p, tip + 1);"),
 ("consensus/src/chain.rs","reg.epoch_attest(&self.p, &tx.sender, tx.nonce);","reg.epoch_attest(&self.p, &tx.sender, tx.nonce + 1);"),
 ("consensus/src/chain.rs","reg.yuma_check(&self.p, total_q, tip);","reg.yuma_check(&self.p, total_q, tip + 1);"),
 ("consensus/src/chain.rs","reg.process_unbonding(tip);","reg.process_unbonding(tip + 1);"),
 ("consensus/src/chain.rs","reg.epoch_block(&self.p, block.index, rewards::validator_pool_amount(&self.p, idx_u) as i128);","reg.epoch_block(&self.p, block.index, 0);"),
 ("consensus/src/chain.rs","if let Some(due) = Registry::epoch_due(&self.p, block.index) {","if let Some(due) = Registry::epoch_due(&self.p, block.index - 1) {"),
 ("consensus/src/chain.rs","let minted: i128 = cb.amount + sc.mints.iter().map(|m| m.2 as i128).sum::<i128>();","let minted: i128 = cb.amount;"),
 ("consensus/src/chain.rs","self.state.utxo.add(key, 0, addr, *sat as i128, block.index);","self.state.utxo.add(key, 0, addr, *sat as i128, block.index + 1);"),
 ("consensus/src/chain.rs","let key = sha256_hex(format!(\"claim:{}\", tx_hash).as_bytes());","let key = sha256_hex(format!(\"claim:{}x\", tx_hash).as_bytes());"),
 ("consensus/src/chain.rs","\"validator_register\" => Some(self.p.validator_burn),","\"validator_register\" => Some(0),"),
 ("consensus/src/chain.rs","Some(PyJson::Str(s)) => Some(s.clone()),\n                    Some(_) => None,","Some(PyJson::Str(s)) => Some(s.clone()),\n                    Some(_) => Some(String::new()),"),
 ("consensus/src/chain.rs","Some(b) if (0..=10_000).contains(&b) => {","Some(b) if (0..=100_000).contains(&b) => {"),
 ("consensus/src/chain.rs",".and_then(|v| v.as_int()).filter(|a| *a > 0);",".and_then(|v| v.as_int());"),
 ("consensus/src/chain.rs","(self.state.utxo.get_balance(addr) - sc.reg.locked_of(addr)).max(0)","self.state.utxo.get_balance(addr)"),
 ("consensus/src/chain.rs","(self.balance_in(sc, addr) - *sc.spent.get(addr).unwrap_or(&0)).max(0)","self.balance_in(sc, addr)"),
]
MUTS_GOV = [
 ("consensus/src/governance.rs","if self.proposals.contains_key(prop_id) {","if false {"),
 ("consensus/src/governance.rs","if prop.status != \"voting\" {\n            return Err(\"Voting has ended\".into());","if false {\n            return Err(\"Voting has ended\".into());"),
 ("consensus/src/governance.rs","if choice != \"yes\" && choice != \"no\" {","if false {"),
 ("consensus/src/governance.rs","if choice != \"yes\" && choice != \"no\" {","if choice != \"yes\" {"),
 ("consensus/src/governance.rs","if prop.voters.contains(voter) {","if false {"),
 ("consensus/src/governance.rs","if choice == \"yes\" {\n            prop.votes_yes += weight as u128;","if choice == \"no\" {\n            prop.votes_yes += weight as u128;"),
 ("consensus/src/governance.rs",".filter(|x| x.status == \"voting\" && x.created_at + p.gov_voting_period <= height)",".filter(|x| x.created_at + p.gov_voting_period <= height)"),
 ("consensus/src/governance.rs",".filter(|x| x.status == \"voting\" && x.created_at + p.gov_voting_period <= height)",".filter(|x| x.status == \"voting\" && x.created_at + p.gov_voting_period < height)"),
 ("consensus/src/governance.rs","let quorum = total_supply * p.gov_quorum_bps as u128 / 10_000;","let quorum = total_supply * p.gov_quorum_bps as u128 / 100_000;"),
 ("consensus/src/governance.rs","prop.votes_yes + prop.votes_no < quorum","prop.votes_yes + prop.votes_no <= quorum"),
 ("consensus/src/governance.rs","} else if prop.votes_yes > prop.votes_no {","} else if prop.votes_yes >= prop.votes_no {"),
 ("consensus/src/governance.rs","if prop.status != \"voting\" {\n                return;","if false {\n                return;"),
 ("consensus/src/chain.rs","\"gov_propose\" => Some(self.p.gov_proposal_cost),","\"gov_propose\" => Some(0),"),
 ("consensus/src/chain.rs","Some(d) if !d.is_empty() => d,\n                    _ => return bad(\"Invalid gov_propose payload\"),","Some(d) => d,\n                    _ => return bad(\"Invalid gov_propose payload\"),"),
 ("consensus/src/chain.rs","if title.is_empty() {\n                    return bad(\"Proposal needs a title\");","if false {\n                    return bad(\"Proposal needs a title\");"),
 ("consensus/src/chain.rs","let ptype = if ptype.is_empty() { \"text\".to_string() } else { ptype };","let ptype = ptype;"),
 ("consensus/src/chain.rs","let id: String = tx_hash.chars().take(16).collect();","let id: String = tx_hash.chars().take(15).collect();"),
 ("consensus/src/chain.rs","sc.gov.create(who, &title, &desc, &ptype, &value, tip, &id)","sc.gov.create(who, &title, &desc, &ptype, &value, tip + 1, &id)"),
 ("consensus/src/chain.rs","Some(PyJson::Str(s)) => Some(s.clone()),\n                        Some(_) => None,\n                    }\n                };","Some(PyJson::Str(s)) => Some(s.clone()),\n                        Some(_) => Some(String::new()),\n                    }\n                };"),
 ("consensus/src/chain.rs","(d.as_ref().map_or(false, |d| !d.is_empty()), prop, choice)","(true, prop, choice)"),
 ("consensus/src/chain.rs","let weight = u64::try_from(self.spendable_in(sc, who)).unwrap_or(u64::MAX);\n                sc.gov.vote","let weight = u64::try_from(self.balance_in(sc, who)).unwrap_or(u64::MAX);\n                sc.gov.vote"),
 ("consensus/src/chain.rs","let weight = u64::try_from(self.spendable_in(sc, who)).unwrap_or(u64::MAX);\n                sc.gov.vote","let weight = u64::try_from(self.state.utxo.get_balance(who)).unwrap_or(u64::MAX);\n                sc.gov.vote"),
 ("consensus/src/chain.rs","let due = gov.due(&self.p, block.index);","let due = gov.due(&self.p, tip);"),
 ("consensus/src/chain.rs","let supply = self.state.utxo.total_supply().max(0) as u128;","let supply = (self.state.utxo.total_supply().max(0) as u128) / 2;"),
]
MUTS_FORK = [
 ("consensus/src/fork.rs","if cache.iter().any(|b| b.hash == block.hash) {\n        return true;","if false {\n        return true;"),
 ("consensus/src/fork.rs","if cache.len() >= cap {","if cache.len() > cap {"),
 ("consensus/src/fork.rs","if work_of(b) < work_of(&cache[worst]) {","if work_of(b) <= work_of(&cache[worst]) {"),
 ("consensus/src/fork.rs","if work_of(block) <= work_of(&cache[worst]) {\n            return false;","if work_of(block) < work_of(&cache[worst]) {\n            return false;"),
 ("consensus/src/fork.rs","if work_of(block) <= work_of(&cache[worst]) {\n            return false;","if false {\n            return false;"),
 ("consensus/src/fork.rs","cache.remove(worst);","cache.remove(0);"),
 ("consensus/src/fork.rs","if block.hash != block.compute_hash() {\n            return Err(BlockError::Header(crate::block_check::HeaderError::InvalidHash));","if false {\n            return Err(BlockError::Header(crate::block_check::HeaderError::InvalidHash));"),
 ("consensus/src/fork.rs","if self.chain.pow_enabled()\n            && (block.difficulty <= 0\n                ||","if false\n            && (block.difficulty <= 0\n                ||"),
 ("consensus/src/fork.rs","&& (block.difficulty <= 0\n                || (block.difficulty <= u64::MAX as i128 && compact_to_target(block.difficulty as u64) > max_target(&self.p)))","&& (block.difficulty <= 0)"),
 ("consensus/src/fork.rs","&& (block.difficulty <= 0\n                || (block.difficulty <= u64::MAX as i128 && compact_to_target(block.difficulty as u64) > max_target(&self.p)))","&& (compact_to_target(block.difficulty as u64) > max_target(&self.p))"),
 ("consensus/src/fork.rs","if !meets_difficulty(&block.hash, block.difficulty) {\n            return bad(\"PoAW requirement not met\");","if false {\n            return bad(\"PoAW requirement not met\");"),
 ("consensus/src/fork.rs","if block.timestamp > now + self.p.max_future_drift as i128 {","if false {"),
 ("consensus/src/fork.rs","if self.bad.contains(&block.hash) {","if false {"),
 ("consensus/src/fork.rs","if self.side.iter().any(|b| b.hash == block.hash) {\n            return Ok(Outcome::Orphan);","if false {\n            return Ok(Outcome::Orphan);"),
 ("consensus/src/fork.rs","if !cache_put(&mut self.side, self.p.max_side_blocks, block) {\n            return Ok(Outcome::Orphan);\n        }","cache_put(&mut self.side, self.p.max_side_blocks, block);"),
 ("consensus/src/fork.rs","cache_put(&mut self.orphans, self.p.max_orphans, block);\n        if let Some(o)","if let Some(o)"),
 ("consensus/src/fork.rs","if let Some(o) = self.reconsider_descendants(block, now) {\n            return Ok(o);\n        }","let _ = 0;"),
 ("consensus/src/fork.rs","Some(par) if par.index == cur.index - 1 => {","Some(par) => {"),
 ("consensus/src/fork.rs","if (fork_at as i128) < self.blocks.len() as i128 - self.p.max_reorg_depth {","if (fork_at as i128) <= self.blocks.len() as i128 - self.p.max_reorg_depth {"),
 ("consensus/src/fork.rs","if (fork_at as i128) < self.blocks.len() as i128 - self.p.max_reorg_depth {","if false {"),
 ("consensus/src/fork.rs","if work_sum(branch.iter()) <= work_sum(self.blocks[fork_at..].iter()) {","if work_sum(branch.iter()) < work_sum(self.blocks[fork_at..].iter()) {"),
 ("consensus/src/fork.rs","if work_sum(branch.iter()) <= work_sum(self.blocks[fork_at..].iter()) {","if self.blocks.len() >= fork_at + branch.len() {"),
 ("consensus/src/fork.rs","if kids.is_empty() && h != block.hash {","if kids.is_empty() {"),
 ("consensus/src/fork.rs","if seen >= self.p.max_side_blocks {\n                break;","if false {\n                break;"),
 ("consensus/src/fork.rs","self.bad.insert(blk.hash.clone());\n                self.side.retain(|b| b.hash != blk.hash);","self.side.retain(|b| b.hash != blk.hash);"),
 ("consensus/src/fork.rs","self.bad.insert(blk.hash.clone());\n                self.side.retain(|b| b.hash != blk.hash);","self.bad.insert(blk.hash.clone());"),
 ("consensus/src/fork.rs","self.side.retain(|b| !(new_hashes.contains(&b.hash) || b.index < fork_at as i128 - depth));","self.side.retain(|b| !(b.index < fork_at as i128 - depth));"),
 ("consensus/src/fork.rs","self.side.retain(|b| !(new_hashes.contains(&b.hash) || b.index < fork_at as i128 - depth));","self.side.retain(|b| !(new_hashes.contains(&b.hash)));"),
 ("consensus/src/fork.rs","self.orphans.retain(|b| !new_hashes.contains(&b.hash));","let _ = &new_hashes;"),
 ("consensus/src/fork.rs","if !new_hashes.contains(&blk.hash) {\n                cache_put(&mut self.side, self.p.max_side_blocks, &blk);\n            }","let _ = &blk;"),
 ("consensus/src/fork.rs","let kids: Vec<Block> = self.orphans.iter().filter(|b| b.previous_hash == block.hash).cloned().collect();","let kids: Vec<Block> = vec![];"),
 ("consensus/src/fork.rs","self.orphans.retain(|b| b.hash != ch.hash);","let _ = &ch;"),
]
MUTS_STORE = [
 ("store/src/lib.rs","if state.hash() != snap.state_hash {","if false {"),
 ("store/src/lib.rs","if state.tip_height as i128 != snap.height {","if false {"),
 ("store/src/lib.rs","if top < snap.height {","if false {"),
 ("store/src/lib.rs","if b.index != h || b.hash != b.compute_hash() || blocks.last().map_or(false, |l: &Block| l.hash != b.previous_hash) {","if false {"),
 ("store/src/lib.rs","if blocks.len() as i128 != snap.height + 1 {","if false {"),
 ("store/src/lib.rs","if self.meta_get(\"rs_schema\")?.as_deref() != Some(SNAPSHOT_SCHEMA) {","if false {"),
 ("store/src/lib.rs","if s.height >= height {\n                self.clear_snapshot()?;","if false {\n                self.clear_snapshot()?;"),
 ("store/src/lib.rs","if s.height >= height {\n                self.clear_snapshot()?;","if s.height > height {\n                self.clear_snapshot()?;"),
 ("store/src/lib.rs","while common >= 0 && self.store.hash_at(common)?.as_deref() != Some(blocks[common as usize].hash.as_str()) {","while false {"),
 ("store/src/lib.rs","self.store.rewrite_from(common + 1, &blocks[(common + 1) as usize..])?;","self.store.rewrite_from(tip, &blocks[tip as usize..])?;"),
 ("store/src/lib.rs","if self.snapshot_every > 0 && (tip as u64) % self.snapshot_every == 0 {","if false {"),
 ("store/src/lib.rs","if stored != chain_id {","if false {"),
 ("store/src/lib.rs","Some(h) if h != genesis.hash =>","Some(h) if false && h != genesis.hash =>"),
 ("store/src/lib.rs","if b.index != height {\n                return Err(StoreError::CorruptBlock","if false {\n                return Err(StoreError::CorruptBlock"),
 ("store/src/lib.rs","Ok(o) => return Err(StoreError::CorruptBlock { height, reason: format!(\"did not extend the chain: {o:?}\") }),","Ok(_) => {}"),
 ("store/src/lib.rs","if snapshot_every > 0 && pc.report.replayed >= snapshot_every {","if false {"),
 ("store/src/lib.rs","let keep = 12usize.max(p.attest_window as usize + 1);","let keep = 2usize;"),
 ("store/src/lib.rs","all[all.len().saturating_sub(KEEP)..].to_vec()","vec![]"),
 ("consensus/src/restore.rs","let (anchor_time, block1_ts) = if pow { (view_anchor, view_anchor) } else { (None, view_anchor) };","let (anchor_time, block1_ts) = (view_anchor, view_anchor);"),
 ("consensus/src/restore.rs","UtxoSet::from_unspent_in_order(&unspent)","{ let mut u = unspent.clone(); u.sort(); UtxoSet::from_unspent_in_order(&u) }"),
 ("consensus/src/chain.rs","if state.chain_id != fresh.state.chain_id {","if false {"),
 ("consensus/src/chain.rs","if last.index != height || last.hash != state.tip_hash || last.hash != last.compute_hash() {","if false {"),
 ("consensus/src/chain.rs","if w[1].index != w[0].index + 1 || w[1].previous_hash != w[0].hash {","if false {"),
 ("consensus/src/chain.rs","let ts: Vec<i128> = tail.iter().rev().take(11).rev().map(|b| b.timestamp).collect();","let ts: Vec<i128> = tail.iter().rev().take(3).rev().map(|b| b.timestamp).collect();"),
 ("consensus/src/chain.rs","anchor_time: if pow { state.anchor_time } else { None },","anchor_time: state.anchor_time,"),
 ("consensus/src/chain.rs","tail.iter().rev().take(p.attest_window as usize + 1).rev().map(|b| (b.index, b.hash.clone())).collect();","tail.iter().rev().take(1).rev().map(|b| (b.index, b.hash.clone())).collect();"),
 ("consensus/src/chain.rs","c.remember(confirmed);","let _ = confirmed;"),
]
MUTS_MINING = [
 ("consensus/src/mining.rs","(raw[..i + 8].as_bytes().to_vec(), raw[i + 9..].as_bytes().to_vec())","(raw[..i + 8].as_bytes().to_vec(), raw[i + 10..].as_bytes().to_vec())"),
 ("consensus/src/mining.rs","digest.as_slice() <= t.as_slice()","digest.as_slice() < t.as_slice()"),
 ("consensus/src/mining.rs","if bytes.len() > 32 {\n        return Some([0xff; 32]);","if bytes.len() > 33 {\n        return Some([0xff; 32]);"),
 ("consensus/src/mining.rs","if difficulty <= 0 {\n        return None;","if difficulty < 0 {\n        return None;"),
 ("consensus/src/mining.rs","if *bi < idx {\n                        return;","if *bi <= idx {\n                        return;"),
 ("consensus/src/mining.rs","if g.as_ref().map_or(true, |(bi, _, _)| idx < *bi) {","if g.as_ref().map_or(true, |(bi, _, _)| idx > *bi) {"),
 ("consensus/src/mining.rs","let b = (a + CHUNK).min(stop);","let b = (a + CHUNK + 1).min(stop);"),
 ("consensus/src/mining.rs","if threads == 1 || stop.saturating_sub(start) <= CHUNK {","if true {"),
 ("consensus/src/mining.rs","let chunks = (stop - start + CHUNK - 1) / CHUNK;","let chunks = (stop - start) / CHUNK;"),
 ("consensus/src/mining.rs","nonce = n,\n            None => break,","nonce = n + 1,\n            None => break,"),
]
if "--mining" in sys.argv:
    MUTS = MUTS_MINING
if "--store" in sys.argv:
    MUTS = MUTS_STORE
if "--fork" in sys.argv:
    MUTS = MUTS_FORK
if "--gov" in sys.argv:
    MUTS = MUTS_GOV
if "--reg" in sys.argv:
    MUTS = MUTS_REG
if "--nft" in sys.argv:
    MUTS = MUTS_NFT
if "--survivors" in sys.argv:
    MUTS = [m for m in MUTS_NFT if "sorted.concat" in m[1] or "Legendary" in m[1] or "needed == 0" in m[1]]
for a in sys.argv:
    if a.startswith("--slice="):
        lo, hi = a.split("=")[1].split(":")
        MUTS = MUTS[int(lo):int(hi)]
import time
# crash safety: a marker file says "a mutation run is in progress". If a previous run was killed
# mid-mutant the marker is still there and the sources may be mutated -> restore the pristine copies first.
import glob, shutil, atexit
PRISTINE = "/tmp/rust_mutation_pristine"
MARKER = PRISTINE + "/.running"
TRACKED = sorted(glob.glob("consensus/src/*.rs") + glob.glob("store/src/*.rs"))
flat = lambda path: path.replace("/", "__")
if os.path.exists(MARKER):
    for f in glob.glob(PRISTINE + "/*.rs"):
        shutil.copy(f, os.path.basename(f).replace("__", "/"))
    print("restored sources from an interrupted run", flush=True)
else:
    shutil.rmtree(PRISTINE, ignore_errors=True)
    os.makedirs(PRISTINE)
    for f in TRACKED:
        shutil.copy(f, PRISTINE + "/" + flat(f))
    open(MARKER, "w").close()
def _done():
    if os.path.exists(MARKER):
        os.remove(MARKER)
atexit.register(_done)
survived=[]
for f,a,b in MUTS:
    src=open(f).read()
    if a not in src: print("NOT FOUND",a[:60]); continue
    open(f,'w').write(src.replace(a,b,1))
    try:
        if f.startswith("store/"):
            cmd=["cargo","test","--profile","fasttest","-p","artcoin-store"]
        else:
            cmd=["cargo","test","--profile","fasttest","-p","artcoin-consensus","--lib","--test","golden_chain","--test","vectors","--test","forks","--test","snapshot"]
        r=subprocess.run(cmd,capture_output=True,text=True)
    finally:
        open(f,'w').write(src)
    killed = r.returncode!=0
    print(("killed  " if killed else "SURVIVED"), f.split('/')[-1], a[:70].replace("\n"," "), flush=True)
    if not killed: survived.append((f,a))
print("survivors:",len(survived),"of",len(MUTS))
