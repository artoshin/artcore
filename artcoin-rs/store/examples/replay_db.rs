//! Replay a database written by the Python node, re-validating EVERY block with the Rust consensus code.
//!
//!   cargo run --release -p artcoin-store --example replay_db -- chain.db params.json [--testnet|--mainnet]
//!
//! `params.json` = the Python constants (`tools/gen_golden_chain.py::params()`, also written by
//! `tools/export_params.py`). The database is opened as is: work on a COPY, a long replay leaves a Rust
//! snapshot behind in the `meta` table.  Prints one JSON object (height, tip, state_hash, timing) so that a
//! script can compare it with the Python node's own `state_hash`.
use artcoin_consensus::params::Params;
use artcoin_store::PersistentChain;
use std::collections::HashMap;
use std::time::Instant;

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 3 {
        eprintln!("usage: replay_db <chain.db> <params.json> [--testnet|--mainnet]");
        std::process::exit(2);
    }
    let testnet = !a.iter().any(|x| x == "--mainnet");
    let raw: HashMap<String, serde_json::Value> = serde_json::from_str(&std::fs::read_to_string(&a[2]).expect("params file")).expect("params json");
    let ints: HashMap<String, i128> = raw.iter().filter_map(|(k, v)| v.as_i64().map(|n| (k.clone(), n as i128))).collect();
    let p = Params::from_lookup(&|k| ints.get(k).copied()).expect("params");
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs() as i128;
    let t = Instant::now();
    // snapshot_every = 0: no snapshot is written by this tool
    let pc = match PersistentChain::open(&a[1], p, testnet, 0, now) {
        Ok(pc) => pc,
        Err(e) => {
            println!("{}", serde_json::json!({ "ok": false, "error": format!("{e:?}"), "seconds": t.elapsed().as_secs_f64() }));
            std::process::exit(1);
        }
    };
    let tip = pc.fork().tip_hash().to_string();
    println!(
        "{}",
        serde_json::json!({
            "ok": true, "height": pc.height(), "tip": tip, "state_hash": pc.state_hash(),
            "replayed": pc.report.replayed, "from_snapshot": pc.report.from_snapshot,
            "snapshot_rejected": pc.report.snapshot_rejected, "seconds": t.elapsed().as_secs_f64(),
        })
    );
}
