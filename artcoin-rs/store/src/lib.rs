//! artcoin-store: SQLite persistence for the Rust chain.
//!
//! * The `blocks` / `meta` tables are the SAME as the Python node's (`artcoin/core/storage.py`), so a database
//!   written by the Python node can be opened here: its blocks are replayed and fully re-validated (its own
//!   float-based snapshot in `meta.chainstate` is ignored).
//! * The Rust snapshot is the canonical state text (`State::view().canonical()`) plus its hash, stored under
//!   `meta.rs_*` and protected by a schema marker. It is only trusted after the hash of the parsed state matches the
//!   stored hash and the stored blocks agree with it; anything else falls back to a full replay.
//! * The block list is the source of truth; a snapshot is just a shortcut.

use artcoin_consensus::chain::{BlockError, Chain};
use artcoin_consensus::codec::{block_from_json, block_to_json};
use artcoin_consensus::fork::{ForkChain, Outcome};
use artcoin_consensus::models::Block;
use artcoin_consensus::params::Params;
use artcoin_consensus::state::State;
use rusqlite::{params, Connection, OptionalExtension};
use std::collections::HashMap;

pub const SNAPSHOT_SCHEMA: &str = "artcoin-rs-state-v1";

#[derive(Debug)]
pub enum StoreError {
    Db(String),
    /// the database belongs to another chain (different genesis)
    WrongChain(String),
    /// a stored block does not validate when replayed
    CorruptBlock { height: i128, reason: String },
}

impl From<rusqlite::Error> for StoreError {
    fn from(e: rusqlite::Error) -> Self {
        StoreError::Db(e.to_string())
    }
}

impl std::fmt::Display for StoreError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            StoreError::Db(m) => write!(f, "database error: {m}"),
            StoreError::WrongChain(m) => write!(f, "wrong chain: {m}"),
            StoreError::CorruptBlock { height, reason } => write!(f, "stored block {height} is invalid: {reason}"),
        }
    }
}

impl std::error::Error for StoreError {}

#[derive(Debug)]
pub enum SubmitError {
    Block(BlockError),
    Store(StoreError),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Snapshot {
    pub height: i128,
    pub state_hash: String,
    pub state_json: String,
}

/// Low-level access to the database.
pub struct ChainStore {
    conn: Connection,
}

impl ChainStore {
    pub fn open(path: &str) -> Result<ChainStore, StoreError> {
        let conn = Connection::open(path)?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA synchronous=NORMAL;
             CREATE TABLE IF NOT EXISTS blocks (
                 height INTEGER PRIMARY KEY,
                 hash   TEXT UNIQUE NOT NULL,
                 data   TEXT NOT NULL
             );
             CREATE INDEX IF NOT EXISTS idx_blocks_hash ON blocks(hash);
             CREATE TABLE IF NOT EXISTS meta (
                 key   TEXT PRIMARY KEY,
                 value TEXT
             );",
        )?;
        Ok(ChainStore { conn })
    }

    pub fn top_height(&self) -> Result<Option<i128>, StoreError> {
        let v: Option<i64> = self.conn.query_row("SELECT MAX(height) FROM blocks", [], |r| r.get(0))?;
        Ok(v.map(|x| x as i128))
    }

    pub fn hash_at(&self, height: i128) -> Result<Option<String>, StoreError> {
        Ok(self.conn.query_row("SELECT hash FROM blocks WHERE height = ?1", params![height as i64], |r| r.get(0)).optional()?)
    }

    pub fn blocks_from(&self, height: i128) -> Result<Vec<(i128, String)>, StoreError> {
        let mut st = self.conn.prepare("SELECT height, data FROM blocks WHERE height >= ?1 ORDER BY height")?;
        let rows = st.query_map(params![height as i64], |r| Ok((r.get::<_, i64>(0)? as i128, r.get::<_, String>(1)?)))?;
        Ok(rows.collect::<Result<Vec<_>, _>>()?)
    }

    pub fn meta_get(&self, key: &str) -> Result<Option<String>, StoreError> {
        Ok(self.conn.query_row("SELECT value FROM meta WHERE key = ?1", params![key], |r| r.get(0)).optional()?)
    }

    pub fn meta_set(&self, key: &str, value: &str) -> Result<(), StoreError> {
        self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?1, ?2)", params![key, value])?;
        Ok(())
    }

    pub fn load_snapshot(&self) -> Result<Option<Snapshot>, StoreError> {
        if self.meta_get("rs_schema")?.as_deref() != Some(SNAPSHOT_SCHEMA) {
            return Ok(None);
        }
        let (j, h, hh) = (self.meta_get("rs_snapshot")?, self.meta_get("rs_snapshot_height")?, self.meta_get("rs_snapshot_hash")?);
        match (j, h.and_then(|x| x.parse::<i128>().ok()), hh) {
            (Some(state_json), Some(height), Some(state_hash)) => Ok(Some(Snapshot { height, state_hash, state_json })),
            _ => Ok(None),
        }
    }

    pub fn save_snapshot(&self, s: &Snapshot) -> Result<(), StoreError> {
        let tx = self.conn.unchecked_transaction()?;
        self.meta_set("rs_schema", SNAPSHOT_SCHEMA)?;
        self.meta_set("rs_snapshot", &s.state_json)?;
        self.meta_set("rs_snapshot_height", &s.height.to_string())?;
        self.meta_set("rs_snapshot_hash", &s.state_hash)?;
        tx.commit()?;
        Ok(())
    }

    pub fn clear_snapshot(&self) -> Result<(), StoreError> {
        self.conn.execute("DELETE FROM meta WHERE key IN ('rs_schema','rs_snapshot','rs_snapshot_height','rs_snapshot_hash')", [])?;
        Ok(())
    }

    /// Replace everything from `height` upwards by `blocks` (heights `height..`), atomically.
    pub fn rewrite_from(&self, height: i128, blocks: &[Block]) -> Result<(), StoreError> {
        let tx = self.conn.unchecked_transaction()?;
        self.conn.execute("DELETE FROM blocks WHERE height >= ?1", params![height as i64])?;
        {
            let mut ins = self.conn.prepare("INSERT INTO blocks (height, hash, data) VALUES (?1, ?2, ?3)")?;
            for b in blocks {
                ins.execute(params![b.index as i64, b.hash, block_to_json(b)])?;
            }
        }
        if let Some(s) = self.load_snapshot()? {
            if s.height >= height {
                self.clear_snapshot()?;
            }
        }
        tx.commit()?;
        Ok(())
    }

    /// Test / repair helper.
    pub fn raw(&self) -> &Connection {
        &self.conn
    }
}

#[derive(Debug, Default, Clone)]
pub struct LoadReport {
    /// height of the snapshot the chain was restored from, if any
    pub from_snapshot: Option<i128>,
    /// number of blocks that were validated again
    pub replayed: u64,
    /// why a stored snapshot was not used
    pub snapshot_rejected: Option<String>,
}

pub struct PersistentChain {
    fork: ForkChain,
    store: ChainStore,
    snapshot_every: u64,
    persisted_height: i128,
    pub report: LoadReport,
}

fn tx_hashes(blocks: &[Block]) -> Vec<String> {
    const KEEP: usize = 100_000;
    let all: Vec<String> = blocks.iter().flat_map(|b| b.transactions.iter().map(|t| t.tx_hash())).collect();
    all[all.len().saturating_sub(KEEP)..].to_vec()
}

impl PersistentChain {
    /// Open (or create) the database and bring the chain up to date. `now` is the clock used while re-validating
    /// stored blocks (Unix seconds).
    pub fn open(path: &str, p: Params, testnet: bool, snapshot_every: u64, now: i128) -> Result<PersistentChain, StoreError> {
        let store = ChainStore::open(path)?;
        let fresh = Chain::new(p.clone(), testnet);
        let genesis = fresh.genesis().clone();
        // The genesis block is the same on every network; the chain id (genesis prefix + "main"/"test") is not.
        let chain_id = fresh.chain_id().to_string();
        if let Some(stored) = store.meta_get("chain_id")? {
            if stored != chain_id {
                return Err(StoreError::WrongChain(format!("database holds chain {stored}, not {chain_id}")));
            }
        }
        match store.hash_at(0)? {
            Some(h) if h != genesis.hash => return Err(StoreError::WrongChain(format!("stored genesis {h} != {}", genesis.hash))),
            Some(_) => {}
            None => store.rewrite_from(0, std::slice::from_ref(&genesis))?,
        }
        let mut report = LoadReport::default();
        let mut fork = None;
        let mut replay_from: i128 = 1;
        match Self::from_snapshot(&store, &p, testnet) {
            Ok(Some((f, h))) => {
                report.from_snapshot = Some(h);
                replay_from = h + 1;
                fork = Some(f);
            }
            Ok(None) => {}
            Err(why) => report.snapshot_rejected = Some(why),
        }
        let mut fork = fork.unwrap_or_else(|| ForkChain::new(p.clone(), testnet));
        for (height, text) in store.blocks_from(replay_from)? {
            let b = block_from_json(&text).map_err(|e| StoreError::CorruptBlock { height, reason: e })?;
            if b.index != height {
                return Err(StoreError::CorruptBlock { height, reason: "stored height differs from the block index".into() });
            }
            match fork.submit_block(&b, text.len(), now) {
                Ok(Outcome::Extended) => report.replayed += 1,
                Ok(o) => return Err(StoreError::CorruptBlock { height, reason: format!("did not extend the chain: {o:?}") }),
                Err(e) => return Err(StoreError::CorruptBlock { height, reason: format!("{e:?}") }),
            }
        }
        store.meta_set("chain_id", &chain_id)?;
        let persisted_height = fork.height() as i128;
        let pc = PersistentChain { fork, store, snapshot_every, persisted_height, report };
        // a long replay (a database written by the Python node, or a rejected snapshot): leave a snapshot behind so
        // the next start is fast
        if snapshot_every > 0 && pc.report.replayed >= snapshot_every {
            pc.save_snapshot()?;
        }
        Ok(pc)
    }

    /// `Ok(None)`: no usable snapshot (none stored). `Err`: stored but rejected (reason).
    fn from_snapshot(store: &ChainStore, p: &Params, testnet: bool) -> Result<Option<(ForkChain, i128)>, String> {
        let snap = match store.load_snapshot().map_err(|e| e.to_string())? {
            Some(s) => s,
            None => return Ok(None),
        };
        let state = State::from_json(&snap.state_json)?;
        if state.hash() != snap.state_hash {
            return Err("snapshot hash does not match its content".into());
        }
        if state.tip_height as i128 != snap.height {
            return Err("snapshot height does not match its state".into());
        }
        let top = store.top_height().map_err(|e| e.to_string())?.unwrap_or(-1);
        if top < snap.height {
            return Err("the snapshot is ahead of the stored blocks".into());
        }
        let mut blocks: Vec<Block> = vec![];
        let mut sizes: HashMap<String, usize> = HashMap::new();
        for (h, text) in store.blocks_from(0).map_err(|e| e.to_string())? {
            if h > snap.height {
                break;
            }
            let b = block_from_json(&text)?;
            // cheap integrity of every block under the snapshot: header hash, the transactions it commits to (merkle
            // root) and the link to its parent. Signatures and rules are only re-checked by a full replay.
            if b.index != h
                || b.hash != b.compute_hash()
                || b.merkle_root != b.expected_merkle_root()
                || blocks.last().map_or(false, |l: &Block| l.hash != b.previous_hash)
            {
                return Err(format!("stored block {h} is not a consistent link of the chain"));
            }
            sizes.insert(b.hash.clone(), text.len());
            blocks.push(b);
        }
        if blocks.len() as i128 != snap.height + 1 {
            return Err("stored blocks do not reach the snapshot height".into());
        }
        let keep = 12usize.max(p.attest_window as usize + 1).max(artcoin_consensus::assets::NAME_FEE_WINDOW + 1).max(p.max_reorg_depth as usize + 1);
        let tail = &blocks[blocks.len().saturating_sub(keep)..];
        let chain = Chain::resume(p.clone(), testnet, state, tail, tx_hashes(&blocks))?;
        let fork = ForkChain::from_parts(p.clone(), testnet, chain, blocks, sizes)?;
        Ok(Some((fork, snap.height)))
    }

    /// feed the attestations waiting in the pool to the ChainLock rule (node-local fork-choice state, nothing is persisted)
    pub fn update_locks(&mut self, pooled: &[(i128, String)]) {
        self.fork.update_locks(pooled);
    }

    pub fn fork(&self) -> &ForkChain {
        &self.fork
    }
    pub fn store(&self) -> &ChainStore {
        &self.store
    }
    pub fn height(&self) -> u64 {
        self.fork.height()
    }
    pub fn state_hash(&self) -> String {
        self.fork.state_hash()
    }

    pub fn save_snapshot(&self) -> Result<(), StoreError> {
        let chain = self.fork.chain();
        self.store.save_snapshot(&Snapshot {
            height: chain.height() as i128,
            state_hash: chain.state_hash(),
            state_json: chain.state.view().canonical(),
        })
    }

    /// Submit a block; whatever changed in the MAIN chain (an extension, a connected orphan chain, a reorg) is
    /// written in one transaction.
    pub fn submit_block(&mut self, block: &Block, block_bytes: usize, now: i128) -> Result<Outcome, SubmitError> {
        let outcome = self.fork.submit_block(block, block_bytes, now).map_err(SubmitError::Block)?;
        if matches!(outcome, Outcome::Extended | Outcome::Reorg { .. }) {
            self.sync().map_err(SubmitError::Store)?;
        }
        Ok(outcome)
    }

    fn sync(&mut self) -> Result<(), StoreError> {
        let blocks = self.fork.main_blocks();
        let tip = blocks.len() as i128 - 1;
        // the highest height at which the database and the chain still agree
        let mut common = self.persisted_height.min(tip);
        while common >= 0 && self.store.hash_at(common)?.as_deref() != Some(blocks[common as usize].hash.as_str()) {
            common -= 1;
        }
        self.store.rewrite_from(common + 1, &blocks[(common + 1) as usize..])?;
        self.persisted_height = tip;
        if self.snapshot_every > 0 && (tip as u64) % self.snapshot_every == 0 {
            self.save_snapshot()?;
        }
        Ok(())
    }
}
