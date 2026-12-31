//! `ChainPort` over the persistent Rust chain + the mempool / attestation pool: what the protocol engine sees of `Blockchain`.
use artcoin_consensus::chain::{Mempool, PoolConfig};
use artcoin_consensus::codec::{block_from_json, block_to_json};
use artcoin_consensus::fork::Outcome;
use artcoin_consensus::models::{Block, Transaction};
use artcoin_net::proto::ChainPort;
use artcoin_store::PersistentChain;
use serde_json::{json, Value};

pub struct RustChain {
    pub pc: PersistentChain,
    pub pool: Mempool,
}

fn now_secs() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

/// `Transaction.from_dict`: a missing field takes its default, a field of the wrong type is malformed.
pub fn tx_from_value(v: &Value) -> Option<Transaction> {
    let o = v.as_object()?;
    let st = |k: &str| -> Option<String> { match o.get(k) { None => Some(String::new()), Some(Value::String(s)) => Some(s.clone()), _ => None } };
    let int = |k: &str, d: i128| -> Option<i128> { match o.get(k) { None => Some(d), Some(x) => x.as_i64().map(|n| n as i128) } };
    Some(Transaction {
        sender: st("sender")?,
        recipient: st("recipient")?,
        amount: int("amount", 0)?,
        fee: int("fee", 0)?,
        nonce: int("nonce", 0)?,
        timestamp: int("timestamp", now_secs() as i128)?,
        tx_type: match o.get("tx_type") { None => "transfer".to_string(), Some(Value::String(s)) => s.clone(), _ => return None },
        memo: st("memo")?,
        signature: st("signature")?,
        public_key: st("public_key")?,
        chain_id: st("chain_id")?,
    })
}

pub fn tx_to_value(t: &Transaction) -> Value {
    json!({ "sender": t.sender, "recipient": t.recipient, "amount": t.amount as i64, "fee": t.fee as i64, "nonce": t.nonce as i64,
            "timestamp": t.timestamp as i64, "tx_type": t.tx_type, "memo": t.memo, "signature": t.signature,
            "public_key": t.public_key, "chain_id": t.chain_id })
}

impl RustChain {
    pub fn new(pc: PersistentChain) -> RustChain {
        RustChain { pc, pool: Mempool::new(PoolConfig::default()) }
    }

    /// Apply a block and keep the pool in step: an extension drops what the block confirmed, a reorg puts the transactions of
    /// the disconnected blocks back. Returns the outcome.
    pub fn apply_block(&mut self, b: &Block, bytes: usize) -> Result<Outcome, String> {
        let t = now_secs();
        let extends = self.pc.fork().tip_hash() == b.previous_hash;
        // a reorg needs the old tail: keep a copy only when the block does not simply extend the tip
        let tail: Vec<Block> = if extends { Vec::new() } else { let m = self.pc.fork().main_blocks(); m[m.len().saturating_sub(1000)..].to_vec() };
        let base = self.pc.fork().main_blocks().len().saturating_sub(1000);
        let outcome = self.pc.submit_block(b, bytes, t as i128).map_err(|e| format!("{e:?}"))?;
        let RustChain { pc, pool } = self;
        let chain = pc.fork().chain();
        match &outcome {
            Outcome::Extended => pool.on_block(chain, b, t),
            Outcome::Reorg { fork_at, .. } => {
                let from = fork_at.saturating_sub(base).min(tail.len());
                pool.drop_confirmed(chain);
                for t in b.transactions.iter().filter(|t| t.tx_type == "attestation") {
                    pool.attest.remove(&(t.nonce, t.sender.clone()));
                }
                pool.readd(chain, &tail[from..], t);
            }
            Outcome::Orphan => {}
        }
        let pooled: Vec<(i128, String)> = pool.attest.keys().cloned().collect();
        pc.update_locks(&pooled);
        Ok(outcome)
    }
}

impl ChainPort for RustChain {
    fn chain_id(&self) -> String {
        self.pc.fork().chain().chain_id().to_string()
    }
    fn params_hash(&self) -> String {
        self.pc.fork().chain().params_hash().to_string()
    }
    fn len(&self) -> usize {
        self.pc.fork().main_blocks().len()
    }
    fn hash_at(&self, i: usize) -> String {
        self.pc.fork().main_blocks()[i].hash.clone()
    }
    fn dict_at(&self, i: usize) -> Value {
        serde_json::from_str(&block_to_json(&self.pc.fork().main_blocks()[i])).unwrap_or(Value::Null)
    }
    fn is_side_block(&self, hash: &str) -> bool {
        self.pc.fork().has_side_block(hash)
    }
    fn parse_block(&self, v: &Value) -> Option<(i64, String)> {
        let b = block_from_json(&v.to_string()).ok()?;
        Some((b.index as i64, b.hash))
    }
    /// `Blockchain.submit_block`: `(true, _)` = the main chain advanced (extension or reorg); `(false, "Orphan block")` =
    /// kept off the main chain; any other `(false, _)` = invalid (the peer is penalised); `None` = crashed.
    fn submit_block(&mut self, raw: &Value) -> Option<(bool, String)> {
        let text = raw.to_string();
        let b = block_from_json(&text).ok()?;
        Some(match self.apply_block(&b, text.len()) {
            Ok(Outcome::Extended) | Ok(Outcome::Reorg { .. }) => (true, "accepted".into()),
            Ok(Outcome::Orphan) => (false, "Orphan block".into()),
            Err(e) => (false, format!("invalid block: {e}")),
        })
    }
    fn pending_tx_by_hash(&self, hash: &str) -> Option<Value> {
        self.pool.pending.iter().find(|t| t.tx_hash() == hash).map(tx_to_value)
    }
    fn parse_tx(&self, v: &Value) -> bool {
        tx_from_value(v).is_some()
    }
    fn add_transaction(&mut self, raw: &Value) -> Option<(bool, String)> {
        let tx = tx_from_value(raw)?;
        let RustChain { pc, pool } = self;
        Some(pool.add(pc.fork().chain(), tx, now_secs(), false))
    }
    fn add_attestation(&mut self, raw: &Value) -> Option<(bool, String)> {
        let tx = tx_from_value(raw)?;
        let RustChain { pc, pool } = self;
        let res = pool.add_attestation(pc.fork().chain(), tx);
        if res.0 {
            let pooled: Vec<(i128, String)> = pool.attest.keys().cloned().collect();
            pc.update_locks(&pooled); // a new attestation may complete a ChainLock
        }
        Some(res)
    }
    fn attestation_pool(&self) -> Vec<Value> {
        self.pool.attest.values().take(300).map(tx_to_value).collect()
    }
}
