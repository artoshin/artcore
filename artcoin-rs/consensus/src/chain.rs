//! A chain that accepts or rejects whole blocks -- the Rust counterpart of
//! `Blockchain.submit_block` for the part of the protocol that is ported: coinbase, transfers, NFT
//! mint / transfer / merge, the validator registry (register, name, exit, commission, stake, unstake,
//! claim), validator attestations, uptime epochs and unbonding. Governance actions are rejected as
//! `Unsupported` (fail closed).
//!
//! It extends the tip only: orphans / side branches / reorgs / checkpoints / the 1 MB size limit are
//! outside this type (the caller passes `block_bytes`). All-or-nothing: the block is validated on
//! scratch copies; the state only changes when every rule has passed.

use crate::assets::{self, AssetState};
use crate::block_check::{check_header, HeaderError, TipContext};
use crate::difficulty::{initial_target, target_to_compact};
use crate::governance::Governance;
use crate::models::{merkle_root, Block, Transaction, ACTION_TYPES, ZERO_ADDR};
use crate::nft_ops::{self, NftOverlay};
use crate::params::{Params, MAINNET_GENESIS_MEMO, TESTNET_GENESIS_MEMO};
use crate::poaw;
use crate::pyjson::{self, PyJson};
use crate::registry::Registry;
use crate::rewards;
use crate::state::{Nft, State};
use crate::utxo::UtxoSet;
use artcoin_crypto::{is_valid_address, sha256_hex, verify_sender, SenderError, SCHEME_INACTIVE_MSG};
use artcoin_primitives::json::Json;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque};

pub const MAX_BLOCK_BYTES: usize = 1_000_000;
/// room kept for the header, the coinbase and the display data when packing a candidate (`C.BLOCK_BASE_BYTES`)
pub const BLOCK_BASE_BYTES: usize = 4_096;
pub const MAX_ACTION_MEMO: usize = 4096;

/// Most memo characters a transaction of type `t` may carry (`actions.memo_limit`).
pub fn memo_limit(t: &str) -> usize {
    if t == "transfer" {
        256
    } else if crate::assets::is_batch_type(t) {
        crate::assets::MAX_BATCH_MEMO
    } else {
        MAX_ACTION_MEMO
    }
}
const CONFIRMED_CAP: usize = 100_000;
const CONFIRMED_KEEP: usize = 80_000;
const ATTEST_TYPE: &str = "attestation";

pub mod pool;
pub use pool::{Mempool, PoolConfig};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BlockError {
    TooLarge,
    Header(HeaderError),
    /// `previous_hash` is not the tip (orphan / side branch: handled by the caller).
    NotTip,
    Invalid(String),
    /// (kept for API compatibility: every action is ported)
    Unsupported(String),
}

/// Everything a block's transactions touch while it is being validated. Nothing here is visible
/// outside until the whole block is valid.
struct Scratch<'a> {
    seen: HashSet<String>,
    spent: HashMap<String, i128>,
    nonce: HashMap<String, i128>,
    attest: HashSet<(String, i128)>,
    nfts: NftOverlay<'a>,
    reg: Registry,
    gov: Governance,
    mints: Vec<(String, String, u64)>,
    /// native asset ledger: cloned from the chain state on the first asset action of the block
    assets: Option<AssetState>,
    /// payouts (new outputs) and protocol fees (validator pool) produced by asset actions
    out: assets::Out,
    block_index: i128,
    block_ts: i128,
    /// height of the tip (= `bc.height` while the block is being validated)
    tip_height: i128,
}

#[derive(Clone)]
pub struct Chain {
    pub p: Params,
    pub testnet: bool,
    ctx: TipContext,
    pub state: State,
    genesis: Block,
    /// the last ATTEST_WINDOW+1 blocks: `(height, hash)`
    recent: VecDeque<(i128, String)>,
    /// `miner` of the last NAME_FEE_WINDOW blocks (genesis excluded), oldest first: the ArtName fee split (rules v10)
    recent_miners: Vec<String>,
    /// rules v12 InstantLock evidence: the last MAX_REORG_DEPTH+1 blocks as `(height, hash, [(sender, nonce, tx hash)])` of
    /// their user transactions (Python reads `bc.chain` directly)
    recent_txs: VecDeque<(i128, String, Vec<(String, i128, String)>)>,
    /// rules v13: `(height, capped lock weights)` whenever they changed, kept for 2 x MAX_REORG_DEPTH blocks
    /// (`Blockchain._lockw_hist`); `lockw_from` = the first height known (a chain continued from a snapshot)
    lockw_hist: Vec<(i128, BTreeMap<String, u128>)>,
    lockw_from: i128,
    confirmed: HashSet<String>,
    confirmed_order: VecDeque<String>,
}

fn is_user_type(t: &str) -> bool {
    t == "transfer" || ACTION_TYPES.contains(&t)
}

impl Chain {
    pub fn new(p: Params, testnet: bool) -> Chain {
        let gtx = Transaction {
            sender: ZERO_ADDR.to_string(),
            recipient: "ArtCoin_Genesis".to_string(),
            tx_type: "coinbase".to_string(),
            memo: if testnet { TESTNET_GENESIS_MEMO.to_string() } else { MAINNET_GENESIS_MEMO.to_string() },
            ..Default::default()
        };
        let mut g = Block {
            transactions: vec![gtx],
            previous_hash: ZERO_ADDR.to_string(),
            miner: "genesis".to_string(),
            ..Default::default()
        };
        g.merkle_root = merkle_root(&[g.transactions[0].tx_hash()]);
        g.hash = g.compute_hash();
        let mut utxo = UtxoSet::new();
        utxo.process_block(&g);
        let anchor_target = initial_target(&p);
        let difficulty = target_to_compact(&anchor_target);
        let suffix = if testnet { "test" } else { "main" };
        let chain_id = format!("{}{}", &g.hash[..12], suffix);
        let ctx = TipContext {
            chain_len: 1,
            tip_hash: g.hash.clone(),
            tip_timestamp: 0,
            last_timestamps: vec![0],
            difficulty,
            anchor_target: anchor_target.clone(),
            anchor_time: None,
            trust_claimed_difficulty: false,
        };
        let state = State {
            tip_height: 0,
            tip_hash: g.hash.clone(),
            chain_id,
            difficulty,
            anchor_target,
            anchor_time: None,
            block1_ts: None,
            reward_pool: 0,
            account_nonces: BTreeMap::new(),
            utxo,
            nfts: BTreeMap::new(),
            attest_book: BTreeMap::new(),
            registry: Registry::default(),
            governance: Governance::default(),
            assets: AssetState::default(),
        };
        let mut recent = VecDeque::new();
        recent.push_back((0, g.hash.clone()));
        let mut state = state;
        state.utxo.set_maturity(p.coinbase_maturity);
        state.utxo.set_unshield_delay(p.unshield_delay);
        let mut recent_txs = VecDeque::new();
        recent_txs.push_back((0, g.hash.clone(), Vec::new()));
        Chain { p, testnet, ctx, state, genesis: g, recent, recent_miners: Vec::new(), recent_txs, lockw_hist: Vec::new(), lockw_from: 0, confirmed: HashSet::new(), confirmed_order: VecDeque::new() }
    }

    /// Continue from a snapshot instead of replaying the chain. `tail` = the last blocks (consecutive, ending at
    /// the snapshot's tip; at least 11 and at least `attest_window + 1`, or the whole chain if it is shorter),
    /// `confirmed` = hashes of the recent transactions for the duplicate-transaction guard.
    pub fn resume(p: Params, testnet: bool, state: State, tail: &[Block], confirmed: Vec<String>) -> Result<Chain, String> {
        let fresh = Chain::new(p.clone(), testnet);
        if state.chain_id != fresh.state.chain_id {
            return Err("snapshot belongs to a different chain".into());
        }
        let height = state.tip_height as i128;
        let need = ((height + 1) as usize)
            .min(11usize.max(p.attest_window as usize + 1).max(assets::NAME_FEE_WINDOW + 1).max(p.max_reorg_depth as usize + 1));
        if tail.len() < need {
            return Err(format!("snapshot needs the last {need} blocks, got {}", tail.len()));
        }
        for w in tail.windows(2) {
            if w[1].index != w[0].index + 1 || w[1].previous_hash != w[0].hash {
                return Err("tail blocks are not consecutive".into());
            }
        }
        let last = tail.last().ok_or("empty tail")?;
        if last.index != height || last.hash != state.tip_hash || last.hash != last.compute_hash() {
            return Err("tail does not end at the snapshot's tip".into());
        }
        let pow = !num_traits::Zero::is_zero(&state.anchor_target);
        let ts: Vec<i128> = tail.iter().rev().take(11).rev().map(|b| b.timestamp).collect();
        let ctx = TipContext {
            chain_len: height as u64 + 1,
            tip_hash: last.hash.clone(),
            tip_timestamp: last.timestamp,
            last_timestamps: ts,
            difficulty: state.difficulty,
            anchor_target: state.anchor_target.clone(),
            anchor_time: if pow { state.anchor_time } else { None },
            trust_claimed_difficulty: false,
        };
        let recent: VecDeque<(i128, String)> =
            tail.iter().rev().take(p.attest_window as usize + 1).rev().map(|b| (b.index, b.hash.clone())).collect();
        let all: Vec<String> = tail.iter().filter(|b| b.index >= 1).map(|b| b.miner.clone()).collect();
        let recent_miners: Vec<String> = all[all.len().saturating_sub(assets::NAME_FEE_WINDOW)..].to_vec();
        let recent_txs: VecDeque<(i128, String, Vec<(String, i128, String)>)> = tail
            .iter()
            .rev()
            .take(p.max_reorg_depth as usize + 1)
            .rev()
            .map(|b| (b.index, b.hash.clone(), Self::user_tx_keys(b)))
            .collect();
        let mut c = Chain { p, testnet, ctx, state, genesis: fresh.genesis.clone(), recent, recent_miners, recent_txs, lockw_hist: Vec::new(), lockw_from: height as i128, confirmed: HashSet::new(), confirmed_order: VecDeque::new() };
        // (the snapshot carries no history: it starts at the snapshot's height, like Python with a pre-v13 snapshot)
        let ws = c.lock_weights_now(height as i128);
        c.lockw_hist.push((height as i128, ws));
        c.state.utxo.set_maturity(c.p.coinbase_maturity);
        c.state.utxo.set_unshield_delay(c.p.unshield_delay);
        c.remember(confirmed);
        Ok(c)
    }

    /// First block an asset action is valid in (`actions.activation_height`, rules v10).
    fn activation_height(&self, t: &str, d: Option<&BTreeMap<String, PyJson>>) -> u64 {
        const NAMES: [&str; 4] = ["name_register", "name_renew", "name_transfer", "name_set_primary"];
        const FOLLOW: [&str; 5] = ["listing_buy", "listing_cancel", "auction_bid", "auction_settle", "auction_cancel"];
        let p = &self.p;
        if t == "art_multisend" {
            return 1;
        }
        if crate::assets::is_fair_type(t) {
            return p.fair_mint_activation_height;
        }
        if NAMES.contains(&t) {
            return p.artnames_activation_height;
        }
        if let (true, Some(d)) = (t == "listing_create" || t == "auction_create", d) {
            let kind = d.get("kind").and_then(|v| v.as_str());
            if (t == "listing_create" && kind == Some("name")) || (t == "auction_create" && d.contains_key("name") && !d.contains_key("nft")) {
                return p.artnames_activation_height;
            }
            if (t == "listing_create" && kind == Some("artnft")) || (t == "auction_create" && d.contains_key("nft")) {
                return p.artnft_transfer_height;
            }
        }
        if FOLLOW.contains(&t) {
            return p.assets_activation_height.min(p.artnames_activation_height).min(p.artnft_transfer_height);
        }
        p.assets_activation_height
    }

    pub fn genesis(&self) -> &Block {
        &self.genesis
    }
    /// REPLAY / AUDIT ONLY (see `TipContext::trust_claimed_difficulty`): never call this on a live node.
    pub fn set_trust_claimed_difficulty(&mut self, on: bool) {
        self.ctx.trust_claimed_difficulty = on;
    }

    pub fn tip_hash(&self) -> &str {
        &self.state.tip_hash
    }
    pub fn pow_enabled(&self) -> bool {
        self.ctx.pow_enabled()
    }
    pub fn height(&self) -> u64 {
        self.state.tip_height
    }
    /// hash of the consensus parameters (empty for a built-in profile): exchanged in the P2P handshake
    pub fn params_hash(&self) -> &str {
        &self.p.params_hash
    }

    pub fn chain_id(&self) -> &str {
        &self.state.chain_id
    }
    pub fn state_hash(&self) -> String {
        self.state.hash()
    }
    /// Spendable balance: UTXO balance minus locked stake, delegations and unbonding.
    pub fn balance(&self, addr: &str) -> i128 {
        self.balance_at(addr, self.state.tip_height as i128 + 1)
    }

    /// Spendable in block `at_block`: minus money minted too recently (COINBASE_MATURITY), minus locked stake / unbonding.
    pub fn balance_at(&self, addr: &str, at_block: i128) -> i128 {
        (self.state.utxo.get_spendable(addr, at_block) - self.state.registry.locked_of(addr)).max(0)
    }

    /// Minted money of `addr` that is still maturing.
    pub fn immature(&self, addr: &str) -> i128 {
        self.state.utxo.immature(addr, self.state.tip_height as i128 + 1)
    }

    fn remember(&mut self, hashes: Vec<String>) {
        for h in hashes {
            if self.confirmed.insert(h.clone()) {
                self.confirmed_order.push_back(h);
            }
        }
        if self.confirmed.len() > CONFIRMED_CAP {
            while self.confirmed_order.len() > CONFIRMED_KEEP {
                if let Some(old) = self.confirmed_order.pop_front() {
                    self.confirmed.remove(&old);
                }
            }
        }
    }

    /// Spendable balance as seen by the block being validated (earlier transactions of the block
    /// have already changed the registry and spent coins).
    fn balance_in(&self, sc: &Scratch, addr: &str) -> i128 {
        (self.state.utxo.get_spendable(addr, sc.block_index) - sc.reg.locked_of(addr)).max(0)
    }

    fn spendable_in(&self, sc: &Scratch, addr: &str) -> i128 {
        (self.balance_in(sc, addr) - *sc.spent.get(addr).unwrap_or(&0)).max(0)
    }

    /// One non-coinbase transaction as it would sit in a block (`Blockchain._tx_problem`).
    fn tx_problem(&self, tx: &Transaction, sc: &mut Scratch) -> Result<(), BlockError> {
        let bad = |m: &str| Err(BlockError::Invalid(m.to_string()));
        let t = tx.tx_type.as_str();
        let max_supply = self.p.max_supply as i128;
        if tx.amount < 0 || tx.fee < 0 || tx.amount > max_supply || tx.fee > max_supply {
            return bad("Negative or out-of-range amount/fee");
        }
        if tx.recipient.is_empty() {
            return bad("Empty recipient");
        }
        if tx.recipient != ZERO_ADDR && is_user_type(t) && !is_valid_address(&tx.recipient) {
            return bad("Invalid recipient address (format/checksum)");
        }
        let h = tx.tx_hash();
        if sc.seen.contains(&h) || self.confirmed.contains(&h) {
            return bad("Duplicate transaction");
        }
        if is_user_type(t) {
            if tx.sender == ZERO_ADDR || tx.sender.is_empty() {
                return bad("Invalid sender");
            }
            if tx.signature.is_empty() || tx.public_key.is_empty() {
                return bad("Signature and public key required");
            }
            match verify_sender(&tx.sender, &tx.public_key, &tx.signature, &h) {
                Ok(()) => {}
                Err(SenderError::BadKeyFormat) => return bad("Invalid public key format"),
                Err(SenderError::AddressMismatch) => return bad("Public key does not match sender address"),
                Err(SenderError::SchemeInactive) => return bad(SCHEME_INACTIVE_MSG),
                Err(SenderError::Sig(e)) => return Err(BlockError::Invalid(format!("Bad signature: {}", e.message()))),
            }
            if !self.state.chain_id.is_empty() && tx.chain_id != self.state.chain_id {
                return bad("Chain ID mismatch");
            }
            let max_memo = memo_limit(t);
            if tx.memo.chars().count() > max_memo {
                return bad("Memo too long");
            }
            if t == "transfer" && tx.amount > 0 && tx.amount < self.p.min_tx_amount as i128 {
                return bad("Amount below dust limit");
            }
            if (tx.fee as u128) < tx.calc_min_fee(&self.p) {
                return bad("Fee too low");
            }
            let last_n = (*self.state.account_nonces.get(&tx.sender).unwrap_or(&0))
                .max(*sc.nonce.get(&tx.sender).unwrap_or(&0));
            if tx.nonce <= last_n {
                return bad("Invalid nonce");
            }
            let need = tx.amount + tx.fee;
            if self.balance_in(sc, &tx.sender) - *sc.spent.get(&tx.sender).unwrap_or(&0) < need {
                return bad("Insufficient balance");
            }
            *sc.spent.entry(tx.sender.clone()).or_insert(0) += need;
            sc.nonce.insert(tx.sender.clone(), tx.nonce);
            if t != "transfer" {
                self.apply_action(tx, &h, sc)?;
            }
        } else if t == ATTEST_TYPE {
            self.attestation_problem(tx, sc)?;
        } else {
            return bad("Unknown transaction type");
        }
        sc.seen.insert(h);
        Ok(())
    }

    /// `Blockchain._attestation_problem` for a block that is being validated (`trusted = false`).
    fn attestation_problem(&self, tx: &Transaction, sc: &mut Scratch) -> Result<(), BlockError> {
        let bad = |m: &str| Err(BlockError::Invalid(m.to_string()));
        if tx.amount != 0 || tx.fee != 0 || tx.timestamp != 0 {
            return bad("Invalid attestation: amount, fee and timestamp must be 0");
        }
        if tx.recipient != ZERO_ADDR {
            return bad("Invalid attestation: recipient must be the zero address");
        }
        let height = tx.nonce;
        let w = self.p.attest_window as i128;
        if !(sc.block_index - w <= height && height <= sc.block_index - 1) {
            return bad("Attestation outside the window");
        }
        if height < self.p.validator_phase_start as i128 {
            return bad("Attestation before the validator phase");
        }
        let matches = self.recent.iter().any(|(i, hh)| *i == height && *hh == tx.memo);
        if !matches {
            return bad("Attestation does not match the block at that height");
        }
        if !self.state.chain_id.is_empty() && tx.chain_id != self.state.chain_id {
            return bad("Chain ID mismatch");
        }
        let key = (tx.sender.clone(), height);
        if sc.attest.contains(&key) || self.state.attest_book.get(&height).map_or(false, |s| s.contains(&tx.sender)) {
            return bad("Duplicate attestation");
        }
        if tx.signature.is_empty() || tx.public_key.is_empty() {
            return bad("Signature and public key required");
        }
        match verify_sender(&tx.sender, &tx.public_key, &tx.signature, &tx.tx_hash()) {
            Ok(()) => {}
            Err(SenderError::BadKeyFormat) => return bad("Invalid public key format"),
            Err(SenderError::AddressMismatch) => return bad("Public key does not match sender address"),
            Err(SenderError::SchemeInactive) => return bad(SCHEME_INACTIVE_MSG),
            Err(SenderError::Sig(e)) => return Err(BlockError::Invalid(format!("Bad signature: {}", e.message()))),
        }
        match sc.reg.validators.get(&tx.sender) {
            Some(v) if v.is_active(&self.p, height) => {}
            _ => return bad("Attestation from a validator that was not active"),
        }
        sc.attest.insert(key);
        Ok(())
    }

    /// `ids` payload helper: a list of 1..=128-char strings (`actions._ids`); empty lists are allowed.
    fn ids(v: Option<&PyJson>) -> Option<Vec<String>> {
        match v {
            Some(PyJson::Arr(a)) => a
                .iter()
                .map(|x| x.as_str().filter(|s| !s.is_empty() && s.chars().count() <= 128).map(|s| s.to_string()))
                .collect(),
            _ => None,
        }
    }

    /// (sender, nonce, tx hash) of the user transactions of a block (InstantLock evidence).
    fn user_tx_keys(b: &Block) -> Vec<(String, i128, String)> {
        b.transactions.iter().skip(1).filter(|t| is_user_type(&t.tx_type)).map(|t| (t.sender.clone(), t.nonce, t.tx_hash())).collect()
    }

    /// The transaction tuple an ilock signature covers (`instantlock.ilock_tx`).
    fn ilock_tuple(chain_id: &str, validator: &str, height: i128, sender: &str, nonce: i128, txh: &str, pk: &str, sig: &str) -> Transaction {
        Transaction {
            sender: validator.to_string(),
            recipient: ZERO_ADDR.to_string(),
            amount: 0,
            fee: 0,
            nonce: height,
            timestamp: 0,
            tx_type: "ilock".to_string(),
            memo: format!("{{\"from\":\"{sender}\",\"nonce\":{nonce},\"tx\":\"{txh}\"}}"),
            signature: sig.to_string(),
            public_key: pk.to_string(),
            chain_id: chain_id.to_string(),
        }
    }

    fn sig_ok(t: &Transaction) -> bool {
        verify_sender(&t.sender, &t.public_key, &t.signature, &t.tx_hash()).is_ok()
    }

    /// rules v12 `actions.ilock_evidence_problem` (docs/31-instant-lock.md section 6). Returns the validator's address.
    fn ilock_evidence_problem(&self, chain_id: &str, d: &BTreeMap<String, PyJson>, reg: &crate::registry::Registry, block_index: i128) -> Result<String, String> {
        let invalid = || "Invalid validator_slash payload".to_string();
        if block_index < self.p.ilock_activation_height.min(i128::MAX as u64) as i128 {
            return Err(format!("InstantLock evidence is not active before block {}", self.p.ilock_activation_height));
        }
        let hex64 = |x: &str| x.len() == 64 && x.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c));
        let sender_ok = |x: &str| !x.is_empty() && x.len() <= 128 && x.bytes().all(|c| c.is_ascii_alphanumeric());
        let int0 = |v: &PyJson| match v {
            PyJson::Int(h) if *h >= 0 => Some(*h),
            _ => None,
        };
        fn keys(m: &BTreeMap<String, PyJson>) -> Vec<&str> {
            m.keys().map(|k| k.as_str()).collect()
        }
        let s = |v: &PyJson| v.as_str().map(|x| x.to_string());
        let target = |validator: &str, lowest: i128| -> Result<(), String> {
            let v = reg.validators.get(validator).ok_or("Validator not found")?;
            if v.slash_count > 0 {
                return Err("Validator already slashed".into());
            }
            if lowest < v.registered_at {
                return Err("Slash evidence is older than the validator's registration".into());
            }
            Ok(())
        };
        match d.get("kind").and_then(|k| k.as_str()) {
            Some("ilock") => {
                if keys(d) != ["a", "b", "from", "kind", "nonce", "pk", "validator"] {
                    return Err(invalid());
                }
                let validator = s(&d["validator"]).ok_or_else(invalid)?;
                let pk = s(&d["pk"]).ok_or_else(invalid)?;
                let from = s(&d["from"]).filter(|x| sender_ok(x)).ok_or_else(invalid)?;
                let nonce = int0(&d["nonce"]).ok_or_else(invalid)?;
                let mut items: Vec<(i128, String, String)> = vec![];
                for k in ["a", "b"] {
                    let e = d[k].as_obj().ok_or_else(invalid)?;
                    if keys(e) != ["height", "sig", "tx"] {
                        return Err(invalid());
                    }
                    let h = int0(&e["height"]).ok_or_else(invalid)?;
                    let txh = s(&e["tx"]).filter(|x| hex64(x)).ok_or_else(invalid)?;
                    let sig = s(&e["sig"]).filter(|x| !x.is_empty()).ok_or_else(invalid)?;
                    items.push((h, txh, sig));
                }
                if chain_id != self.state.chain_id {
                    return Err("Chain ID mismatch".into());
                }
                if items[0].1 == items[1].1 {
                    return Err("Slash evidence must name two different transactions".into());
                }
                target(&validator, items[0].0.min(items[1].0))?;
                for (h, txh, sig) in &items {
                    if !Self::sig_ok(&Self::ilock_tuple(chain_id, &validator, *h, &from, nonce, txh, &pk, sig)) {
                        return Err("Invalid slash evidence signature".into());
                    }
                }
                Ok(validator)
            }
            Some("ilock_attest") => {
                // rules v13: the evidence also carries "lock" and must show that the lock formed (> 2/3 of the lock
                // weight at the promise's height)
                let proof = block_index >= self.p.ilock_proof_height.min(i128::MAX as u64) as i128;
                let want: &[&str] = if proof { &["attest", "ilock", "kind", "lock", "pk", "validator"] } else { &["attest", "ilock", "kind", "pk", "validator"] };
                if keys(d) != want {
                    return Err(invalid());
                }
                let validator = s(&d["validator"]).ok_or_else(invalid)?;
                let pk = s(&d["pk"]).ok_or_else(invalid)?;
                let il = d["ilock"].as_obj().ok_or_else(invalid)?;
                let at = d["attest"].as_obj().ok_or_else(invalid)?;
                if keys(il) != ["from", "height", "nonce", "sig", "tx"] || keys(at) != ["hash", "height", "sig"] {
                    return Err(invalid());
                }
                let il_h = int0(&il["height"]).ok_or_else(invalid)?;
                let il_from = s(&il["from"]).filter(|x| sender_ok(x)).ok_or_else(invalid)?;
                let il_nonce = int0(&il["nonce"]).ok_or_else(invalid)?;
                let il_tx = s(&il["tx"]).filter(|x| hex64(x)).ok_or_else(invalid)?;
                let il_sig = s(&il["sig"]).filter(|x| !x.is_empty()).ok_or_else(invalid)?;
                let at_h = int0(&at["height"]).ok_or_else(invalid)?;
                let at_hash = s(&at["hash"]).filter(|x| hex64(x)).ok_or_else(invalid)?;
                let at_sig = s(&at["sig"]).filter(|x| !x.is_empty()).ok_or_else(invalid)?;
                let mut lock: Vec<(String, String, i128, String)> = Vec::new();
                if proof {
                    let lk = match &d["lock"] {
                        PyJson::Arr(v) => v,
                        _ => return Err(invalid()),
                    };
                    if lk.is_empty() || lk.len() > self.p.ilock_proof_max_sigs {
                        return Err(invalid());
                    }
                    for e in lk {
                        let e = e.as_obj().ok_or_else(invalid)?;
                        if keys(e) != ["height", "pk", "sig", "validator"] {
                            return Err(invalid());
                        }
                        let h = int0(&e["height"]).ok_or_else(invalid)?;
                        let sig = s(&e["sig"]).filter(|x| !x.is_empty()).ok_or_else(invalid)?;
                        let v = s(&e["validator"]).filter(|x| sender_ok(x)).ok_or_else(invalid)?;
                        let vpk = s(&e["pk"]).ok_or_else(invalid)?;
                        lock.push((v, vpk, h, sig));
                    }
                }
                if chain_id != self.state.chain_id {
                    return Err("Chain ID mismatch".into());
                }
                target(&validator, il_h.min(at_h))?;
                if !Self::sig_ok(&Self::ilock_tuple(chain_id, &validator, il_h, &il_from, il_nonce, &il_tx, &pk, &il_sig)) {
                    return Err("Invalid slash evidence signature".into());
                }
                let att = Transaction {
                    sender: validator.clone(),
                    recipient: ZERO_ADDR.to_string(),
                    amount: 0,
                    fee: 0,
                    nonce: at_h,
                    timestamp: 0,
                    tx_type: ATTEST_TYPE.to_string(),
                    memo: at_hash.clone(),
                    signature: at_sig,
                    public_key: pk.clone(),
                    chain_id: chain_id.to_string(),
                };
                if !Self::sig_ok(&att) {
                    return Err("Invalid slash evidence signature".into());
                }
                let tip = block_index - 1;
                let depth = self.p.max_reorg_depth;
                let in_chain = tip - depth <= at_h
                    && at_h <= tip
                    && self.recent_txs.iter().any(|(h, hh, _)| *h == at_h && *hh == at_hash);
                if !in_chain {
                    return Err("The attested block is not in this chain".into());
                }
                let lo = il_h.max(tip - depth).max(1);
                let found = self.recent_txs.iter().any(|(h, _, keys)| {
                    *h >= lo && *h <= at_h && keys.iter().any(|(snd, n, txh)| *snd == il_from && *n == il_nonce && *txh != il_tx)
                });
                if !found {
                    return Err("No transaction of the attested chain contradicts the ilock".into());
                }
                if !proof {
                    return Ok(validator);
                }
                if il_h < tip - 2 * depth {
                    return Err("The ilock is too old to weigh its lock".into());
                }
                let ws = match self.lock_weights_at(il_h) {
                    Some(w) if !w.is_empty() => w,
                    _ => return Err(format!("The lock weights at block {} are not known", il_h)),
                };
                let mut signers: BTreeSet<String> = BTreeSet::new();
                signers.insert(validator.clone());
                for (v, vpk, h, sig) in lock {
                    if signers.contains(&v) {
                        return Err("The lock names a validator twice".into());
                    }
                    if !Self::sig_ok(&Self::ilock_tuple(chain_id, &v, h, &il_from, il_nonce, &il_tx, &vpk, &sig)) {
                        return Err("Invalid lock signature".into());
                    }
                    signers.insert(v);
                }
                let total: u128 = ws.values().sum();
                let have: u128 = signers.iter().map(|v| ws.get(v).copied().unwrap_or(0)).sum();
                if 3 * have <= 2 * total {
                    return Err("The evidence does not show a formed lock (its signers held at most 2/3 of the lock weight)".into());
                }
                Ok(validator)
            }
            _ => Err(invalid()),
        }
    }

    /// v4 `actions.slash_evidence_problem`: two attestations by one registered, not yet slashed validator for two different
    /// blocks at one height, both validly signed for this chain. Returns the validator's address.
    /// Rules v12 adds InstantLock evidence (a "kind" key): `ilock_evidence_problem`.
    fn slash_evidence_problem(&self, chain_id: &str, d: &BTreeMap<String, PyJson>, reg: &crate::registry::Registry, block_index: i128) -> Result<String, String> {
        if d.contains_key("kind") {
            return self.ilock_evidence_problem(chain_id, d, reg, block_index);
        }
        let invalid = || "Invalid validator_slash payload".to_string();
        let keys: Vec<&str> = d.keys().map(|k| k.as_str()).collect();
        if keys != ["a", "b", "height", "pk", "validator"] {
            return Err(invalid());
        }
        let validator = d["validator"].as_str().ok_or_else(invalid)?.to_string();
        let pk = d["pk"].as_str().ok_or_else(invalid)?.to_string();
        let height = match &d["height"] {
            PyJson::Int(h) if *h >= 0 => *h,
            _ => return Err(invalid()),
        };
        if chain_id != self.state.chain_id {
            return Err("Chain ID mismatch".into());
        }
        let mut items: Vec<(String, String)> = vec![];
        for k in ["a", "b"] {
            let e = d[k].as_obj().ok_or_else(invalid)?;
            let ek: Vec<&str> = e.keys().map(|k| k.as_str()).collect();
            if ek != ["hash", "sig"] {
                return Err(invalid());
            }
            let h = e["hash"].as_str().ok_or_else(invalid)?;
            let sig = e["sig"].as_str().ok_or_else(invalid)?;
            if h.len() != 64 || !h.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
                return Err(invalid());
            }
            items.push((h.to_string(), sig.to_string()));
        }
        if items[0].0 == items[1].0 {
            return Err("Slash evidence must name two different blocks".into());
        }
        let v = reg.validators.get(&validator).ok_or("Validator not found")?;
        if v.slash_count > 0 {
            return Err("Validator already slashed".into());
        }
        if height < v.registered_at {
            return Err("Slash evidence is older than the validator's registration".into());
        }
        for (h, sig) in &items {
            let att = Transaction {
                sender: validator.clone(),
                recipient: ZERO_ADDR.to_string(),
                amount: 0,
                fee: 0,
                nonce: height,
                timestamp: 0,
                tx_type: ATTEST_TYPE.to_string(),
                memo: h.clone(),
                signature: sig.clone(),
                public_key: pk.clone(),
                chain_id: chain_id.to_string(),
            };
            if verify_sender(&att.sender, &att.public_key, &att.signature, &att.tx_hash()).is_err() {
                return Err("Invalid slash evidence signature".into());
            }
        }
        Ok(validator)
    }

    /// rules v16 apply to block `index`
    fn v16(&self, index: i128) -> bool {
        index >= self.p.rules_v16_height.min(i64::MAX as u64) as i128
    }

    fn memo_obj(tx: &Transaction) -> Option<BTreeMap<String, PyJson>> {
        match pyjson::loads(&tx.memo) {
            // (an integer beyond 128 bits anywhere makes the memo invalid, like `actions._json`)
            Some(PyJson::Obj(m)) if !m.values().any(|v| v.has_big_int()) => Some(m),
            _ => None,
        }
    }

    /// v5 governance: the coinbase memo signals for the proposals listed in `ARTCOIN_SIGNAL` (comma separated ids or 16-hex
    /// prefixes), as `Blockchain.coinbase_signal_memo` does. Only proposals that are signalling right now are written.
    pub fn coinbase_signal_memo(&self) -> String {
        let want: Vec<String> = std::env::var("ARTCOIN_SIGNAL")
            .unwrap_or_default()
            .split(',')
            .map(|x| x.trim().to_lowercase())
            .filter(|x| x.len() >= 16)
            .collect();
        if want.is_empty() {
            return String::new();
        }
        let live: Vec<String> = self
            .state
            .governance
            .signalling_ids()
            .into_iter()
            .filter(|id| want.iter().any(|w| id.starts_with(&w[..16])))
            .collect();
        crate::governance::signal_memo(&live)
    }

    /// `actions.check_apply`: validate and APPLY one action to the scratch state.
    fn apply_action(&self, tx: &Transaction, tx_hash: &str, sc: &mut Scratch) -> Result<(), BlockError> {
        let bad = |m: &str| Err(BlockError::Invalid(m.to_string()));
        let t = tx.tx_type.as_str();
        let who = tx.sender.as_str();
        if (t == "gov_propose" || t == "gov_vote") && !self.p.gov_enabled {
            return bad("Governance is disabled in this version");
        }
        let want: Option<i128> = match t {
            "nft_merge" => Self::memo_obj(tx)
                .and_then(|d| Self::ids(d.get("nfts")))
                .filter(|ids| !ids.is_empty())
                .and_then(|ids| sc.nfts.get(&ids[0]).map(|first| nft_ops::merge_fee(&first.rarity) as i128)),
            "validator_register" => Some(self.p.validator_burn as i128),
            "gov_propose" => Some(self.p.gov_deposit as i128),
            _ if assets::is_asset_type(t) => {
                if assets::is_shield_type(t) || assets::is_spool_type(t) {
                    // earliest height + the governance switch (`governance.feature_problem`)
                    if let Some(e) = crate::governance::feature_problem(&self.p, &sc.gov, t, sc.block_index) {
                        return bad(&e);
                    }
                } else {
                    let h = self.activation_height(t, Self::memo_obj(tx).as_ref()) as i128;
                    if sc.block_index < h {
                        return bad(&format!("{t} is not active before block {h}"));
                    }
                }
                let st = sc.assets.as_ref().unwrap_or(&self.state.assets);
                assets::required_amount(st, self.p.max_supply as i128, t, Self::memo_obj(tx).as_ref(), self.v16(sc.block_index))
            }
            _ => Some(0),
        };
        if t == "nft_transfer" && sc.block_index < self.p.artnft_transfer_height as i128 {
            return bad(&format!("ArtNFTs cannot be transferred before block {}", self.p.artnft_transfer_height));
        }
        let want = match want {
            Some(w) => w,
            None => return bad("Invalid action payload"),
        };
        if t == "spool_deposit" && self.v16(sc.block_index) {
            // a budget: at least the price now, at most BUDGET_MAX times that (`spool.budget_ok`)
            if tx.amount < want || tx.amount > assets::spool::BUDGET_MAX * want {
                return bad("spool_deposit must carry the price of its shares, at most ten times");
            }
        } else if tx.amount != want {
            return bad("action must burn exactly the required amount");
        }
        if t != "nft_transfer" && tx.recipient != ZERO_ADDR {
            return bad("action recipient must be the zero address");
        }
        if assets::is_asset_type(t) {
            let d = match Self::memo_obj(tx) {
                Some(d) => d,
                None => return bad("Invalid action payload"),
            };
            // a staking pool only takes deposits for validators that are registered and have not exited
            let live: BTreeSet<String> = if t == "spool_deposit" {
                sc.reg.validators.iter().filter(|(_, v)| !v.exited && v.active).map(|(a, _)| a.clone()).collect()
            } else {
                BTreeSet::new()
            };
            let stake_room = if t == "spool_deposit" {
                let st = sc.assets.as_ref().unwrap_or(&self.state.assets);
                d.get("validator").and_then(|v| v.as_str()).and_then(|v| sc.reg.stake_room_with(&self.p, v, &assets::spool::pool_values(st)))
            } else {
                None
            };
            let private_room = if t == "shield_deposit" || t == "spool_deposit" {
                let st = sc.assets.as_ref().unwrap_or(&self.state.assets);
                assets::cap::room(st, t, sc.block_index, self.p.block_reward, self.p.halving_interval, self.p.max_supply, self.p.shield_cap_bps, self.p.spool_cap_bps)
            } else {
                None
            };
            let at = assets::Tx {
                sender: who,
                amount: tx.amount,
                hash: tx_hash,
                block_index: sc.block_index,
                max_supply: self.p.max_supply as i128,
                chain_id: &tx.chain_id,
                live_validators: &live,
                stake_room,
                private_room,
                // the ArtNFT a listing / auction puts up for sale (market.py `_artnft_problem`)
                nft: d.get("nft").and_then(|v| v.as_str()).and_then(|id| sc.nfts.get(id))
                    .map(|n| (n.owner.clone(), !n.staked_to.is_empty())),
                recent_miners: &self.recent_miners,
                grants: &self.p.grants_address,
                app_fee_height: self.p.app_fee_activation_height as i128,
                v16: self.v16(sc.block_index),
                low_height: self.p.epoch_low_height.min(i64::MAX as u64) as i128,
            };
            let a = sc.assets.get_or_insert_with(|| self.state.assets.clone());
            let res = assets::apply(a, &at, t, &d, &mut sc.out).map_err(BlockError::Invalid);
            // money minted by the asset module (the reward part of a pool withdrawal) joins the claim mints, in transaction order
            for (key, addr, sat) in sc.out.mints.drain(..) {
                sc.mints.push((key, addr, sat as u64));
            }
            // ArtNFTs the market hands over (into custody, to a buyer, back to the seller)
            let moves: Vec<(String, String)> = sc.out.nft_moves.drain(..).collect();
            if res.is_ok() {
                for (id, to) in moves {
                    if let Some(n) = sc.nfts.get(&id) {
                        let mut moved = n.clone();
                        moved.owner = to;
                        sc.nfts.put(moved);
                    }
                }
            }
            return res;
        }
        match t {
            "nft_transfer" => {
                if !is_valid_address(&tx.recipient) || tx.recipient == who {
                    return bad("Invalid nft_transfer recipient");
                }
                let nft = match sc.nfts.get(&tx.memo) {
                    Some(n) => n.clone(),
                    None => return bad("NFT not found"),
                };
                if nft.owner != who {
                    return bad("Not your NFT");
                }
                if !nft.staked_to.is_empty() {
                    return bad("NFT is locked by a validator");
                }
                let mut moved = nft;
                moved.owner = tx.recipient.clone();
                sc.nfts.put(moved);
                Ok(())
            }
            "nft_merge" => {
                let ids = Self::memo_obj(tx).and_then(|d| Self::ids(d.get("nfts"))).unwrap_or_default();
                let unique: BTreeSet<&String> = ids.iter().collect();
                if unique.len() != ids.len() {
                    return bad("Duplicate NFT in merge");
                }
                let mut parents: Vec<Nft> = Vec::with_capacity(ids.len());
                for id in &ids {
                    match sc.nfts.get(id) {
                        Some(n) => parents.push(n.clone()),
                        None => return bad("NFT not found"),
                    }
                }
                let refs: Vec<&Nft> = parents.iter().collect();
                nft_ops::validate_merge(&refs, who).map_err(BlockError::Invalid)?;
                let merged = nft_ops::create_merged(&refs, who, tx_hash, sc.block_ts);
                for id in &ids {
                    sc.nfts.remove(id);
                }
                sc.nfts.put(merged);
                Ok(())
            }
            "validator_register" => {
                let d = Self::memo_obj(tx);
                let burn = d.as_ref().and_then(|d| Self::ids(d.get("burn")));
                let lock = d.as_ref().and_then(|d| Self::ids(d.get("lock")));
                let name = match d.as_ref().and_then(|d| d.get("name")) {
                    None => Some(String::new()),
                    Some(PyJson::Str(s)) => Some(s.clone()),
                    Some(_) => None,
                };
                let (burn, lock, name) = match (burn, lock, name) {
                    (Some(b), Some(l), Some(n)) => (b, l, n),
                    _ => return bad("Invalid validator_register payload"),
                };
                let spendable = u64::try_from(self.spendable_in(sc, who)).unwrap_or(u64::MAX);
                let tip = sc.tip_height;
                sc.reg.register(&self.p, who, &burn, &lock, &mut sc.nfts, tip, spendable, &name).map_err(BlockError::Invalid)
            }
            "validator_set_name" => sc.reg.set_name(who, &tx.memo).map_err(BlockError::Invalid),
            "validator_exit" => {
                let tip = sc.tip_height;
                sc.reg.exit_validator(who, tip, &self.p, &mut sc.nfts).map_err(BlockError::Invalid)
            }
            "validator_slash" => {
                let d = match Self::memo_obj(tx) {
                    Some(d) => d,
                    None => return bad("Invalid validator_slash payload"),
                };
                let validator = self.slash_evidence_problem(&tx.chain_id, &d, &sc.reg, sc.block_index).map_err(BlockError::Invalid)?;
                let tip = sc.tip_height;
                sc.reg.slash(&validator, who, tip, &self.p, &mut sc.nfts).map_err(BlockError::Invalid)
            }
            "validator_commission" => {
                let bps = Self::memo_obj(tx).and_then(|d| d.get("bps").and_then(|v| v.as_int()));
                match bps {
                    Some(b) if (0..=10_000).contains(&b) => {
                        let tip = sc.tip_height;
                        sc.reg.set_commission(who, b, tip).map_err(BlockError::Invalid)
                    }
                    _ => bad("Invalid commission payload"),
                }
            }
            "stake" | "unstake" => {
                let d = Self::memo_obj(tx);
                let val = d.as_ref().and_then(|d| d.get("validator")).and_then(|v| v.as_str()).map(|s| s.to_string());
                let amt = d.as_ref().and_then(|d| d.get("amount")).and_then(|v| v.as_int()).filter(|a| *a > 0);
                let (val, amt) = match (val, amt) {
                    (Some(v), Some(a)) => (v, a),
                    _ => return bad("Invalid stake/unstake payload"),
                };
                // anything above u64 can never be covered by a balance or a stake: rejected either way
                let amt = match u64::try_from(amt) {
                    Ok(a) => a,
                    Err(_) => return bad("Amount out of range"),
                };
                let tip = sc.tip_height;
                if t == "stake" {
                    let spendable = u64::try_from(self.spendable_in(sc, who)).unwrap_or(u64::MAX);
                    sc.reg.stake(&self.p, who, &val, amt, spendable).map_err(BlockError::Invalid)
                } else {
                    sc.reg.unstake(&self.p, who, &val, amt, tip).map_err(BlockError::Invalid)
                }
            }
            "gov_propose" => {
                // v5 feature-switch governance (docs/28-governance.md); the deposit was burned by the transaction
                let d = Self::memo_obj(tx);
                let snap = sc.reg.bonded_snapshot();
                let (tip, idx) = (sc.tip_height, sc.block_index);
                sc.gov.propose(&self.p, d.as_ref(), who, tx_hash, tip, idx, snap).map_err(BlockError::Invalid)
            }
            "gov_vote" => {
                let d = Self::memo_obj(tx);
                let has = sc.reg.has_bonded_stake(who);
                let idx = sc.block_index;
                sc.gov.vote(&self.p, d.as_ref(), who, idx, has).map_err(BlockError::Invalid)
            }
            "claim" => match sc.reg.claim(who) {
                None => bad("Nothing to claim"),
                Some(sat) => {
                    let key = sha256_hex(format!("claim:{}", tx_hash).as_bytes());
                    sc.mints.push((key, who.to_string(), sat));
                    Ok(())
                }
            },
            _ => bad("Unknown action"),
        }
    }

    /// `_received_bytes` (the size of the text as received) is ignored since the review of release77: it depended on the sender.
    /// The limit is on `codec::consensus_size`, the same number on every node and in Python.
    pub fn submit_block(&mut self, block: &Block, _received_bytes: usize, now_secs: i128) -> Result<(), BlockError> {
        if crate::codec::consensus_size(block) > MAX_BLOCK_BYTES {
            return Err(BlockError::TooLarge);
        }
        if block.hash == block.compute_hash() && block.difficulty >= 0 && block.previous_hash != self.state.tip_hash {
            return Err(BlockError::NotTip);
        }
        // decided on the PRE-block state: the same state the miner's coinbase limit was computed on
        let tip = self.state.tip_height as i128;
        let pool_applies = tip >= self.p.validator_phase_start as i128 && self.state.registry.has_active(&self.p, tip);
        let idx_u = block.index.max(0) as u64;
        let expected = rewards::miner_base_reward(&self.p, idx_u, pool_applies);
        check_header(&self.p, &self.ctx, block, expected, now_secs).map_err(BlockError::Header)?;
        // audit #4: the coinbase recipient must be a real address too
        if block.index >= 1 && block.transactions.first().map_or(true, |t| !is_valid_address(&t.recipient)) {
            return Err(BlockError::Header(HeaderError::InvalidMiner));
        }
        if block.previous_hash != self.state.tip_hash {
            return Err(BlockError::NotTip);
        }

        // --- transactions (scratch, nothing is mutated yet) ---
        let txs = &block.transactions;
        let cb = &txs[0];
        if cb.tx_type != "coinbase" {
            return Err(BlockError::Invalid("First transaction must be the coinbase".into()));
        }
        // neither field is covered by any hash: a copy of a real block could carry 1 MB of junk there
        if !cb.signature.is_empty() || !cb.public_key.is_empty() {
            return Err(BlockError::Invalid("Invalid coinbase: it carries no signature or public key".into()));
        }
        if cb.sender != ZERO_ADDR || cb.fee != 0 || cb.amount < 0 || cb.recipient.is_empty() {
            return Err(BlockError::Invalid("Invalid coinbase".into()));
        }
        if cb.nonce != block.index {
            return Err(BlockError::Invalid("Invalid coinbase nonce".into()));
        }
        let mut sc = Scratch {
            seen: HashSet::new(),
            spent: HashMap::new(),
            nonce: HashMap::new(),
            attest: HashSet::new(),
            nfts: NftOverlay::new(&self.state.nfts),
            reg: self.state.registry.clone(),
            gov: self.state.governance.clone(),
            mints: Vec::new(),
            assets: None,
            out: assets::Out::default(),
            block_index: block.index,
            block_ts: block.timestamp,
            tip_height: tip,
        };
        sc.seen.insert(cb.tx_hash());
        for tx in &txs[1..] {
            if tx.tx_type == "coinbase" {
                return Err(BlockError::Invalid("More than one coinbase".into()));
            }
            self.tx_problem(tx, &mut sc)?;
        }
        let minted: i128 = cb.amount + sc.mints.iter().map(|m| m.2 as i128).sum::<i128>();
        // ART held in custody by the asset modules (bids, buy-order locks, pool reserves) is part of the supply
        // although it is not a UTXO; payouts out of custody are conserving and never count as minted
        if self.state.utxo.total_supply() + self.state.assets.custody_art + minted > self.p.max_supply as i128 {
            return Err(BlockError::Invalid("Supply cap violation".into()));
        }
        let Scratch { nfts, mut reg, mut gov, mints, assets, out, .. } = sc;
        let nft_changes = nfts.into_changes();

        // --- everything valid: apply ---
        for (id, change) in nft_changes {
            match change {
                Some(n) => {
                    self.state.nfts.insert(id, n);
                }
                None => {
                    self.state.nfts.remove(&id);
                }
            }
        }
        if let Some(a) = assets {
            self.state.assets = a;
        }
        let idx = block.index as u64;
        let seed = poaw::art_seed(&block.hash, idx, self.p.art_seed_height);   // rules v14
        let (_, _, _, _, total_q) = poaw::aesthetic_score_q(&seed)
            .ok_or_else(|| BlockError::Invalid("hash is not hex".into()))?;
        let era = rewards::era(&self.p, idx);
        if rewards::nft_should_mint(&self.p, idx, era) {
            let (rarity, boost) = poaw::nft_rarity_q(total_q, era);
            let mut nft = Nft::mint(&block.hash, idx, &block.miner, total_q, era, rarity, boost, block.timestamp);
            nft.art_hash = seed;
            self.state.nfts.insert(nft.nft_id.clone(), nft);
        }
        for tx in txs {
            if is_user_type(&tx.tx_type) {
                let e = self.state.account_nonces.entry(tx.sender.clone()).or_insert(0);
                *e = (*e).max(tx.nonce);
            }
        }
        self.state.utxo.process_block(block);
        for (key, addr, sat) in &mints {
            self.state.utxo.add_mint(key, 0, addr, *sat as i128, block.index); // a claim mints new money: it matures like a coinbase
        }
        // payouts of the native asset modules (sale proceeds, refunds, ...): conserving, they never create supply
        for (key, addr, sat, lock) in &out.payouts {
            self.state.utxo.add_locked(key, 0, addr, *sat, block.index, *lock);
        }

        // Validator pool / uptime epochs (same order as Python; `tip` = height BEFORE this block)
        for tx in txs {
            if tx.tx_type == ATTEST_TYPE {
                self.state.attest_book.entry(tx.nonce).or_default().insert(tx.sender.clone());
                reg.epoch_attest(&self.p, &tx.sender, tx.nonce);
            }
        }
        let window = self.p.attest_window as i128;
        let stale: Vec<i128> = self.state.attest_book.keys().copied().filter(|h| *h < block.index - window).collect();
        for h in stale {
            self.state.attest_book.remove(&h);
        }
        if pool_applies {
            // protocol fees of the asset modules join the validator pool of this block (burned if no validator is active)
            reg.epoch_block(&self.p, block.index, rewards::validator_pool_amount(&self.p, idx_u) as i128 + out.pool_fees);
            reg.yuma_check(&self.p, total_q, tip);
        }
        let pools = assets::spool::pool_snapshot(&self.state.assets);
        let pool_low = assets::spool::take_low(&mut self.state.assets, block.index, self.p.epoch_blocks as i128);
        reg.epoch_boundary(&self.p, block.index, &pools, pool_low); // epoch-start balances (and pools), before the epoch is settled
        assets::spool::mark_waiting(&mut self.state.assets, block.index, self.p.epoch_blocks as i128);
        let due = Registry::epoch_due(&self.p, block.index);
        if let Some(due) = due {
            reg.settle_epoch(&self.p, due);
            // the pools' part of the epoch streams into their prices
            for (v, amt) in reg.take_pool_rewards() {
                assets::spool::stream_add(&mut self.state.assets, &v, amt, self.p.epoch_blocks as i128);
            }
        }
        if self.v16(block.index) {
            reg.epoch_return(&self.p, block.index, assets::spool::return_orphans(&mut self.state.assets));
            if due.is_some() {
                // waiting deposits join now; what they did not need comes back
                let live: BTreeSet<String> = reg.validators.iter().filter(|(_, v)| !v.exited && v.active).map(|(a, _)| a.clone()).collect();
                let boundary = block.index - self.p.attest_window as i128;
                for (i, (addr, sat)) in assets::spool::activate_deposits(&mut self.state.assets, boundary, &live).into_iter().enumerate() {
                    self.state.utxo.add_locked(&assets::spool::refund_key(block.index, i), 0, &addr, sat, block.index, 0);
                }
            }
        }
        assets::spool::block_hook(&mut self.state.assets); // every pool releases its share of the stream for this block
        reg.process_unbonding(tip);
        self.state.registry = reg;

        // v5 governance: tallies, miner signalling and switches are decided by the chain itself (block index, not tip height)
        if !gov.proposals.is_empty() {
            let reg = &self.state.registry;
            let active = reg.get_active(&self.p, block.index).count();
            let memo = txs.first().map_or("", |t| t.memo.as_str());
            let mut refunds = Vec::new();
            gov.block_hook(&self.p, block.index, memo, active, &|| reg.bonded_snapshot(), &mut refunds);
            for (addr, sat) in refunds {
                *self.state.registry.staker_rewards.entry(addr).or_insert(0) += sat;
            }
        }
        self.state.governance = gov;

        self.remember(txs.iter().map(|t| t.tx_hash()).collect());
        self.ctx.advance(&self.p, idx, block.timestamp, block.hash.clone());
        self.recent.push_back((block.index, block.hash.clone()));
        if block.index >= 1 {
            self.recent_miners.push(block.miner.clone());
            if self.recent_miners.len() > assets::NAME_FEE_WINDOW {
                self.recent_miners.remove(0);
            }
        }
        while self.recent.len() > self.p.attest_window as usize + 1 {
            self.recent.pop_front();
        }
        self.recent_txs.push_back((block.index, block.hash.clone(), Self::user_tx_keys(block)));
        while self.recent_txs.len() > self.p.max_reorg_depth as usize + 1 {
            self.recent_txs.pop_front();
        }
        self.state.tip_height = idx;
        self.state.tip_hash = block.hash.clone();
        self.state.difficulty = self.ctx.difficulty;
        self.state.anchor_time = self.ctx.anchor_time;
        if idx == 1 {
            self.state.block1_ts = Some(block.timestamp);
        }
        self.record_lock_weights(idx as i128);
        Ok(())
    }

    /// `Blockchain.lock_weights` at height `h` (the tip): capped weights of the active, unslashed validators with stake.
    pub(crate) fn lock_weights_now(&self, h: i128) -> BTreeMap<String, u128> {
        if h < self.p.validator_phase_start as i128 {
            return BTreeMap::new();
        }
        let w: BTreeMap<String, u128> = self
            .state
            .registry
            .get_active(&self.p, h)
            .filter(|v| v.slash_count == 0 && v.stake > 0)
            .map(|v| (v.address.clone(), (100 + v.nft_boost as u128) * v.stake as u128))
            .collect();
        if w.len() < self.p.chainlock_min_validators {
            return BTreeMap::new();
        }
        // `Blockchain._lock_cap`: 30 % (rules v17), or 1/3 before it and with three validators
        let v17 = h >= self.p.rules_v17_height.min(i64::MAX as u64) as i128 && w.len() >= 4;
        let (num, den) = if v17 { (3, 10) } else { (1, 3) };
        crate::fork::cap_lock_weights(&w, num, den)
    }

    /// `Blockchain._record_lock_weights`
    fn record_lock_weights(&mut self, h: i128) {
        let ws = self.lock_weights_now(h);
        while self.lockw_hist.last().map_or(false, |e| e.0 >= h) {
            self.lockw_hist.pop();
        }
        if self.lockw_hist.last().map_or(true, |e| e.1 != ws) {
            self.lockw_hist.push((h, ws));
        }
        let keep = 2 * self.p.max_reorg_depth as i128;
        let base = self.lockw_hist.iter().filter(|e| e.0 <= h - keep).count();
        if base > 1 {
            self.lockw_hist.drain(..base - 1);
        }
    }

    /// `Blockchain.lock_weights_at`: the lock weights right after block `height`, or None if not known here.
    pub fn lock_weights_at(&self, height: i128) -> Option<BTreeMap<String, u128>> {
        if height < self.lockw_from || height > self.state.tip_height as i128 || self.lockw_hist.first().map_or(true, |e| e.0 > height) {
            return None;
        }
        self.lockw_hist.iter().take_while(|e| e.0 <= height).last().map(|e| e.1.clone())
    }

    pub fn state_view(&self) -> Json {
        self.state.view()
    }
}
