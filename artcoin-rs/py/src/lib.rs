//! Python bindings for the ArtCoin Rust core (`import artcoin_core`).
//!
//! Thin wrappers only: every rule lives in artcoin-consensus / artcoin-crypto. The
//! parity tests (test_rust_parity.py) call these and the Python reference with the
//! same inputs and demand identical outputs.

use artcoin_consensus::{
    block_check, difficulty, models, params::Params, poaw, registry_math, rewards, utxo,
};
use artcoin_crypto as crypto;
use num_bigint::BigUint;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use std::collections::{BTreeMap, BTreeSet};

fn params(block_time: i64, halflife: i64, stall_threshold: i64, stall_step: i64, min_bits: u32) -> Params {
    Params {
        block_time,
        asert_halflife: halflife,
        stall_threshold,
        stall_step,
        min_difficulty_bits: min_bits,
        ..Params::mainnet()
    }
}

// ---------------------------------------------------------------- crypto
#[pyfunction]
fn sha256_hex(data: &[u8]) -> String {
    crypto::sha256_hex(data)
}

/// `bytes.fromhex` as CPython does it; None where Python raises.
#[pyfunction]
fn py_fromhex(s: &str) -> Option<Vec<u8>> {
    crypto::pyhex::from_hex(s)
}

#[pyfunction]
fn derive_address(pubkey_hex: &str) -> Option<String> {
    crypto::derive_address(pubkey_hex)
}

#[pyfunction]
fn is_valid_address(addr: &str) -> bool {
    crypto::is_valid_address(addr)
}

/// `rescue.commitment(entropy, account)`; None where Python raises.
#[pyfunction]
fn rescue_commitment(entropy: &[u8], account: u32) -> Option<Vec<u8>> {
    crypto::rescue::commitment(entropy, account).map(|c| c.to_vec())
}

/// `rescue.verify(public_key, message, signature)`.
#[pyfunction]
fn rescue_verify(public_key: &[u8], message: &[u8], signature: &[u8]) -> bool {
    crypto::rescue::verify(public_key, message, signature)
}

/// (ok, message) exactly like security.verify_signature.
#[pyfunction]
fn verify_signature(public_key_hex: &str, signature_hex: &str, message: &str) -> (bool, String) {
    match crypto::verify_signature(public_key_hex, signature_hex, message) {
        Ok(()) => (true, "ok".to_string()),
        Err(e) => (false, e.message().to_string()),
    }
}

/// (ok, kind, detail) exactly like `sigscheme.verify_sender`: kind is ok / format / mismatch / scheme / sig.
#[pyfunction]
fn verify_sender(sender: &str, public_key_hex: &str, signature_hex: &str, message: &str) -> (bool, String, String) {
    use crypto::SenderError;
    match crypto::verify_sender(sender, public_key_hex, signature_hex, message) {
        Ok(()) => (true, "ok".into(), String::new()),
        Err(SenderError::BadKeyFormat) => (false, "format".into(), String::new()),
        Err(SenderError::AddressMismatch) => (false, "mismatch".into(), String::new()),
        Err(SenderError::SchemeInactive) => (false, "scheme".into(), crypto::SCHEME_INACTIVE_MSG.to_string()),
        Err(SenderError::Sig(e)) => (false, "sig".into(), e.message().to_string()),
    }
}

// ---------------------------------------------------------------- models
#[allow(clippy::too_many_arguments)]
fn mk_tx(
    sender: String, recipient: String, amount: i128, fee: i128, nonce: i128, timestamp: i128,
    tx_type: String, memo: String, chain_id: String,
) -> models::Transaction {
    models::Transaction { sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id, ..Default::default() }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn tx_signing_payload(
    sender: String, recipient: String, amount: i128, fee: i128, nonce: i128, timestamp: i128,
    tx_type: String, memo: String, chain_id: String,
) -> String {
    mk_tx(sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id).signing_payload()
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn tx_hash(
    sender: String, recipient: String, amount: i128, fee: i128, nonce: i128, timestamp: i128,
    tx_type: String, memo: String, chain_id: String,
) -> String {
    mk_tx(sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id).tx_hash()
}

#[pyfunction]
fn block_hash(
    index: i128, previous_hash: String, merkle_root: String, timestamp: i128, nonce: i128,
    miner: String, difficulty: i128,
) -> String {
    models::Block { index, previous_hash, merkle_root, timestamp, nonce, miner, difficulty, ..Default::default() }
        .compute_hash()
}

#[pyfunction]
fn merkle_root(hashes: Vec<String>) -> String {
    models::merkle_root(&hashes)
}

/// Fee-size estimate: (memo, signature, public_key) -> size_bytes.
#[pyfunction]
fn tx_size_bytes(memo: String, signature: String, public_key: String) -> u128 {
    models::Transaction { memo, signature, public_key, ..Default::default() }.size_bytes()
}

// ----------------------------------------------------------------- poaw
#[pyfunction]
fn aesthetic_score_q(block_hash: &str) -> PyResult<(u64, u64, u64, u64, u64)> {
    poaw::aesthetic_score_q(block_hash).ok_or_else(|| PyValueError::new_err("hash is not hex"))
}

#[pyfunction]
fn nft_rarity_q(total: u64, era: u64) -> (String, u64) {
    let (r, b) = poaw::nft_rarity_q(total, era);
    (r.to_string(), b)
}

// ----------------------------------------------------------- difficulty
#[pyfunction]
fn target_to_compact(target: BigUint) -> u64 {
    difficulty::target_to_compact(&target)
}

#[pyfunction]
fn compact_to_target(compact: u64) -> BigUint {
    difficulty::compact_to_target(compact)
}

#[pyfunction]
fn scale_target(target: BigUint, exponent_q16: i128, max_target: BigUint) -> BigUint {
    difficulty::scale_target(&target, exponent_q16, &max_target)
}

#[pyfunction]
fn bits_to_target(bits: u32) -> BigUint {
    difficulty::bits_to_target(bits, &Params::mainnet())
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn asert_target(
    anchor_target: BigUint, anchor_time: i128, prev_height: i128, prev_time: i128,
    block_time: i64, halflife: i64, min_bits: u32,
) -> BigUint {
    let p = params(block_time, halflife, 7200, 1800, min_bits);
    difficulty::asert_target(&p, &anchor_target, anchor_time, prev_height, prev_time)
}

#[pyfunction]
fn stall_eased_target(
    base_target: BigUint, gap_seconds: i128, stall_threshold: i64, stall_step: i64, min_bits: u32,
) -> BigUint {
    let p = params(600, 43_200, stall_threshold, stall_step, min_bits);
    difficulty::stall_eased_target(&p, &base_target, gap_seconds)
}

#[pyfunction]
fn block_work(compact: u64) -> BigUint {
    difficulty::block_work(compact)
}

#[pyfunction]
fn meets_difficulty(block_hash: &str, difficulty: i128) -> bool {
    difficulty::meets_difficulty(block_hash, difficulty)
}

#[pyfunction]
fn validate_timestamp(block_ts: i128, prev_ts: i128, last: Vec<i128>, now_secs: i128, drift: i128) -> (bool, String) {
    match block_check::validate_timestamp(block_ts, prev_ts, &last, now_secs, drift) {
        Ok(()) => (true, "ok".into()),
        Err(e) => (false, format!("{:?}", e)),
    }
}

// -------------------------------------------------------------- rewards
fn rp(block_reward: u64, halving: u64, share_bps: u64) -> Params {
    Params { block_reward, halving_interval: halving, validator_share_bps: share_bps, ..Params::mainnet() }
}

#[pyfunction]
fn block_reward(idx: u64, base_reward: u64, halving: u64) -> u64 {
    rewards::block_reward(&rp(base_reward, halving, 5000), idx)
}

#[pyfunction]
fn validator_pool_amount(idx: u64, base_reward: u64, halving: u64, share_bps: u64) -> u64 {
    rewards::validator_pool_amount(&rp(base_reward, halving, share_bps), idx)
}

#[pyfunction]
fn nft_should_mint(block_index: u64, era: u64, halving: u64) -> bool {
    rewards::nft_should_mint(&rp(0, halving, 5000), block_index, era)
}

// ------------------------------------------------------------- registry
type ValTuple = (u64, u64, u64, i64, u64, u64); // stake, boost, ema, rep_pm, commission_bps, earned

#[pyfunction]
fn validator_weight(nft_boost: u64, ema_bond_sat: u64, reputation_pm: i64) -> PyResult<u128> {
    registry_math::ValidatorRec { stake_sat: 0, nft_boost, ema_bond_sat, reputation_pm, commission_bps: 0, total_earned_sat: 0 }
        .weight()
        .map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
#[pyo3(signature = (pool_sat, weights, total_w, validators, delegations, staker_rewards, only=None))]
#[allow(clippy::type_complexity)]
fn pay_int(
    pool_sat: u64,
    weights: BTreeMap<String, u128>,
    total_w: u128,
    validators: BTreeMap<String, ValTuple>,
    delegations: BTreeMap<String, BTreeMap<String, u64>>,
    staker_rewards: BTreeMap<String, u64>,
    only: Option<Vec<String>>,
) -> PyResult<(u128, BTreeMap<String, ValTuple>, BTreeMap<String, u64>)> {
    let mut vs: BTreeMap<String, registry_math::ValidatorRec> = validators
        .into_iter()
        .map(|(k, t)| {
            (k, registry_math::ValidatorRec {
                stake_sat: t.0, nft_boost: t.1, ema_bond_sat: t.2,
                reputation_pm: t.3, commission_bps: t.4, total_earned_sat: t.5,
            })
        })
        .collect();
    let only_set: Option<BTreeSet<String>> = only.map(|v| v.into_iter().collect());
    let mut rewards = staker_rewards;
    let paid = registry_math::pay_int(pool_sat, &weights, total_w, only_set.as_ref(), &mut vs, &delegations, &mut rewards)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let out = vs
        .into_iter()
        .map(|(k, v)| (k, (v.stake_sat, v.nft_boost, v.ema_bond_sat, v.reputation_pm, v.commission_bps, v.total_earned_sat)))
        .collect();
    Ok((paid, out, rewards))
}

#[pyfunction]
fn stake_room(stakes: Vec<u64>, this_stake: u64, cap_bps: u64, min_validators: usize) -> Option<i128> {
    registry_math::stake_room(&stakes, this_stake, cap_bps, min_validators)
}

#[pyfunction]
fn yuma_ema(ema_bond_sat: u64, stake_sat: u64, score_q: u64) -> PyResult<u64> {
    registry_math::yuma_ema(ema_bond_sat, stake_sat, score_q).map_err(|e| PyValueError::new_err(e.to_string()))
}

#[pyfunction]
fn epoch_attest_needed(heights: u64, uptime_bps: u64) -> u64 {
    registry_math::epoch_attest_needed(heights, uptime_bps)
}

// ----------------------------------------------------------------- utxo
type TxTuple = (String, String, i128, i128, i128, i128, String, String, String, String, String);

#[pyclass]
struct UtxoSet {
    inner: utxo::UtxoSet,
}

#[pymethods]
impl UtxoSet {
    #[new]
    fn new() -> Self {
        UtxoSet { inner: utxo::UtxoSet::new() }
    }

    fn add(&mut self, tx_hash: &str, out_idx: i128, owner: &str, amount: i128, block_idx: i128) {
        self.inner.add(tx_hash, out_idx, owner, amount, block_idx);
    }

    /// txs: (sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, signature, public_key, chain_id)
    fn process_block(&mut self, index: i128, txs: Vec<TxTuple>) {
        let transactions = txs
            .into_iter()
            .map(|t| models::Transaction {
                sender: t.0, recipient: t.1, amount: t.2, fee: t.3, nonce: t.4, timestamp: t.5,
                tx_type: t.6, memo: t.7, signature: t.8, public_key: t.9, chain_id: t.10,
            })
            .collect();
        self.inner.process_block(&models::Block { index, transactions, ..Default::default() });
    }

    fn balance(&self, address: &str) -> i128 {
        self.inner.get_balance(address)
    }

    /// COINBASE_MATURITY (default 1 = spendable in the next block)
    fn set_maturity(&mut self, maturity: i128) {
        self.inner.set_maturity(maturity);
    }

    /// UNSHIELD_DELAY (default 1 = spendable in the next block)
    fn set_unshield_delay(&mut self, delay: i128) {
        self.inner.set_unshield_delay(delay);
    }

    fn add_mint(&mut self, tx_hash: &str, out_idx: i128, owner: &str, amount: i128, block_idx: i128) {
        self.inner.add_mint(tx_hash, out_idx, owner, amount, block_idx);
    }

    fn immature(&self, address: &str, at_block: i128) -> i128 {
        self.inner.immature(address, at_block)
    }

    fn spendable(&self, address: &str, at_block: i128) -> i128 {
        self.inner.get_spendable(address, at_block)
    }

    fn total_supply(&self) -> i128 {
        self.inner.total_supply()
    }

    fn unspent_sorted(&self) -> Vec<(String, i128, String, i128, i128)> {
        self.inner.unspent_sorted()
    }

    /// Rows exactly as `state_view()["utxo"]` shows them: five elements, plus a sixth (1) for a minted output.
    fn unspent_in_order(&self, py: Python<'_>) -> PyResult<Vec<PyObject>> {
        use pyo3::types::PyList;
        self.inner
            .unspent_marked_in_order()
            .into_iter()
            .map(|(h, i, o, a, b, m)| {
                let mut row: Vec<PyObject> = vec![h.into_py(py), i.into_py(py), o.into_py(py), a.into_py(py), b.into_py(py)];
                if m != 0 {
                    row.push((m as i128).into_py(py));
                }
                Ok(PyList::new_bound(py, row).into_py(py))
            })
            .collect()
    }
}

// ------------------------------------------------------- header checker
type BlockTuple = (i128, String, i128, i128, String, i128, String, String, Vec<TxTuple>);

/// Chain-tip context + the header rules. Python feeds it blocks in order.
#[pyclass]
struct HeaderChecker {
    p: Params,
    ctx: block_check::TipContext,
}

#[pymethods]
impl HeaderChecker {
    #[new]
    #[pyo3(signature = (block_time, halflife, stall_threshold, stall_step, min_bits, max_drift, anchor_target, genesis_ts, genesis_hash, initial_difficulty, launch_timestamp = 0))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        block_time: i64, halflife: i64, stall_threshold: i64, stall_step: i64, min_bits: u32,
        max_drift: i64, anchor_target: BigUint, genesis_ts: i128, genesis_hash: String,
        initial_difficulty: u64, launch_timestamp: u64,
    ) -> Self {
        let mut p = params(block_time, halflife, stall_threshold, stall_step, min_bits);
        p.max_future_drift = max_drift;
        p.launch_timestamp = launch_timestamp;           // 0 = no launch-time floor (synthetic test chains)
        HeaderChecker {
            p,
            ctx: block_check::TipContext {
                chain_len: 1,
                tip_hash: genesis_hash,
                tip_timestamp: genesis_ts,
                last_timestamps: vec![genesis_ts],
                difficulty: initial_difficulty,
                anchor_target,
                anchor_time: None,
                trust_claimed_difficulty: false,
            },
        }
    }

    /// None if the header is acceptable, else the error name.
    fn check(&self, block: BlockTuple, expected_reward: u64, now_secs: i128) -> Option<String> {
        let b = to_block(block);
        match block_check::check_header(&self.p, &self.ctx, &b, expected_reward, now_secs) {
            Ok(()) => None,
            Err(e) => Some(format!("{:?}", e)),
        }
    }

    fn required_difficulty(&self, block_ts: i128) -> u64 {
        self.ctx.required_difficulty(&self.p, block_ts)
    }

    /// The block was appended to the chain: advance tip + ASERT.
    fn accept(&mut self, index: u64, ts: i128, hash: String) {
        let p = self.p.clone();
        self.ctx.advance(&p, index, ts, hash);
    }

    fn difficulty(&self) -> u64 {
        self.ctx.difficulty
    }

    fn anchor_time(&self) -> Option<i128> {
        self.ctx.anchor_time
    }
}

fn to_block(t: BlockTuple) -> models::Block {
    let transactions = t
        .8
        .into_iter()
        .map(|x| models::Transaction {
            sender: x.0, recipient: x.1, amount: x.2, fee: x.3, nonce: x.4, timestamp: x.5,
            tx_type: x.6, memo: x.7, signature: x.8, public_key: x.9, chain_id: x.10,
        })
        .collect();
    models::Block {
        index: t.0, previous_hash: t.1, timestamp: t.2, nonce: t.3, miner: t.4, difficulty: t.5,
        merkle_root: t.6, hash: t.7, transactions,
    }
}

// ---------------------------------------------------------------- names
/// Cleaned name, or None when the rules reject it.
#[pyfunction]
fn validate_name(raw: &str) -> Option<String> {
    artcoin_consensus::names::validate_name(raw).ok()
}

#[pyfunction]
fn name_key(clean: &str) -> String {
    artcoin_consensus::names::name_key(clean)
}

#[pyfunction]
fn py_isspace(c: char) -> bool {
    artcoin_consensus::names::is_py_space(c)
}

// ---------------------------------------------------------------- mining
fn target_arg(target: Option<BigUint>) -> Option<[u8; 32]> {
    target.map(|t| {
        let bytes = t.to_bytes_be();
        if bytes.len() > 32 {
            [0xffu8; 32]
        } else {
            let mut out = [0u8; 32];
            out[32 - bytes.len()..].copy_from_slice(&bytes);
            out
        }
    })
}

/// `fastpow.search_range`: first (nonce, hash_hex) of range(start, stop, step) with int(hash) <= target (None = any).
#[pyfunction]
#[pyo3(signature = (prefix, suffix, target, start, stop, step=1))]
fn search_range(
    py: Python<'_>, prefix: &[u8], suffix: &[u8], target: Option<BigUint>, start: u64, stop: u64, step: u64,
) -> Option<(u64, String)> {
    let t = target_arg(target);
    py.allow_threads(|| artcoin_consensus::mining::search_range(prefix, suffix, &t, start, stop, step.max(1)))
}

/// The LOWEST nonce in [start, stop) meeting the target, found by `threads` workers (same answer as search_range).
#[pyfunction]
#[pyo3(signature = (prefix, suffix, target, start, stop, threads))]
fn search_parallel(
    py: Python<'_>, prefix: &[u8], suffix: &[u8], target: Option<BigUint>, start: u64, stop: u64, threads: usize,
) -> Option<(u64, String)> {
    let t = target_arg(target);
    py.allow_threads(|| artcoin_consensus::mining::search_parallel(prefix, suffix, &t, start, stop, threads))
}

#[pyfunction]
fn header_parts<'py>(
    py: Python<'py>, index: i128, previous_hash: String, merkle_root: String, timestamp: i128, miner: String, difficulty: i128,
) -> (Bound<'py, pyo3::types::PyBytes>, Bound<'py, pyo3::types::PyBytes>) {
    let b = models::Block { index, previous_hash, merkle_root, timestamp, miner, difficulty, ..Default::default() };
    let (p, s) = artcoin_consensus::mining::header_parts(&b);
    (pyo3::types::PyBytes::new_bound(py, &p), pyo3::types::PyBytes::new_bound(py, &s))
}

// ----------------------------------------------------------------- pyjson
/// Shape signature of `json.loads(text)`; None where Python raises (or the documented differences apply).
#[pyfunction]
fn pyjson_signature(text: &str) -> Option<String> {
    artcoin_consensus::pyjson::loads(text).map(|v| artcoin_consensus::pyjson::signature(&v))
}

// ------------------------------------------------------------------ chain
/// The Rust chain (stage A: coinbase + transfers + NFT mint). Validator actions are rejected.
#[pyclass]
struct Chain {
    inner: artcoin_consensus::chain::Chain,
}

#[pymethods]
impl Chain {
    /// params: dict with the constants (see tools/gen_golden_chain.py::params)
    #[new]
    fn new(params: BTreeMap<String, i128>, testnet: bool) -> PyResult<Self> {
        let p = Params::from_lookup(&|k| params.get(k).copied()).map_err(PyValueError::new_err)?;
        Ok(Chain { inner: artcoin_consensus::chain::Chain::new(p, testnet) })
    }

    fn chain_id(&self) -> String {
        self.inner.chain_id().to_string()
    }

    fn height(&self) -> u64 {
        self.inner.height()
    }

    fn balance(&self, address: &str) -> i128 {
        self.inner.balance(address)
    }

    /// None = accepted; otherwise the rejection reason.
    fn submit_block(&mut self, block: BlockTuple, block_bytes: usize, now_secs: i128) -> Option<String> {
        match self.inner.submit_block(&to_block(block), block_bytes, now_secs) {
            Ok(()) => None,
            Err(e) => Some(format!("{:?}", e)),
        }
    }

    fn state_hash(&self) -> String {
        self.inner.state_hash()
    }

    /// Canonical JSON of the state (identical to canonical_json(state_view(bc)) in Python).
    fn state_json(&self) -> String {
        self.inner.state_view().canonical()
    }
}

/// The Rust fork-choice chain (extend / cache / reorg).
#[pyclass]
struct ForkChain {
    inner: artcoin_consensus::fork::ForkChain,
}

#[pymethods]
impl ForkChain {
    #[new]
    fn new(params: BTreeMap<String, i128>, testnet: bool) -> PyResult<Self> {
        let p = Params::from_lookup(&|k| params.get(k).copied()).map_err(PyValueError::new_err)?;
        Ok(ForkChain { inner: artcoin_consensus::fork::ForkChain::new(p, testnet) })
    }

    /// "extended" | "reorg" | "orphan" | "rejected"
    fn submit_block(&mut self, block: BlockTuple, block_bytes: usize, now_secs: i128) -> String {
        use artcoin_consensus::fork::Outcome;
        match self.inner.submit_block(&to_block(block), block_bytes, now_secs) {
            Ok(Outcome::Extended) => "extended",
            Ok(Outcome::Reorg { .. }) => "reorg",
            Ok(Outcome::Orphan) => "orphan",
            Err(_) => "rejected",
        }
        .to_string()
    }

    fn height(&self) -> u64 {
        self.inner.height()
    }
    fn tip_hash(&self) -> String {
        self.inner.tip_hash().to_string()
    }
    fn state_hash(&self) -> String {
        self.inner.state_hash()
    }
    fn side_len(&self) -> usize {
        self.inner.side_len()
    }
    fn orphan_len(&self) -> usize {
        self.inner.orphan_len()
    }
}

/// Open (or create) a SQLite chain database with the Rust node code: snapshot if it is trustworthy, otherwise a
/// full re-validation of every stored block. Works on databases written by the Python node.
/// Returns (height, tip_hash, state_hash, replayed_blocks, snapshot_height_or_-1, snapshot_rejection_reason).
#[pyfunction]
fn open_chain(
    path: &str,
    params: BTreeMap<String, i128>,
    testnet: bool,
    snapshot_every: u64,
    now_secs: i128,
) -> PyResult<(u64, String, String, u64, i128, String)> {
    let p = Params::from_lookup(&|k| params.get(k).copied()).map_err(PyValueError::new_err)?;
    let pc = artcoin_store::PersistentChain::open(path, p, testnet, snapshot_every, now_secs)
        .map_err(|e| PyValueError::new_err(e.to_string()))?;
    let r = pc.report.clone();
    Ok((
        pc.height(),
        pc.fork().tip_hash().to_string(),
        pc.state_hash(),
        r.replayed,
        r.from_snapshot.unwrap_or(-1),
        r.snapshot_rejected.unwrap_or_default(),
    ))
}

#[pymodule]
fn artcoin_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_function(wrap_pyfunction!(sha256_hex, m)?)?;
    m.add_function(wrap_pyfunction!(py_fromhex, m)?)?;
    m.add_function(wrap_pyfunction!(derive_address, m)?)?;
    m.add_function(wrap_pyfunction!(rescue_commitment, m)?)?;
    m.add_function(wrap_pyfunction!(rescue_verify, m)?)?;
    m.add_function(wrap_pyfunction!(is_valid_address, m)?)?;
    m.add_function(wrap_pyfunction!(verify_signature, m)?)?;
    m.add_function(wrap_pyfunction!(verify_sender, m)?)?;
    m.add_function(wrap_pyfunction!(tx_signing_payload, m)?)?;
    m.add_function(wrap_pyfunction!(tx_hash, m)?)?;
    m.add_function(wrap_pyfunction!(block_hash, m)?)?;
    m.add_function(wrap_pyfunction!(merkle_root, m)?)?;
    m.add_function(wrap_pyfunction!(tx_size_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(aesthetic_score_q, m)?)?;
    m.add_function(wrap_pyfunction!(nft_rarity_q, m)?)?;
    m.add_function(wrap_pyfunction!(target_to_compact, m)?)?;
    m.add_function(wrap_pyfunction!(compact_to_target, m)?)?;
    m.add_function(wrap_pyfunction!(scale_target, m)?)?;
    m.add_function(wrap_pyfunction!(bits_to_target, m)?)?;
    m.add_function(wrap_pyfunction!(asert_target, m)?)?;
    m.add_function(wrap_pyfunction!(stall_eased_target, m)?)?;
    m.add_function(wrap_pyfunction!(block_work, m)?)?;
    m.add_function(wrap_pyfunction!(meets_difficulty, m)?)?;
    m.add_function(wrap_pyfunction!(validate_timestamp, m)?)?;
    m.add_function(wrap_pyfunction!(block_reward, m)?)?;
    m.add_function(wrap_pyfunction!(validator_pool_amount, m)?)?;
    m.add_function(wrap_pyfunction!(nft_should_mint, m)?)?;
    m.add_function(wrap_pyfunction!(validator_weight, m)?)?;
    m.add_function(wrap_pyfunction!(pay_int, m)?)?;
    m.add_function(wrap_pyfunction!(stake_room, m)?)?;
    m.add_function(wrap_pyfunction!(yuma_ema, m)?)?;
    m.add_function(wrap_pyfunction!(epoch_attest_needed, m)?)?;
    m.add_class::<UtxoSet>()?;
    m.add_class::<HeaderChecker>()?;
    m.add_function(wrap_pyfunction!(pyjson_signature, m)?)?;
    m.add_function(wrap_pyfunction!(search_range, m)?)?;
    m.add_function(wrap_pyfunction!(search_parallel, m)?)?;
    m.add_function(wrap_pyfunction!(header_parts, m)?)?;
    m.add_function(wrap_pyfunction!(validate_name, m)?)?;
    m.add_function(wrap_pyfunction!(name_key, m)?)?;
    m.add_function(wrap_pyfunction!(py_isspace, m)?)?;
    m.add_class::<Chain>()?;
    m.add_class::<ForkChain>()?;
    m.add_function(wrap_pyfunction!(open_chain, m)?)?;
    Ok(())
}
