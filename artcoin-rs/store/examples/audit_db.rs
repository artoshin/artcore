//! Audit a database written under OLDER rules: replay its blocks through the Rust `Chain` accepting each block's own
//! difficulty (see `Chain::set_trust_claimed_difficulty`), print `state_hash` every N blocks and stop at the first
//! block the current rules reject.  Compare with `tools/audit_db.py` (the same thing through the Python node).
//!
//!   audit_db <chain.db> <params.json> [check_every]
use artcoin_consensus::chain::Chain;
use artcoin_consensus::codec::block_from_json;
use artcoin_consensus::params::Params;
use artcoin_store::ChainStore;
use std::collections::{BTreeMap, HashMap};

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let every: u64 = a.get(3).and_then(|s| s.parse().ok()).unwrap_or(1000);
    let raw: HashMap<String, serde_json::Value> = serde_json::from_str(&std::fs::read_to_string(&a[2]).unwrap()).unwrap();
    let ints: HashMap<String, i128> = raw.iter().filter_map(|(k, v)| v.as_i64().map(|n| (k.clone(), n as i128))).collect();
    let p = Params::from_lookup(&|k| ints.get(k).copied()).unwrap();
    let store = ChainStore::open(&a[1]).unwrap();
    let mut chain = Chain::new(p, true);
    chain.set_trust_claimed_difficulty(true);
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs() as i128;
    let mut cps: BTreeMap<String, String> = BTreeMap::new();
    let mut failure = serde_json::Value::Null;
    for (h, text) in store.blocks_from(1).unwrap() {
        let b = block_from_json(&text).unwrap();
        if let Err(e) = chain.submit_block(&b, text.len(), now) {
            failure = serde_json::json!({ "height": h as i64, "message": format!("{e:?}") });
            break;
        }
        if std::env::var("AUDIT_DUMP").ok().and_then(|v| v.parse::<i128>().ok()) == Some(h) {
            std::fs::write(format!("{}/rs_view_{h}.json", std::env::var("AUDIT_OUT").unwrap_or_else(|_| std::env::temp_dir().display().to_string())), chain.state.view().canonical()).unwrap();
        }
        if (h as u64) % every == 0 {
            cps.insert(h.to_string(), chain.state_hash());
        }
    }
    cps.insert(chain.height().to_string(), chain.state_hash());
    println!("{}", serde_json::json!({ "height": chain.height(), "tip": chain.tip_hash(), "failure": failure, "checkpoints": cps }));
}
