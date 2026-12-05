//! Mempool, attestation pool and block template against the real Python `Blockchain` (tools/gen_pool_vectors.py):
//! verdict + message class/head of every `add`, the pool after every operation, every candidate block field for field,
//! and the chain state after every block built from those candidates.

use artcoin_consensus::chain::{Chain, Mempool, PoolConfig};
use artcoin_consensus::codec::block_from_json;
use artcoin_consensus::models::Transaction;
use artcoin_consensus::params::Params;
use serde_json::Value;
use std::collections::HashMap;

const HEADS: [&str; 23] = [
    "Invalid nonce", "Too many unconfirmed", "An action needs", "The sender has a pending action", "Insufficient balance",
    "Fee too low", "Mempool full", "Duplicate transaction", "RBF fee insufficient", "TX too old", "TX timestamp in the future",
    "Memo too long", "Amount too small", "Replay attack", "Chain ID mismatch", "Too many rejected actions", "Negative amount",
    "Invalid sender", "Invalid recipient", "Signature and public key required", "Public key does not match",
    "Invalid public key format", "Not an attestation",
];

fn load(name: &str) -> Value {
    let path = format!("{}/../vectors/{name}", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}"))).unwrap()
}
fn s(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}
fn i(v: &Value) -> i128 {
    v.as_i64().unwrap() as i128
}
fn tx(v: &Value) -> Transaction {
    Transaction {
        sender: s(&v["sender"]), recipient: s(&v["recipient"]), amount: i(&v["amount"]), fee: i(&v["fee"]), nonce: i(&v["nonce"]),
        timestamp: i(&v["timestamp"]), tx_type: s(&v["tx_type"]), memo: s(&v["memo"]), signature: s(&v["signature"]),
        public_key: s(&v["public_key"]), chain_id: s(&v["chain_id"]),
    }
}
/// (class, head) the way the generator computes them
fn classify(ok: bool, msg: &str) -> (&'static str, &'static str) {
    let low = msg.to_lowercase();
    let cls = if !ok && (low.contains("signature") || low.contains("does not match") || low.contains("public key format")) { "sig" } else { "other" };
    (cls, HEADS.iter().find(|h| msg.starts_with(**h)).copied().unwrap_or(""))
}
fn check_verdict(want: &Value, got: (bool, String), at: &str) {
    let ok = want["ok"].as_bool().unwrap();
    assert_eq!(got.0, ok, "{at}: verdict (python: {}; rust: {})", want["msg"], got.1);
    let (cls, head) = classify(got.0, &got.1);
    assert_eq!(cls, want["cls"].as_str().unwrap(), "{at}: class (python: {}; rust: {})", want["msg"], got.1);
    let wh = want["head"].as_str().unwrap();
    if !wh.is_empty() {
        assert_eq!(head, wh, "{at}: message head (python: {}; rust: {})", want["msg"], got.1);
    }
    if ok {
        // success texts are part of the protocol (ATTEST_NEW / ATTEST_KNOWN decide relaying)
        let m = want["msg"].as_str().unwrap();
        if m.starts_with("Attestation") || m == "ok" {
            assert_eq!(got.1, m, "{at}");
        }
    }
}
fn check_pool(want: &Value, pool: &Mempool, at: &str) {
    let pending: Vec<String> = pool.pending.iter().map(|t| t.tx_hash()).collect();
    let wp: Vec<String> = want["pending"].as_array().unwrap().iter().map(s).collect();
    assert_eq!(pending, wp, "{at}: pending");
    let att: Vec<(i128, String)> = pool.attest.keys().cloned().collect();
    let wa: Vec<(i128, String)> = want["attest"].as_array().unwrap().iter().map(|k| (i(&k[0]), s(&k[1]))).collect();
    assert_eq!(att, wa, "{at}: attestation pool");
}

#[test]
fn pool_and_template_match_python() {
    let v = load("pool_vectors.json");
    let gold = load("golden_chain_a.json");
    let ints: HashMap<String, i128> = v["params"].as_object().unwrap().iter().filter_map(|(k, x)| x.as_i64().map(|n| (k.clone(), n as i128))).collect();
    let p = Params::from_lookup(&|k| ints.get(k).copied()).unwrap();
    let cfg_of = |c: &Value| PoolConfig {
        max_mempool: c["max_mempool"].as_u64().unwrap() as usize,
        max_pending_per_sender: c["max_pending_per_sender"].as_u64().unwrap() as usize,
        action_fail_limit: c["action_fail_limit"].as_u64().unwrap() as usize,
    };
    assert_eq!(cfg_of(&v["pool_config"]), PoolConfig::default());
    let (mut n_tx, mut n_tx_ok, mut n_att_ok, mut n_tpl, mut n_blk, mut n_tpl_txs) = (0, 0, 0, 0, 0, 0);
    for (si, scn) in v["scenarios"].as_array().unwrap().iter().enumerate() {
        let mut chain = Chain::new(p.clone(), true);
        let start = scn["start_now"].as_f64().unwrap();
        for e in &gold["blocks"].as_array().unwrap()[..scn["base_height"].as_u64().unwrap() as usize] {
            let text = e["block"].to_string();
            chain.submit_block(&block_from_json(&text).unwrap(), text.len(), start as i128).unwrap();
        }
        let mut pool = Mempool::new(cfg_of(&scn["cfg"]));
        for (oi, op) in scn["ops"].as_array().unwrap().iter().enumerate() {
            let at = format!("scenario {si} (h={}) op {oi} {} {}", scn["base_height"], op["op"], op["variant"]);
            let now = op["now"].as_f64().unwrap();
            match op["op"].as_str().unwrap() {
                "tx" => {
                    n_tx += 1;
                    let got = pool.add(&chain, tx(&op["tx"]), now, op["readd"].as_bool().unwrap_or(false));
                    n_tx_ok += got.0 as usize;
                    check_verdict(&op["res"], got, &at);
                }
                "attest" => {
                    for (k, want) in op["results"].as_array().unwrap().iter().enumerate() {
                        let got = pool.add_attestation(&chain, tx(&op["tx"]));
                        n_att_ok += (k == 0 && got.0) as usize;
                        check_verdict(want, got, &format!("{at} call {k}"));
                    }
                }
                "template" => {
                    n_tpl += 1;
                    let b = chain.build_template(&mut pool, op["miner"].as_str().unwrap(), now as i128);
                    let c = &op["cand"];
                    assert_eq!(b.index, i(&c["index"]), "{at}");
                    assert_eq!(b.timestamp, i(&c["timestamp"]), "{at}: timestamp");
                    assert_eq!(b.difficulty, i(&c["difficulty"]), "{at}: difficulty");
                    assert_eq!(b.previous_hash, s(&c["previous_hash"]), "{at}");
                    assert_eq!(b.miner, s(&c["miner"]), "{at}");
                    let hashes: Vec<String> = b.transactions.iter().map(|t| t.tx_hash()).collect();
                    let want_h: Vec<String> = c["txs"].as_array().unwrap().iter().map(s).collect();
                    n_tpl_txs += hashes.len() - 1;
                    assert_eq!(b.transactions[0].amount, i(&c["coinbase_amount"]), "{at}: coinbase amount");
                    assert_eq!(b.transactions[0].timestamp, i(&c["coinbase_timestamp"]), "{at}: coinbase timestamp");
                    assert_eq!(hashes, want_h, "{at}: selected transactions / order");
                    assert_eq!(b.merkle_root, s(&c["merkle_root"]), "{at}: merkle root");
                    assert_eq!(b.hash, s(&c["hash"]), "{at}: block hash");
                }
                "block" => {
                    n_blk += 1;
                    let text = op["block"].to_string();
                    let b = block_from_json(&text).unwrap();
                    chain.submit_block(&b, text.len(), now as i128).unwrap_or_else(|e| panic!("{at}: {e:?}"));
                    pool.on_block(&chain, &b);
                    assert_eq!(chain.state_hash(), s(&op["state_hash"]), "{at}: state_hash");
                }
                other => panic!("unknown op {other}"),
            }
            check_pool(&op["pool"], &pool, &at);
        }
    }
    assert!(n_tx > 700 && n_tx_ok > 250 && n_att_ok > 60 && n_tpl > 100 && n_blk > 100 && n_tpl_txs > 100,
            "vectors too thin: {n_tx} {n_tx_ok} {n_att_ok} {n_tpl} {n_blk} {n_tpl_txs}");
}
