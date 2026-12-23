//! Fork choice: the Rust counterpart of the side-branch / orphan / reorg part of `Blockchain._submit_block`.
//!
//! * A block that extends the tip is validated and applied by [`Chain`].
//! * Any other block is only checked against its OWN claimed proof of work, then kept in two bounded,
//!   insertion-ordered caches (`side`, `orphans`; when full the block with the least claimed work is evicted,
//!   a newcomer that is not better is refused).
//! * A branch with STRICTLY more cumulative work than the main chain from the fork point replaces it. The
//!   candidate chain is re-validated from genesis on a fresh [`Chain`]; the first invalid block marks that
//!   block as bad forever and nothing changes. Ties keep the incumbent.
//!
//! Not modelled: pruning (the whole chain is kept). There are no dynamic checkpoints any more (they could never
//! reject a block): the single finality rule is `max_reorg_depth`, and the only checkpoint is the genesis block
//! (release checkpoints may be added by maintainers).

use crate::chain::{BlockError, Chain};
use crate::difficulty::{block_work, compact_to_target, max_target, meets_difficulty};
use crate::models::Block;
use crate::params::Params;
use num_bigint::BigUint;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    /// the block extended the tip
    Extended,
    /// a competing branch won; the chain switched
    Reorg { fork_at: usize, new_height: u64 },
    /// kept (or already known) but not part of the main chain
    Orphan,
}

pub struct ForkChain {
    p: Params,
    testnet: bool,
    chain: Chain,
    blocks: Vec<Block>,
    side: Vec<Block>,
    orphans: Vec<Block>,
    bad: HashSet<String>,
    /// Snapshots of the chain state at heights that are multiples of `anchor_step` (newest last). A reorg replays from the nearest
    /// anchor below its fork point instead of from genesis: the cost is bounded by the finality depth, not by the chain length.
    anchors: Vec<(usize, Chain)>,
    /// `None` = anchors off (every reorg replays from genesis; used to cross-check the fast path)
    anchor_step: Option<usize>,
    /// how many blocks the last reorg replayed (a test and monitoring hook)
    pub last_replay: usize,
    /// v4 ChainLock (docs/27-chainlocks.md): highest block of the main chain attested by >= 2/3 of the lock weight; never
    /// reorganised below. Node-local fork-choice state (`Blockchain.locked_height`), only ever moves up.
    pub locked_height: u64,
}

fn work_of(b: &Block) -> BigUint {
    if b.difficulty <= 0 || b.difficulty > u64::MAX as i128 {
        block_work(0)
    } else {
        block_work(b.difficulty as u64)
    }
}

fn work_sum<'a>(blocks: impl Iterator<Item = &'a Block>) -> BigUint {
    blocks.fold(BigUint::from(0u32), |acc, b| acc + work_of(b))
}

/// Insert into a bounded insertion-ordered cache. False = refused.
fn cache_put(cache: &mut Vec<Block>, cap: usize, block: &Block) -> bool {
    if cache.iter().any(|b| b.hash == block.hash) {
        return true;
    }
    if cache.len() >= cap {
        // Python `min()` keeps the FIRST of equal minima
        let mut worst = 0usize;
        for (i, b) in cache.iter().enumerate() {
            if work_of(b) < work_of(&cache[worst]) {
                worst = i;
            }
        }
        if work_of(block) <= work_of(&cache[worst]) {
            return false;
        }
        cache.remove(worst);
    }
    cache.push(block.clone());
    true
}

impl ForkChain {
    pub fn new(p: Params, testnet: bool) -> ForkChain {
        let chain = Chain::new(p.clone(), testnet);
        let blocks = vec![chain.genesis().clone()];
        let step = (p.max_reorg_depth.max(1)) as usize;
        let anchors = vec![(0usize, chain.clone())];
        ForkChain { p, testnet, chain, blocks, side: vec![], orphans: vec![], bad: HashSet::new(), anchors, anchor_step: Some(step), last_replay: 0, locked_height: 0 }
    }

    /// Continue from a restored chain and its full main-chain block list (genesis first).
    pub fn from_parts(p: Params, testnet: bool, chain: Chain, blocks: Vec<Block>, _sizes: HashMap<String, usize>) -> Result<ForkChain, String> {
        if blocks.len() as u64 != chain.height() + 1 || blocks.last().map(|b| b.hash.as_str()) != Some(chain.tip_hash()) {
            return Err("block list does not match the restored chain".into());
        }
        // no history of states after a restore: the first reorg replays from genesis (and leaves anchors behind)
        let step = (p.max_reorg_depth.max(1)) as usize;
        Ok(ForkChain { p, testnet, chain, blocks, side: vec![], orphans: vec![], bad: HashSet::new(), anchors: Vec::new(), anchor_step: Some(step), last_replay: 0, locked_height: 0 })
    }

    /// Turn the anchors off (`None`: every reorg replays from genesis) or set their spacing. For tests and diagnostics.
    pub fn set_anchor_step(&mut self, step: Option<usize>) {
        self.anchor_step = step.map(|s| s.max(1));
        self.anchors.clear();
        if self.anchor_step.is_some() && self.blocks.len() == 1 {
            self.anchors.push((0, self.chain.clone()));
        }
    }

    pub fn anchor_heights(&self) -> Vec<usize> {
        self.anchors.iter().map(|a| a.0).collect()
    }

    /// Keep the newest anchor at or below the lowest possible fork point (tip - max_reorg_depth) and everything above it.
    fn prune_anchors(&mut self) {
        let lowest = (self.chain.height() as i128 - self.p.max_reorg_depth).max(0) as usize;
        if let Some(k) = self.anchors.iter().rposition(|a| a.0 <= lowest) {
            self.anchors.drain(..k);
        }
    }

    fn note_extension(&mut self) {
        if let Some(step) = self.anchor_step {
            let h = self.chain.height() as usize;
            if h % step == 0 && self.anchors.last().map_or(true, |a| a.0 < h) {
                self.anchors.push((h, self.chain.clone()));
                self.prune_anchors();
            }
        }
    }

    /// The main chain, genesis first.
    pub fn main_blocks(&self) -> &[Block] {
        &self.blocks
    }

    pub fn height(&self) -> u64 {
        self.chain.height()
    }
    pub fn tip_hash(&self) -> &str {
        self.chain.tip_hash()
    }
    pub fn state_hash(&self) -> String {
        self.chain.state_hash()
    }
    /// Is this block hash in the side-branch cache (`hash in Blockchain.side_blocks`)?
    pub fn has_side_block(&self, hash: &str) -> bool {
        self.side.iter().any(|b| b.hash == hash)
    }
    pub fn side_len(&self) -> usize {
        self.side.len()
    }
    pub fn orphan_len(&self) -> usize {
        self.orphans.len()
    }
    pub fn chain(&self) -> &Chain {
        &self.chain
    }

    pub fn submit_block(&mut self, block: &Block, block_bytes: usize, now: i128) -> Result<Outcome, BlockError> {
        if crate::codec::consensus_size(block) > crate::chain::MAX_BLOCK_BYTES {
            return Err(BlockError::TooLarge);
        }
        if block.hash != block.compute_hash() {
            return Err(BlockError::Header(crate::block_check::HeaderError::InvalidHash));
        }
        if block.difficulty < 0 {
            return Err(BlockError::Header(crate::block_check::HeaderError::InvalidDifficultyField));
        }
        if block.previous_hash != self.chain.tip_hash() {
            return self.not_extending(block, now);
        }
        self.chain.submit_block(block, block_bytes, now)?;
        self.blocks.push(block.clone());
        self.note_extension();
        self.update_locks(&[]); // on-chain attestations may complete a ChainLock
        // children that arrived before their parent are chained on now (recursively)
        let kids: Vec<Block> = self.orphans.iter().filter(|b| b.previous_hash == block.hash).cloned().collect();
        for ch in kids {
            self.orphans.retain(|b| b.hash != ch.hash);
            let _ = self.submit_block(&ch, 0, now);
        }
        Ok(Outcome::Extended)
    }

    fn not_extending(&mut self, block: &Block, now: i128) -> Result<Outcome, BlockError> {
        let bad = |m: &str| Err(BlockError::Invalid(m.to_string()));
        // only its OWN claimed work can be checked: the true required target needs the (unknown) parent
        if self.chain.pow_enabled()
            && (block.difficulty <= 0
                || (block.difficulty <= u64::MAX as i128 && compact_to_target(block.difficulty as u64) > max_target(&self.p)))
        {
            return bad("PoAW requirement not met");
        }
        if !meets_difficulty(&block.hash, block.difficulty) {
            return bad("PoAW requirement not met");
        }
        if block.timestamp > now + self.p.max_future_drift as i128 {
            return bad("Timestamp: too far in the future");
        }
        // the block hash does not cover signatures: no block enters a cache before every signature is checked, otherwise a
        // copy with broken witnesses (same hash) would shadow, or get blacklisted in place of, the honest block
        // The same goes for the transaction list, which the hash covers only through the merkle root (a copy of a real block with
        // another body got the real block's hash blacklisted), for a repeated last transaction (same merkle root, CVE-2012-2459)
        // and for the minimum fee, which depends on the signature's length (`Blockchain._block_witness_problem`).
        let hashes: Vec<String> = block.transactions.iter().map(|t| t.tx_hash()).collect();
        if hashes.iter().collect::<HashSet<_>>().len() != hashes.len() {
            return bad("Duplicate transaction in block");
        }
        if block.merkle_root != crate::models::merkle_root(&hashes) {
            return bad("Invalid merkle root");
        }
        if block.transactions.first().is_some_and(|t| !t.signature.is_empty() || !t.public_key.is_empty()) {
            return bad("Invalid coinbase: it carries no signature or public key");
        }
        for tx in block.transactions.iter().skip(1) {
            if crate::models::is_fee_type(&tx.tx_type) && tx.fee < tx.calc_min_fee(&self.p) as i128 {
                return bad("Fee too low");
            }
            if tx.signature.is_empty() || tx.public_key.is_empty() {
                return bad("Signature and public key required");
            }
            match artcoin_crypto::verify_sender(&tx.sender, &tx.public_key, &tx.signature, &tx.tx_hash()) {
                Ok(()) => {}
                Err(artcoin_crypto::SenderError::BadKeyFormat) | Err(artcoin_crypto::SenderError::AddressMismatch) => {
                    return bad("Public key does not match sender address")
                }
                Err(artcoin_crypto::SenderError::SchemeInactive) => return bad(artcoin_crypto::SCHEME_INACTIVE_MSG),
                Err(artcoin_crypto::SenderError::Sig(_)) => return bad("Bad signature"),
            }
        }
        if self.bad.contains(&block.hash) {
            return bad("Block of a branch that failed validation");
        }
        if self.side.iter().any(|b| b.hash == block.hash) {
            return Ok(Outcome::Orphan);
        }
        if !cache_put(&mut self.side, self.p.max_side_blocks, block) {
            return Ok(Outcome::Orphan);
        }
        cache_put(&mut self.orphans, self.p.max_orphans, block);
        if let Some(o) = self.consider_side_branch(block, now) {
            return Ok(o);
        }
        if let Some(o) = self.reconsider_descendants(block, now) {
            return Ok(o);
        }
        Ok(Outcome::Orphan)
    }

    fn consider_side_branch(&mut self, block: &Block, now: i128) -> Option<Outcome> {
        let mut branch = vec![block.clone()];
        let mut cur = block.clone();
        let mut fork_at: Option<usize> = None;
        for _ in 0..self.p.max_side_blocks {
            let pidx = cur.index - 1;
            if pidx >= 0 && (pidx as usize) < self.blocks.len() && self.blocks[pidx as usize].hash == cur.previous_hash {
                fork_at = Some(pidx as usize + 1);
                break;
            }
            match self.side.iter().find(|b| b.hash == cur.previous_hash) {
                Some(par) if par.index == cur.index - 1 => {
                    branch.push(par.clone());
                    cur = par.clone();
                }
                _ => return None, // parent unknown
            }
        }
        let fork_at = fork_at?; // branch too long
        branch.reverse();
        if (fork_at as i128) < self.blocks.len() as i128 - self.p.max_reorg_depth {
            return None; // deeper than the finality depth
        }
        if fork_at as u64 <= self.locked_height {
            return None; // a ChainLocked block is never replaced
        }
        if work_sum(branch.iter()) <= work_sum(self.blocks[fork_at..].iter()) && !self.branch_locked(&branch, fork_at) {
            return None; // less (or equal) work and no ChainLock on the branch: the incumbent stays
        }
        let mut candidate: Vec<Block> = self.blocks[..fork_at].to_vec();
        candidate.extend(branch);
        self.adopt_chain(candidate, fork_at, now)
    }

    /// `Blockchain._branch_lock`: a competing branch that carries a ChainLock wins even with less work (our own lock was checked
    /// first; two conflicting locks need validators with > 1/3 of the weight to double-sign, which is slashable).
    fn branch_locked(&self, branch: &[Block], fork_at: usize) -> bool {
        let ws = self.lock_weights();
        !ws.is_empty() && locked_in(branch, &ws, fork_at as i128 - 1, &self.p).is_some()
    }

    /// v4 `Blockchain.lock_weights`: {validator: (100 + nft_boost) x bonded stake} of the validators active at the tip, capped by
    /// `cap_lock_weights` (no validator above 1/3); empty (no locks) before the validator phase or with fewer than
    /// `chainlock_min_validators`.
    pub fn lock_weights(&self) -> BTreeMap<String, u128> {
        let h = self.chain.height() as i128;
        if h < self.p.validator_phase_start as i128 {
            return BTreeMap::new();
        }
        let w: BTreeMap<String, u128> = self
            .chain
            .state
            .registry
            .get_active(&self.p, h)
            .filter(|v| v.slash_count == 0 && v.stake > 0)
            .map(|v| (v.address.clone(), (100 + v.nft_boost as u128) * v.stake as u128))
            .collect();
        if w.len() >= self.p.chainlock_min_validators { cap_lock_weights(&w) } else { BTreeMap::new() }
    }

    /// `Blockchain._update_locks`: move `locked_height` up to the highest block of the main chain that `locked_in` finds locked.
    /// Only attestations INCLUDED in blocks count; `_pooled` (attestations waiting in the pool) is accepted for API compatibility
    /// and ignored, because a lock taken before proof of work settles a race split the testnet of 6 Dec 2026.
    pub fn update_locks(&mut self, _pooled: &[(i128, String)]) {
        let ws = self.lock_weights();
        if ws.is_empty() {
            return;
        }
        let n = self.blocks.len();
        let lo = n.saturating_sub((self.p.chainlock_depth + self.p.attest_window + 4) as usize);
        if let Some(h) = locked_in(&self.blocks[lo..], &ws, self.locked_height as i128, &self.p) {
            self.locked_height = h as u64;
        }
    }

    fn reconsider_descendants(&mut self, block: &Block, now: i128) -> Option<Outcome> {
        let mut stack = vec![block.hash.clone()];
        let mut leaves: Vec<String> = vec![];
        let mut seen = 0usize;
        while let Some(h) = stack.pop() {
            if seen >= self.p.max_side_blocks {
                break;
            }
            seen += 1;
            let kids: Vec<String> = self.side.iter().filter(|b| b.previous_hash == h).map(|b| b.hash.clone()).collect();
            if kids.is_empty() && h != block.hash {
                leaves.push(h.clone());
            }
            stack.extend(kids);
        }
        for h in leaves {
            if let Some(b) = self.side.iter().find(|b| b.hash == h).cloned() {
                if let Some(o) = self.consider_side_branch(&b, now) {
                    return Some(o);
                }
            }
        }
        None
    }

    /// Re-validate `candidate` and, on success, make it the main chain. The blocks below the fork point were validated when they
    /// joined the chain, so validation starts from the nearest anchor at or below the fork point (from genesis if there is none).
    fn adopt_chain(&mut self, candidate: Vec<Block>, fork_at: usize, now: i128) -> Option<Outcome> {
        let from = self.anchors.iter().rposition(|a| a.0 + 1 <= fork_at);
        let (mut shadow, start) = match from {
            Some(k) => (self.anchors[k].1.clone(), self.anchors[k].0 + 1),
            None => (Chain::new(self.p.clone(), self.testnet), 1),
        };
        let mut fresh: Vec<(usize, Chain)> = Vec::new();
        for blk in candidate.iter().skip(start) {
            if shadow.submit_block(blk, 0, now).is_err() {
                self.bad.insert(blk.hash.clone());
                self.side.retain(|b| b.hash != blk.hash);
                return None;
            }
            if let Some(step) = self.anchor_step {
                let h = shadow.height() as usize;
                if h % step == 0 {
                    fresh.push((h, shadow.clone()));
                }
            }
        }
        self.last_replay = candidate.len().saturating_sub(start);
        if self.anchor_step.is_some() {
            // anchors of the replaced branch go; the ones laid down while replaying the new one stay
            self.anchors.retain(|a| a.0 < fork_at);
            self.anchors.extend(fresh);
            self.anchors.sort_by_key(|a| a.0);
            self.anchors.dedup_by_key(|a| a.0);
        }
        let old_tail: Vec<Block> = self.blocks[fork_at..].to_vec();
        let new_hashes: HashSet<String> = candidate[fork_at..].iter().map(|b| b.hash.clone()).collect();
        self.chain = shadow;
        self.blocks = candidate;
        self.prune_anchors();
        // a lock the adopted branch carries (`Blockchain._adopt_chain`)
        let ws = self.lock_weights();
        if !ws.is_empty() {
            if let Some(h) = locked_in(&self.blocks[fork_at..], &ws, self.locked_height as i128, &self.p) {
                self.locked_height = h as u64;
            }
        }
        let depth = self.p.max_reorg_depth;
        self.side.retain(|b| !(new_hashes.contains(&b.hash) || b.index < fork_at as i128 - depth));
        self.orphans.retain(|b| !new_hashes.contains(&b.hash));
        for blk in old_tail {
            if !new_hashes.contains(&blk.hash) {
                cache_put(&mut self.side, self.p.max_side_blocks, &blk);
            }
        }
        Some(Outcome::Reorg { fork_at, new_height: self.chain.height() })
    }
}

/// `Blockchain.cap_lock_weights`: cap every weight at c, the largest integer with 3c <= sum(min(w, c)), so no validator holds
/// more than 1/3 of the total and a lock (> 2/3) needs at least three validators.
pub fn cap_lock_weights(ws: &BTreeMap<String, u128>) -> BTreeMap<String, u128> {
    let mut vals: Vec<u128> = ws.values().copied().collect();
    vals.sort_unstable_by(|a, b| b.cmp(a));
    let total: u128 = vals.iter().sum();
    if vals.is_empty() || 3 * vals[0] <= total {
        return ws.clone();
    }
    let mut cap: u128 = 0;
    for k in 1..=2usize {
        let rest: u128 = vals.iter().skip(k).sum();
        let c = rest / (3 - k as u128);
        if vals[k - 1] > c && (k >= vals.len() || vals[k] <= c) {
            cap = c;
            break;
        }
    }
    ws.iter().map(|(a, w)| (a.clone(), (*w).min(cap))).collect()
}

/// `Blockchain._locked_in`: index of the highest block of the contiguous run `blocks` (oldest first, ending at that branch's
/// tip) that is at least `chainlock_depth` below the tip and attested, by attestations included in the next `attest_window`
/// blocks of the same run, by validators holding more than 2/3 of `ws`. Only blocks above `floor` count.
pub fn locked_in(blocks: &[Block], ws: &BTreeMap<String, u128>, floor: i128, p: &Params) -> Option<i128> {
    let total: u128 = ws.values().sum();
    let last = blocks.last()?;
    if total == 0 {
        return None;
    }
    let top = last.index - p.chainlock_depth as i128;
    let w = p.attest_window as usize;
    let mut best = None;
    for (i, b) in blocks.iter().enumerate() {
        if b.index > top {
            break;
        }
        if b.index <= floor || b.index < 1 {
            continue;
        }
        let mut signers: BTreeSet<&String> = BTreeSet::new();
        for nb in blocks.iter().skip(i + 1).take(w) {
            for tx in &nb.transactions {
                if tx.tx_type == "attestation" && tx.nonce == b.index && tx.memo == b.hash {
                    signers.insert(&tx.sender);
                }
            }
        }
        let got: u128 = signers.iter().map(|a| ws.get(*a).copied().unwrap_or(0)).sum();
        if 3 * got > 2 * total {
            best = Some(b.index);
        }
    }
    best
}
