//! Mempool, attestation pool and block template: the Rust counterparts of `Blockchain._validate_tx`,
//! `_add_transaction`, `_add_attestation` and `_create_candidate`.  A child module of `chain` so that it can reuse the
//! block-level rules (`tx_problem`, `attestation_problem`) and the state without widening their visibility.
//!
//! Messages of the pool-level rules follow Python's text; messages that come from the shared block-level rules differ
//! (Rust words them its own way) but keep the substrings the P2P layer scores on ("signature", "does not match",
//! "public key format").  The differential vectors compare the verdict and that class.

use super::*;
use std::cmp::{Ordering, Reverse};
use std::collections::BinaryHeap;

pub const ATTEST_NEW: &str = "Attestation accepted";
pub const ATTEST_KNOWN: &str = "Attestation already known";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PoolConfig {
    pub max_mempool: usize,
    pub max_pending_per_sender: usize,
    pub action_fail_limit: usize,
}

impl Default for PoolConfig {
    /// `C.MAX_MEMPOOL_SIZE`, `C.MAX_PENDING_PER_SENDER`, `C.ACTION_FAIL_LIMIT`
    fn default() -> Self {
        PoolConfig { max_mempool: 5_000, max_pending_per_sender: 25, action_fail_limit: 10 }
    }
}

#[derive(Debug, Default)]
pub struct Mempool {
    pub cfg: PoolConfig,
    /// transactions in arrival order (Python's `pending_tx`)
    pub pending: Vec<Transaction>,
    /// `(height, sender)` -> attestation; iteration order = the order candidates are built in
    pub attest: BTreeMap<(i128, String), Transaction>,
    fails: HashMap<String, Vec<f64>>,
}

fn msg_of(e: BlockError) -> String {
    match e {
        BlockError::Invalid(m) | BlockError::Unsupported(m) => m,
        other => format!("{other:?}"),
    }
}

/// `heapq` entry of the template builder: (-fee rate, tie, sender), smallest first
#[derive(PartialEq)]
struct Key(f64, usize, String);
impl Eq for Key {}
impl PartialOrd for Key {
    fn partial_cmp(&self, o: &Self) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl Ord for Key {
    fn cmp(&self, o: &Self) -> Ordering {
        self.0.partial_cmp(&o.0).unwrap_or(Ordering::Equal).then(self.1.cmp(&o.1)).then(self.2.cmp(&o.2))
    }
}

impl Mempool {
    pub fn new(cfg: PoolConfig) -> Mempool {
        Mempool { cfg, ..Default::default() }
    }

    fn pending_of<'a>(&'a self, sender: &'a str) -> impl Iterator<Item = &'a Transaction> {
        self.pending.iter().filter(move |t| t.sender == sender && is_user_type(&t.tx_type))
    }

    /// Nonce of the sender's NEXT transaction (`next_nonce`).
    pub fn next_nonce(&self, chain: &Chain, addr: &str) -> i128 {
        let mut n = *chain.state.account_nonces.get(addr).unwrap_or(&0);
        for t in self.pending_of(addr) {
            n = n.max(t.nonce);
        }
        n + 1
    }

    fn action_allowed(&mut self, sender: &str, now: f64) -> bool {
        let recent: Vec<f64> = self.fails.get(sender).map(|v| v.iter().copied().filter(|t| now - t < 60.0).collect()).unwrap_or_default();
        if recent.is_empty() {
            self.fails.remove(sender);
        } else {
            self.fails.insert(sender.to_string(), recent.clone());
        }
        recent.len() < self.cfg.action_fail_limit
    }

    fn note_action_failure(&mut self, sender: &str, now: f64) {
        if self.fails.len() > 10_000 {
            self.fails.clear();
        }
        self.fails.entry(sender.to_string()).or_default().push(now);
    }

    /// `_validate_tx`: may this transaction join the pool NOW?
    pub fn validate(&mut self, chain: &Chain, tx: &Transaction, now: f64, readd: bool) -> Result<(), String> {
        let p = &chain.p;
        if tx.tx_type == "coinbase" || !is_user_type(&tx.tx_type) {
            return Err(format!("System or unknown transaction type '{}'", tx.tx_type));
        }
        if tx.amount < 0 || tx.fee < 0 {
            return Err("Negative amount or fee".into());
        }
        if tx.sender == ZERO_ADDR {
            return Err("Invalid sender".into());
        }
        if tx.recipient != ZERO_ADDR && !is_valid_address(&tx.recipient) {
            return Err("Invalid recipient address (format/checksum)".into());
        }
        if tx.signature.is_empty() || tx.public_key.is_empty() {
            return Err("Signature and public key required".into());
        }
        let h = tx.tx_hash();
        match verify_sender(&tx.sender, &tx.public_key, &tx.signature, &h) {
            Ok(()) => {}
            Err(SenderError::BadKeyFormat) => return Err("Invalid public key format".into()),
            Err(SenderError::AddressMismatch) => return Err("Public key does not match sender address (address mismatch)".into()),
            Err(SenderError::SchemeInactive) => return Err(SCHEME_INACTIVE_MSG.into()),
            Err(SenderError::Sig(e)) => return Err(e.message().to_string()),
        }
        if !chain.state.chain_id.is_empty() && tx.chain_id != chain.state.chain_id {
            return Err(format!("Chain ID mismatch: {:?} != {:?}", tx.chain_id, chain.state.chain_id));
        }
        if chain.confirmed.contains(&h) {
            return Err("Replay attack: TX already confirmed".into());
        }
        if (tx.timestamp as f64) < now - 7200.0 && !readd {
            return Err("TX too old (2+ hours): replay reject".into());
        }
        if (tx.timestamp as f64) > now + 600.0 {
            return Err("TX timestamp in the future (10+ min): reject".into());
        }
        let max_memo = crate::chain::memo_limit(&tx.tx_type);
        if tx.memo.chars().count() > max_memo {
            return Err(format!("Memo too long: {} chars", tx.memo.chars().count()));
        }
        if tx.tx_type == "transfer" && tx.amount > 0 && tx.amount < p.min_tx_amount as i128 {
            return Err(format!("Amount too small: {} (min {})", tx.amount, p.min_tx_amount));
        }
        // chained nonces: confirmed nonce, then the sender's queued transactions
        let confirmed = *chain.state.account_nonces.get(&tx.sender).unwrap_or(&0);
        let pend: Vec<&Transaction> = self.pending_of(&tx.sender).collect();
        let same = pend.iter().any(|t| t.nonce == tx.nonce);
        let nxt = pend.iter().map(|t| t.nonce).chain(std::iter::once(confirmed)).max().unwrap_or(confirmed) + 1;
        if tx.nonce <= confirmed {
            return Err(format!("Invalid nonce: {} (expected {})", tx.nonce, nxt));
        }
        if !same && tx.nonce != nxt {
            return Err(format!("Invalid nonce: {} (expected {})", tx.nonce, nxt));
        }
        if !same && pend.len() >= self.cfg.max_pending_per_sender {
            return Err(format!("Too many unconfirmed transactions from this address (max {})", self.cfg.max_pending_per_sender));
        }
        let queued: i128 = pend.iter().filter(|t| t.nonce < tx.nonce).map(|t| t.amount + t.fee).sum();
        let bal = chain.balance(&tx.sender) - queued;
        if bal < tx.amount + tx.fee {
            return Err(format!("Insufficient balance: {:.6}", bal as f64));
        }
        let min_fee = tx.calc_min_fee(p);
        if (tx.fee as u128) < min_fee {
            return Err(format!("Fee too low: {:.6} (min {:.6})", tx.fee as f64, min_fee as f64));
        }
        if tx.tx_type != "transfer" {
            if !self.action_allowed(&tx.sender, now) {
                return Err("Too many rejected actions from this address; try again in a minute".into());
            }
            // dry-run the state transition on the current tip, after the sender's own earlier queued transactions;
            // the scratch copy is simply dropped
            let mut sc = chain.scratch(chain.state.tip_height as i128 + 1, now as i128);
            let mut earlier: Vec<Transaction> = self.pending_of(&tx.sender).filter(|t| t.nonce < tx.nonce).cloned().collect();
            earlier.sort_by_key(|t| t.nonce);
            for prev in &earlier {
                if chain.tx_problem(prev, &mut sc).is_err() {
                    self.note_action_failure(&tx.sender, now);
                    return Err("An earlier queued transaction of this address no longer applies; wait for the next block".into());
                }
            }
            if let Err(e) = chain.tx_problem(tx, &mut sc) {
                self.note_action_failure(&tx.sender, now);
                return Err(msg_of(e));
            }
        }
        Ok(())
    }

    /// `_add_transaction`: (accepted, message)
    pub fn add(&mut self, chain: &Chain, tx: Transaction, now: f64, readd: bool) -> (bool, String) {
        if self.pending.len() >= self.cfg.max_mempool && !is_user_type(&tx.tx_type) {
            return (false, "Mempool full".into());
        }
        // replace-by-fee: same sender and nonce, at least 10% more fee (in place, so it works in a full pool too)
        if let Some(i) = self.pending.iter().position(|e| e.sender == tx.sender && e.nonce == tx.nonce && is_user_type(&tx.tx_type)) {
            let old_fee = self.pending[i].fee;
            if self.pending[i].tx_hash() == tx.tx_hash() {
                return (false, "Duplicate transaction".into());
            }
            if (tx.fee as f64) >= (old_fee as f64) * 1.1 {
                if let Err(m) = self.validate(chain, &tx, now, readd) {
                    return (false, m);
                }
                let msg = format!("RBF: {:.6}→{:.6}", old_fee as f64, tx.fee as f64);
                self.pending[i] = tx;
                return (true, msg);
            }
            return (false, format!("RBF fee insufficient (min {:.6})", old_fee as f64 * 1.1));
        }
        // full: the newcomer takes the place of the lowest fee rate if it pays more, else it is refused -- decided
        // before the validation, like the Python node
        let mut victim: Option<usize> = None;
        if self.pending.len() >= self.cfg.max_mempool {
            let Some(i) = self.victim(&tx.sender) else {
                return (false, "Mempool full".into());
            };
            let v = &self.pending[i];
            if (tx.fee as u128) * v.size_bytes() <= (v.fee as u128) * tx.size_bytes() {
                let rate = (v.fee as u128) / v.size_bytes().max(1) + 1;
                return (false, format!("Mempool full (min fee rate {rate} artoshi/vB)"));
            }
            victim = Some(i);
        }
        if let Err(m) = self.validate(chain, &tx, now, readd) {
            return (false, m);
        }
        if !is_user_type(&tx.tx_type) {
            let h = tx.tx_hash();
            if self.pending.iter().any(|t| t.tx_hash() == h) {
                return (false, "Duplicate transaction".into());
            }
        }
        if let Some(i) = victim {
            self.pending.remove(i);
        }
        self.pending.push(tx);
        (true, "ok".into())
    }

    /// `_mempool_victim`: the lowest fee rate among user transactions that are the last queued one of their sender,
    /// from a sender other than the newcomer; equal rates -> the most recent arrival. (No InstantLock in this pool.)
    fn victim(&self, newcomer: &str) -> Option<usize> {
        let mut last: HashMap<&str, usize> = HashMap::new();
        for (i, t) in self.pending.iter().enumerate() {
            if !is_user_type(&t.tx_type) {
                continue;
            }
            match last.get(t.sender.as_str()) {
                Some(&j) if self.pending[j].nonce >= t.nonce => {}
                _ => {
                    last.insert(t.sender.as_str(), i);
                }
            }
        }
        let mut best: Option<usize> = None;
        for (&sender, &i) in &last {
            if sender == newcomer {
                continue;
            }
            best = match best {
                None => Some(i),
                Some(b) => {
                    let (t, bt) = (&self.pending[i], &self.pending[b]);
                    let lhs = (t.fee as u128) * bt.size_bytes();
                    let rhs = (bt.fee as u128) * t.size_bytes();
                    if lhs < rhs || (lhs == rhs && i > b) { Some(i) } else { Some(b) }
                }
            };
        }
        best
    }

    /// `_add_attestation`: a validator's signed attestation into the pool.
    pub fn add_attestation(&mut self, chain: &Chain, tx: Transaction) -> (bool, String) {
        if tx.tx_type != ATTEST_TYPE {
            return (false, "Not an attestation".into());
        }
        let mut sc = chain.scratch(chain.state.tip_height as i128 + 1, 0);
        if let Err(e) = chain.attestation_problem(&tx, &mut sc) {
            return (false, msg_of(e));
        }
        let key = (tx.nonce, tx.sender.clone());
        if let Some(known) = self.attest.get(&key) {
            if known.signature == tx.signature {
                return (true, ATTEST_KNOWN.into());
            }
        }
        self.attest.insert(key, tx);
        (true, ATTEST_NEW.into())
    }

    /// The chain advanced by `block` (extension): its attestations leave the pool, and so does everything it confirmed
    /// or made stale.  (Python: `_submit_block` tail.)
    pub fn on_block(&mut self, chain: &Chain, block: &Block, now: f64) {
        for tx in &block.transactions {
            if tx.tx_type == ATTEST_TYPE {
                self.attest.remove(&(tx.nonce, tx.sender.clone()));
            }
        }
        self.drop_confirmed(chain);
        self.evict_dead(chain, now);
    }

    /// `_evict_dead_pending` (mempool policy): replay each sender's queue in nonce order on the new state; the first
    /// refused transaction and everything queued behind it leave the pool. Returns how many left.
    pub fn evict_dead(&mut self, chain: &Chain, now: f64) -> usize {
        let mut by_sender: BTreeMap<String, Vec<Transaction>> = BTreeMap::new();
        for t in self.pending.iter().filter(|t| is_user_type(&t.tx_type)) {
            by_sender.entry(t.sender.clone()).or_default().push(t.clone());
        }
        if by_sender.is_empty() {
            return 0;
        }
        let ts = (now as i128).max(chain.ctx.tip_timestamp as i128 + 1);
        let nxt = chain.state.tip_height as i128 + 1;
        let mut dead: HashSet<String> = HashSet::new();
        for (sender, mut txs) in by_sender {
            txs.sort_by_key(|t| t.nonce);
            if txs[0].nonce != chain.state.account_nonces.get(&sender).copied().unwrap_or(0) + 1 {
                continue; // a nonce gap: not ours to judge here
            }
            let mut sc = chain.scratch(nxt, ts);
            for (i, t) in txs.iter().enumerate() {
                if let Err(e) = chain.tx_problem(t, &mut sc) {
                    if !msg_of(e).starts_with("Duplicate") {
                        dead.extend(txs[i..].iter().map(|x| x.tx_hash()));
                        break;
                    }
                }
            }
        }
        let before = self.pending.len();
        if !dead.is_empty() {
            self.pending.retain(|t| !(is_user_type(&t.tx_type) && dead.contains(&t.tx_hash())));
        }
        before - self.pending.len()
    }

    /// Drop what the chain already confirmed or made stale (also used after a reorg).
    pub fn drop_confirmed(&mut self, chain: &Chain) {
        self.pending.retain(|t| !(chain.confirmed.contains(&t.tx_hash()) || (is_user_type(&t.tx_type) && t.nonce <= *chain.state.account_nonces.get(&t.sender).unwrap_or(&0))));
    }

    /// After a reorg: put the transactions of the disconnected blocks back (coinbase and attestations excluded), in block
    /// order; each is re-validated, the invalid ones are dropped silently (Bitcoin Core behaviour).
    pub fn readd(&mut self, chain: &Chain, old_blocks: &[Block], now: f64) -> usize {
        self.drop_confirmed(chain);
        let mut restored = 0;
        for b in old_blocks {
            for tx in &b.transactions {
                if is_user_type(&tx.tx_type) && !chain.confirmed.contains(&tx.tx_hash()) && self.add(chain, tx.clone(), now, true).0 {
                    restored += 1;
                }
            }
        }
        restored
    }
}

impl Chain {
    /// A fresh scratch area for validating transactions as the next block: `_new_tx_ctx(ts)`.
    fn scratch(&self, block_index: i128, block_ts: i128) -> Scratch<'_> {
        Scratch {
            seen: HashSet::new(),
            spent: HashMap::new(),
            nonce: HashMap::new(),
            attest: HashSet::new(),
            nfts: NftOverlay::new(&self.state.nfts),
            reg: self.state.registry.clone(),
            gov: self.state.governance.clone(),
            mints: Vec::new(),
            assets: None,
            out: crate::assets::Out::default(),
            block_index,
            block_ts,
            tip_height: self.state.tip_height as i128,
        }
    }

    /// `Blockchain.create_candidate`: the next block for `miner`, built from the pool (not yet mined: nonce 0).
    /// `now` is the wall clock in whole seconds; the pool is cleaned of expired attestations and stale transactions
    /// exactly as the Python node does.
    pub fn build_template(&self, pool: &mut Mempool, miner: &str, now: i128) -> Block {
        let next_idx = self.state.tip_height as i128 + 1;
        let tip = self.state.tip_height as i128;
        let pool_applies = tip >= self.p.validator_phase_start as i128 && self.state.registry.has_active(&self.p, tip);
        let mut miner_reward = rewards::miner_base_reward(&self.p, next_idx as u64, pool_applies) as i128;

        let fee_rate = |t: &Transaction| t.fee as f64 / (t.size_bytes().max(1) as f64);
        // highest fee rate first, but each sender's transactions in nonce order
        let mut queues: BTreeMap<String, VecDeque<Transaction>> = BTreeMap::new();
        for t in &pool.pending {
            queues.entry(t.sender.clone()).or_default().push_back(t.clone());
        }
        for q in queues.values_mut() {
            q.make_contiguous().sort_by_key(|t| t.nonce); // stable, like list.sort
        }
        let mut heap: BinaryHeap<Reverse<Key>> = BinaryHeap::new();
        for (i, (snd, q)) in queues.iter().enumerate() {
            heap.push(Reverse(Key(-fee_rate(&q[0]), i, snd.clone())));
        }
        let mut tie = heap.len();
        let mut sorted_tx: Vec<Transaction> = Vec::new();
        while let Some(Reverse(Key(_, _, snd))) = heap.pop() {
            let q = queues.get_mut(&snd).unwrap();
            sorted_tx.push(q.pop_front().unwrap());
            if let Some(next) = q.front() {
                tie += 1;
                heap.push(Reverse(Key(-fee_rate(next), tie, snd.clone())));
            }
        }

        let mut selected: Vec<Transaction> = Vec::new();
        let mut size: usize = crate::chain::BLOCK_BASE_BYTES;
        let ts = if self.state.tip_height > 0 { now.max(crate::block_check::min_next_timestamp(self.ctx.tip_timestamp, &self.ctx.last_timestamps)) } else { now };
        let mut sc = self.scratch(next_idx, ts);
        let mut stale: Vec<String> = Vec::new();

        // validator attestations first (tiny, free, what validators are paid for); dead ones leave the pool
        let keys: Vec<(i128, String)> = pool.attest.keys().cloned().collect();
        for key in keys {
            let atx = pool.attest[&key].clone();
            if let Err(e) = self.attestation_problem(&atx, &mut sc) {
                let m = msg_of(e);
                if atx.nonce < next_idx - self.p.attest_window as i128 || m.contains("Duplicate") {
                    pool.attest.remove(&key);
                }
                continue;
            }
            size += crate::codec::tx_wire_size(&atx);
            selected.push(atx);
        }
        let mut skipped: HashSet<String> = HashSet::new();
        for tx in sorted_tx {
            let s = crate::codec::tx_wire_size(&tx);
            if size + s > crate::chain::MAX_BLOCK_BYTES {
                break;
            }
            if skipped.contains(&tx.sender) {
                continue;
            }
            // an asset action that fails must not leave a half-applied ledger behind in the shared scratch
            let snap = if crate::assets::is_asset_type(&tx.tx_type) {
                Some((sc.assets.clone(), sc.out.payouts.len(), sc.out.pool_fees))
            } else {
                None
            };
            if let Err(e) = self.tx_problem(&tx, &mut sc) {
                if let Some((a, n, f)) = snap {
                    sc.assets = a;
                    sc.out.payouts.truncate(n);
                    sc.out.pool_fees = f;
                }
                if msg_of(e).starts_with("Duplicate") {
                    stale.push(tx.tx_hash());
                }
                skipped.insert(tx.sender.clone());
                continue;
            }
            size += s;
            selected.push(tx);
        }
        if !stale.is_empty() {
            let stale: HashSet<String> = stale.into_iter().collect();
            pool.pending.retain(|t| !stale.contains(&t.tx_hash()));
        }
        miner_reward += selected.iter().filter(|t| is_user_type(&t.tx_type)).map(|t| t.fee).sum::<i128>();

        let coinbase = Transaction {
            sender: ZERO_ADDR.to_string(),
            recipient: miner.to_string(),
            amount: miner_reward,
            fee: 0,
            nonce: next_idx,
            timestamp: now,
            tx_type: "coinbase".to_string(),
            memo: self.coinbase_signal_memo(),
            signature: String::new(),
            public_key: String::new(),
            chain_id: String::new(),
        };
        let mut all = vec![coinbase];
        all.extend(selected);
        let mr = merkle_root(&all.iter().map(|t| t.tx_hash()).collect::<Vec<_>>());
        // `hash` stays empty, as in Python: the miner fills it in while it searches for a nonce
        Block {
            index: next_idx,
            transactions: all,
            previous_hash: self.state.tip_hash.clone(),
            timestamp: ts,
            nonce: 0,
            miner: miner.to_string(),
            difficulty: self.ctx.required_difficulty(&self.p, ts) as i128,
            merkle_root: mr,
            hash: String::new(),
        }
    }
}
