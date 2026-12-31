//! Replays `golden_chain_a.json` (made by the Python node) through the Rust `Chain`:
//! every block must be accepted, every invalid variant rejected, and the state hash after
//! every accepted block must equal Python's.

use artcoin_consensus::chain::{BlockError, Chain};
use artcoin_consensus::models::{Block, Transaction};
use artcoin_consensus::params::Params;
use serde_json::Value;

fn i(v: &Value) -> i128 {
    v.as_i64().map(|x| x as i128).or_else(|| v.as_u64().map(|x| x as i128)).unwrap()
}
fn s(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}

fn tx(v: &Value) -> Transaction {
    Transaction {
        sender: s(&v["sender"]), recipient: s(&v["recipient"]), amount: i(&v["amount"]), fee: i(&v["fee"]),
        nonce: i(&v["nonce"]), timestamp: i(&v["timestamp"]), tx_type: s(&v["tx_type"]), memo: s(&v["memo"]),
        signature: s(&v["signature"]), public_key: s(&v["public_key"]), chain_id: s(&v["chain_id"]),
    }
}

fn block(v: &Value) -> Block {
    Block {
        index: i(&v["index"]), previous_hash: s(&v["previous_hash"]), timestamp: i(&v["timestamp"]),
        nonce: i(&v["nonce"]), miner: s(&v["miner"]), difficulty: i(&v["difficulty"]),
        merkle_root: s(&v["merkle_root"]), hash: s(&v["hash"]),
        transactions: v["transactions"].as_array().unwrap().iter().map(tx).collect(),
    }
}

fn params(p: &Value) -> Params {
    Params::from_lookup(&|k| p.get(k).map(i)).unwrap()
}

#[test]
fn stage_a_golden_chain() {
    replay("golden_chain_a.json");
}

#[test]
fn attestation_activity_boundaries() {
    replay("golden_chain_attest.json");
}

#[test]
fn claim_mint_counts_against_the_supply_cap() {
    replay("golden_chain_claim_cap_reject.json");
    replay("golden_chain_claim_cap_accept.json");
}

#[test]
fn supply_cap_scenario() {
    replay("golden_chain_cap.json");
}

/// Every native asset action (tokens, collections, items, listings, auctions, order book, pools) with real signed
/// transactions, 28 invalid blocks and the state hash (which covers the whole asset ledger) after every block.
#[test]
fn native_assets_golden_chain() {
    replay("golden_chain_assets.json");
}

/// Differential fuzz of the asset rules: hundreds of random / mutated asset transactions, each offered to the Python
/// node (the oracle). Whatever Python accepted or refused, Rust must accept or refuse, with the same state hashes.
#[test]
fn native_shield_pool_golden_chain() {
    replay("golden_chain_shield.json");
}

#[test]
fn staking_pool_golden_chain() {
    replay("golden_chain_spool.json");
}

/// The same with vaults, fair mints, names, multisends, batches and app fees in the mix.
#[test]
fn native_assets_wide_fuzz_golden_chain() {
    replay("golden_chain_assets_wide.json");
}

/// Rules v16: queued deposits, entry price, refunds, orphaned streams, rings after a pool was emptied.
#[test]
fn staking_pool_queue_golden_chain() {
    replay("golden_chain_spool_queue.json");
}

/// More vectors of any generator: ARTCOIN_EXTRA_VECTORS="/tmp/a.json:/tmp/b.json" cargo test extra_vectors
#[test]
fn extra_vectors() {
    for f in std::env::var("ARTCOIN_EXTRA_VECTORS").unwrap_or_default().split(':').filter(|x| !x.is_empty()) {
        replay(f);
    }
}

/// v5 feature-switch governance (docs/28-governance.md): every proposal outcome (enacted activate / pause / resume,
/// failed_quorum, vetoed, rejected, failed_signal, failed_validators), miner signalling, the min(then, now) weight and the
/// feature gate on shield actions, plus the refused variants.
#[test]
fn governance_golden_chain() {
    replay("golden_chain_gov.json");
}

#[test]
fn coinbase_maturity_golden_chain() {
    replay("golden_chain_maturity.json");
}

/// Rules v11: fair mints (free, paid, pool reserve, locked premine, early end, tiny reserve) and app fees, with the
/// refused variants (before activation, limits, creator share, wrong amounts, app fees where they are not allowed).
#[test]
fn fair_mint_golden_chain() {
    replay("golden_chain_fair.json");
}

#[test]
fn native_assets_differential_fuzz() {
    replay("golden_chain_assets_fuzz.json");
    replay("golden_chain_assets_fuzz_11.json");
}

fn replay(file: &str) {
    let path = std::path::Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/../vectors")).join(file); // (an absolute `file` stays as it is)
    let g: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let mut chain = Chain::new(params(&g["params"]), g["testnet"].as_bool().unwrap());
    assert_eq!(chain.chain_id(), g["chain_id"].as_str().unwrap(), "chain id");

    let rejects = g["rejects"].as_array().unwrap();
    let mut checked_rejects = 0;
    for (n, rec) in g["blocks"].as_array().unwrap().iter().enumerate() {
        let before = chain.state_hash();
        for r in rejects.iter().filter(|r| r["before_block"].as_u64().unwrap() == n as u64 + 1) {
            let res = chain.submit_block(&block(&r["block"]), 1000, i(&r["now"]));
            assert!(res.is_err(), "Rust ACCEPTED invalid block '{}' (python: {})", r["name"], r["py_error"]);
            assert!(!matches!(res, Err(BlockError::Unsupported(_))), "{}: rejected only as unsupported", r["name"]);
            assert_eq!(chain.state_hash(), before, "state changed by rejected block {}", r["name"]);
            checked_rejects += 1;
        }
        let b = block(&rec["block"]);
        chain
            .submit_block(&b, 1000, i(&rec["now"]))
            .unwrap_or_else(|e| panic!("block {} rejected: {:?}", n + 1, e));
        assert_eq!(chain.state_hash(), s(&rec["state_hash"]), "state hash after block {}", n + 1);
    }
    // invalid blocks offered after the LAST accepted block
    let last = g["blocks"].as_array().unwrap().len() as u64 + 1;
    for r in rejects.iter().filter(|r| r["before_block"].as_u64().unwrap() == last) {
        let before = chain.state_hash();
        let res = chain.submit_block(&block(&r["block"]), 1000, i(&r["now"]));
        assert!(res.is_err(), "Rust ACCEPTED invalid block '{}' (python: {})", r["name"], r["py_error"]);
        assert_eq!(chain.state_hash(), before, "state changed by rejected block {}", r["name"]);
        checked_rejects += 1;
    }
    assert_eq!(checked_rejects, rejects.len());
    assert_eq!(chain.state_hash(), s(&g["final_state_hash"]));
}

/// Rules v12 InstantLock slashing evidence (docs/31-instant-lock.md section 6): kinds "ilock" (two ilocks for one sender and
/// nonce) and "ilock_attest" (an ilock and an attestation of a descendant of a contradicting block) accepted, 14 broken
/// variants refused, as the Python node decided.
#[test]
fn instantlock_slashing_golden_chain() {
    replay("golden_chain_ilock.json");
}

/// Rules v13 (ILOCK_PROOF_HEIGHT): "ilock_attest" evidence must carry the other validators' ilocks showing that the lock
/// formed (> 2/3 of the lock weight at the promise's height); 8 broken variants refused, as the Python node decided.
#[test]
fn instantlock_lock_proof_golden_chain() {
    replay("golden_chain_ilock_proof.json");
}

/// Rules v17: four validators, one with most of the stake. The other three are exactly 2/3 of the weight before the height (their
/// evidence is refused) and 70 % from it on (accepted): the 30 % cap decides a block's validity here, not only the fork choice.
#[test]
fn rules_v17_lock_proof_golden_chain() {
    replay("golden_chain_ilock_v17.json");
}
