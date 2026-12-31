//! Block header rules, in the order `Blockchain._submit_block` applies them.
//!
//! Pure: the caller passes the tip context and the node's clock (`now_secs`).
//! Not covered here (done by the state machine): checkpoints, orphan / side-branch
//! handling, the per-transaction rules and the 1 MB size limit.

use crate::difficulty::{
    asert_target, compact_to_target, meets_difficulty, stall_eased_target, target_to_compact,
};
use crate::models::Block;
use crate::params::Params;
use num_bigint::BigUint;
use num_traits::Zero;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TimestampError {
    TooFarInFuture,
    WentBackwards,
    MedianTimePast,
    BeforeLaunch,
    AfterLaunchWindow,
}

/// BIP-113 style: not too far ahead of the node clock, not before the parent, and
/// strictly greater than the median of the last <= 11 timestamps.
pub fn validate_timestamp(
    block_ts: i128,
    prev_ts: i128,
    last_timestamps: &[i128],
    now_secs: i128,
    drift: i128,
) -> Result<(), TimestampError> {
    if block_ts > now_secs + drift {
        return Err(TimestampError::TooFarInFuture);
    }
    if block_ts < prev_ts {
        return Err(TimestampError::WentBackwards);
    }
    if !last_timestamps.is_empty() {
        let mut s = last_timestamps.to_vec();
        s.sort_unstable();
        let n = s.len();
        // block_ts <= median  <=>  2*block_ts <= 2*median  (exact, even for the .5 case)
        let twice_median = if n % 2 == 1 { 2 * s[n / 2] } else { s[n / 2 - 1] + s[n / 2] };
        if 2 * block_ts <= twice_median {
            return Err(TimestampError::MedianTimePast);
        }
    }
    Ok(())
}

/// `security.min_next_timestamp`: the smallest timestamp the next block may carry (>= previous block, > median of the
/// last 11). Block producers use max(now, this) instead of prev+1, which ran ahead of the clock on a fast testnet.
pub fn min_next_timestamp(prev_ts: i128, last_timestamps: &[i128]) -> i128 {
    let mut floor = prev_ts;
    if !last_timestamps.is_empty() {
        let mut s = last_timestamps.to_vec();
        s.sort_unstable();
        let n = s.len();
        let twice = if n % 2 == 1 { 2 * s[n / 2] } else { s[n / 2 - 1] + s[n / 2] };
        floor = floor.max(twice.div_euclid(2) + 1);
    }
    floor
}

/// The slice of chain state the header rules need.
#[derive(Debug, Clone)]
pub struct TipContext {
    /// Number of blocks in the chain (genesis included) = index the next block must have.
    pub chain_len: u64,
    pub tip_hash: String,
    pub tip_timestamp: i128,
    /// Timestamps of the last (up to) 11 blocks, tip included.
    pub last_timestamps: Vec<i128>,
    /// Compact target of the NEXT block if it arrives on time (`Blockchain.difficulty`).
    pub difficulty: u64,
    pub anchor_target: BigUint,
    pub anchor_time: Option<i128>,
    /// REPLAY / AUDIT ONLY. Accept the difficulty a block claims (its PoW must still meet it). Used to examine a database
    /// written under older difficulty rules. A live node must never set it: `false` is the consensus rule.
    pub trust_claimed_difficulty: bool,
}

impl TipContext {
    pub fn pow_enabled(&self) -> bool {
        !self.anchor_target.is_zero()
    }

    /// `Blockchain.required_difficulty`: the compact target a block with `block_ts` MUST carry.
    pub fn required_difficulty(&self, p: &Params, block_ts: i128) -> u64 {
        if !self.pow_enabled() {
            return 0;
        }
        if self.chain_len <= 1 {
            return self.difficulty;
        }
        let base = compact_to_target(self.difficulty);
        let gap = block_ts - self.tip_timestamp;
        target_to_compact(&stall_eased_target(p, &base, gap))
    }

    /// A block was appended: advance the tip, the 11-timestamp window and ASERT.
    pub fn advance(&mut self, p: &Params, index: u64, ts: i128, hash: String) {
        self.chain_len += 1;
        self.tip_hash = hash;
        self.tip_timestamp = ts;
        self.last_timestamps.push(ts);
        if self.last_timestamps.len() > 11 {
            self.last_timestamps.remove(0);
        }
        self.update_difficulty(p, index, ts);
    }

    /// `Blockchain._update_difficulty`, called after block `last_index` (timestamp
    /// `last_ts`) has been appended.
    pub fn update_difficulty(&mut self, p: &Params, last_index: u64, last_ts: i128) {
        if !self.pow_enabled() || last_index < 1 {
            return;
        }
        if self.anchor_time.is_none() {
            if last_index != 1 {
                return; // legacy state without an anchor
            }
            // the schedule starts at the LAUNCH time, not at block 1's (miner-chosen) timestamp
            self.anchor_time = Some(if p.launch_timestamp > 0 { p.launch_timestamp as i128 } else { last_ts });
        }
        let anchor_time = self.anchor_time.unwrap_or(last_ts);
        self.difficulty = target_to_compact(&asert_target(
            p,
            &self.anchor_target,
            anchor_time,
            last_index as i128,
            last_ts,
        ));
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HeaderError {
    InvalidHash,
    InvalidDifficultyField,
    InvalidIndex,
    InvalidMiner,
    Timestamp(TimestampError),
    WrongDifficulty { got: i128, required: u64 },
    PowNotMet,
    InvalidMerkleRoot,
    NoCoinbase,
    InflationViolation { coinbase: i128, max_allowed: i128 },
}

/// Header + coinbase-amount rules for a block that extends the tip.
/// `expected_reward` = `miner_base_reward(idx, pool_applies)` computed on the PRE-block state.
pub fn check_header(
    p: &Params,
    ctx: &TipContext,
    block: &Block,
    expected_reward: u64,
    now_secs: i128,
) -> Result<(), HeaderError> {
    if block.hash != block.compute_hash() {
        return Err(HeaderError::InvalidHash);
    }
    if block.difficulty < 0 {
        return Err(HeaderError::InvalidDifficultyField);
    }
    if block.index != ctx.chain_len as i128 {
        return Err(HeaderError::InvalidIndex);
    }
    // audit #4: the miner field is shown by explorers and wallets: it must be a real address (the coinbase recipient is
    // checked with the transactions, in chain.rs: a header-only check has no transactions)
    if block.index >= 1 && !artcoin_crypto::is_valid_address(&block.miner) {
        return Err(HeaderError::InvalidMiner);
    }
    validate_timestamp(
        block.timestamp,
        ctx.tip_timestamp,
        &ctx.last_timestamps,
        now_secs,
        p.max_future_drift as i128,
    )
    .map_err(HeaderError::Timestamp)?;
    if block.index == 1 && p.launch_timestamp > 0 {
        if block.timestamp < p.launch_timestamp as i128 {
            return Err(HeaderError::Timestamp(TimestampError::BeforeLaunch));
        }
        if block.timestamp > p.launch_timestamp as i128 + p.launch_window as i128 {
            return Err(HeaderError::Timestamp(TimestampError::AfterLaunchWindow));
        }
    }

    let required = if ctx.trust_claimed_difficulty && block.difficulty >= 0 {
        block.difficulty as u64
    } else {
        ctx.required_difficulty(p, block.timestamp)
    };
    if block.difficulty != required as i128 {
        return Err(HeaderError::WrongDifficulty { got: block.difficulty, required });
    }
    if !meets_difficulty(&block.hash, required as i128) {
        return Err(HeaderError::PowNotMet);
    }
    if block.merkle_root != block.expected_merkle_root() {
        return Err(HeaderError::InvalidMerkleRoot);
    }
    let coinbase_total: i128 = block
        .transactions
        .iter()
        .filter(|t| t.tx_type == "coinbase")
        .map(|t| t.amount)
        .sum();
    if !block.transactions.iter().any(|t| t.tx_type == "coinbase") {
        return Err(HeaderError::NoCoinbase);
    }
    let max_allowed = expected_reward as i128 + block.total_fees();
    if coinbase_total > max_allowed {
        return Err(HeaderError::InflationViolation { coinbase: coinbase_total, max_allowed });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn timestamp_rules() {
        let last = [10, 20, 30];
        assert_eq!(validate_timestamp(31, 30, &last, 100, 5), Ok(()));
        assert_eq!(validate_timestamp(200, 30, &last, 100, 5), Err(TimestampError::TooFarInFuture));
        assert_eq!(validate_timestamp(29, 30, &last, 100, 5), Err(TimestampError::WentBackwards));
        assert_eq!(validate_timestamp(20, 10, &last, 100, 5), Err(TimestampError::MedianTimePast));
        // even count: median = 15 -> ts 15 rejected, 16 accepted
        assert_eq!(validate_timestamp(15, 10, &[10, 20], 100, 5), Err(TimestampError::MedianTimePast));
        assert_eq!(validate_timestamp(16, 10, &[10, 20], 100, 5), Ok(()));
    }
}
