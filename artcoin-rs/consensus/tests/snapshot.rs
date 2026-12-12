//! A snapshot (the canonical state text) must restore the state EXACTLY: same hash, same text, and the restored chain
//! must keep accepting the very same blocks with the very same results as the chain that never stopped.

const MINER: &str = "ART1357d0a47030525200e827b947e4ba2f102a72b0c483e12e5d179e129d22999a4e1a14786"; // miners must be valid addresses (audit #4)
use artcoin_consensus::chain::Chain;
use artcoin_consensus::codec::block_from_json;
use artcoin_consensus::models::Block;
use artcoin_consensus::params::Params;
use artcoin_consensus::state::State;
use serde_json::Value;

fn i(v: &Value) -> i128 {
    v.as_i64().map(|x| x as i128).or_else(|| v.as_u64().map(|x| x as i128)).unwrap()
}

fn load(name: &str) -> Value {
    let path = format!("{}/../vectors/{}", env!("CARGO_MANIFEST_DIR"), name);
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}

fn blocks(g: &Value) -> Vec<(Block, i128)> {
    g["blocks"].as_array().unwrap().iter().map(|r| (block_from_json(&r["block"].to_string()).unwrap(), i(&r["now"]))).collect()
}

#[test]
fn state_roundtrip_at_every_block_and_resume_equals_continuous_run() {
    for file in ["golden_chain_a.json", "golden_chain_attest.json", "golden_chain_claim_cap_accept.json", "golden_chain_spool.json", "golden_chain_maturity.json", "golden_chain_shield.json", "golden_chain_gov.json"] {
        let g = load(file);
        let p = Params::from_lookup(&|k| g["params"].get(k).map(i)).unwrap();
        let bl = blocks(&g);
        let mut continuous = Chain::new(p.clone(), true);
        let mut history: Vec<Block> = vec![continuous.genesis().clone()];
        let mut resumed: Vec<(usize, Chain)> = vec![];
        for (n, (b, now)) in bl.iter().enumerate() {
            continuous.submit_block(b, 1000, *now).unwrap();
            history.push(b.clone());
            let text = continuous.state.view().canonical();
            // 1. the text restores to a state with the same text and the same hash
            let back = State::from_json(&text).unwrap_or_else(|e| panic!("{file} block {}: {e}", n + 1));
            assert_eq!(back.view().canonical(), text, "{file} block {}", n + 1);
            assert_eq!(back.hash(), continuous.state_hash());
            // 2. keep a few resumed chains (snapshot taken here): they must follow the continuous one afterwards
            if n % 37 == 5 {
                let keep = 12usize.max(p.attest_window as usize + 1).max(artcoin_consensus::assets::NAME_FEE_WINDOW + 1).max(p.max_reorg_depth as usize + 1);
                let tail = &history[history.len().saturating_sub(keep)..];
                let confirmed: Vec<String> = history.iter().flat_map(|b| b.transactions.iter().map(|t| t.tx_hash())).collect();
                resumed.push((n, Chain::resume(p.clone(), true, back, tail, confirmed).unwrap()));
            }
            for (from, c) in resumed.iter_mut() {
                if *from < n {
                    c.submit_block(b, 1000, *now).unwrap_or_else(|e| panic!("{file}: chain resumed at {from} rejected block {}: {e:?}", n + 1));
                    assert_eq!(c.state_hash(), continuous.state_hash(), "{file}: resumed at {from}, block {}", n + 1);
                }
            }
        }
        assert!(!resumed.is_empty());
    }
}

#[test]
fn a_damaged_snapshot_is_rejected() {
    let g = load("golden_chain_a.json");
    let p = Params::from_lookup(&|k| g["params"].get(k).map(i)).unwrap();
    let mut c = Chain::new(p.clone(), true);
    for (b, now) in blocks(&g).iter().take(60) {
        c.submit_block(b, 1000, *now).unwrap();
    }
    let text = c.state.view().canonical();
    assert!(State::from_json(&text.replace("\"tip\"", "\"tap\"")).is_err());
    assert!(State::from_json(&text[..text.len() - 5]).is_err());
    assert!(State::from_json(&text.replace("\"chain_id\"", "\"chain_ld\"")).is_err());
    // an extra coin still parses but no longer has the same hash (the caller compares with the stored hash)
    let tampered = text.replacen("\"utxo\":[[", "\"utxo\":[[\"x\",0,\"y\",1,1],[", 1);
    assert_ne!(State::from_json(&tampered).unwrap().hash(), c.state_hash());
}


/// PoW off (regtest): Python back-fills `anchor_time` with block #1's timestamp in the view although the live state has
/// none; a snapshot must restore that distinction.
#[test]
fn regtest_snapshot_without_proof_of_work() {
    use artcoin_consensus::models::{merkle_root, Transaction, ZERO_ADDR};
    let p = Params::regtest();
    let mut c = Chain::new(p.clone(), true);
    let mut history = vec![c.genesis().clone()];
    let mut resumed: Option<Chain> = None;
    for idx in 1..=9i128 {
        let cb = Transaction { sender: ZERO_ADDR.into(), recipient: MINER.into(), amount: 50 * 100_000_000, nonce: idx, timestamp: idx, tx_type: "coinbase".into(), ..Default::default() };
        let mut b = Block { index: idx, previous_hash: history.last().unwrap().hash.clone(), timestamp: 100 + idx * 7, miner: MINER.into(), transactions: vec![cb], ..Default::default() };
        b.merkle_root = merkle_root(&[b.transactions[0].tx_hash()]);
        b.hash = b.compute_hash();
        c.submit_block(&b, 500, 1_000_000).unwrap();
        history.push(b.clone());
        if idx == 4 {
            let state = State::from_json(&c.state.view().canonical()).unwrap();
            assert_eq!(state.hash(), c.state_hash());
            resumed = Some(Chain::resume(p.clone(), true, state, &history, vec![]).unwrap());
        } else if let Some(r) = resumed.as_mut() {
            r.submit_block(&b, 500, 1_000_000).unwrap();
            assert_eq!(r.state_hash(), c.state_hash(), "block {idx}");
        }
    }
    let r = resumed.unwrap();
    assert_eq!(r.state.view().canonical(), c.state.view().canonical());
}


fn regtest_chain(timestamps: &[i128]) -> (Params, Chain, Vec<Block>) {
    use artcoin_consensus::models::{merkle_root, Transaction, ZERO_ADDR};
    let p = Params::regtest();
    let mut c = Chain::new(p.clone(), true);
    let mut history = vec![c.genesis().clone()];
    for (n, ts) in timestamps.iter().enumerate() {
        let idx = n as i128 + 1;
        let cb = Transaction { sender: ZERO_ADDR.into(), recipient: MINER.into(), amount: 50 * 100_000_000, nonce: idx, timestamp: idx, tx_type: "coinbase".into(), ..Default::default() };
        let mut b = Block { index: idx, previous_hash: history.last().unwrap().hash.clone(), timestamp: *ts, miner: MINER.into(), transactions: vec![cb], ..Default::default() };
        b.merkle_root = merkle_root(&[b.transactions[0].tx_hash()]);
        b.hash = b.compute_hash();
        c.submit_block(&b, 500, 1_000_000).unwrap();
        history.push(b);
    }
    (p, c, history)
}

fn next_block(history: &[Block], ts: i128) -> Block {
    use artcoin_consensus::models::{merkle_root, Transaction, ZERO_ADDR};
    let idx = history.len() as i128;
    let cb = Transaction { sender: ZERO_ADDR.into(), recipient: MINER.into(), amount: 50 * 100_000_000, nonce: idx, timestamp: idx, tx_type: "coinbase".into(), ..Default::default() };
    let mut b = Block { index: idx, previous_hash: history.last().unwrap().hash.clone(), timestamp: ts, miner: MINER.into(), transactions: vec![cb], ..Default::default() };
    b.merkle_root = merkle_root(&[b.transactions[0].tx_hash()]);
    b.hash = b.compute_hash();
    b
}

#[test]
fn a_resumed_chain_keeps_the_eleven_block_median_time_window() {
    // last 11 timestamps: 1..8 then 100 three times -> median 6, but the median of the last THREE is 100.
    let (p, c, history) = regtest_chain(&[1, 2, 3, 4, 5, 6, 7, 8, 100, 100, 100]);
    let state = State::from_json(&c.state.view().canonical()).unwrap();
    let mut resumed = Chain::resume(p.clone(), true, state, &history, vec![]).unwrap();
    let b = next_block(&history, 100); // equal to the parent: legal while it is above the median of the last 11
    let mut continuous = c;
    continuous.submit_block(&b, 500, 1_000_000).expect("the continuous chain accepts it");
    resumed.submit_block(&b, 500, 1_000_000).expect("so must the resumed chain");
    assert_eq!(resumed.state_hash(), continuous.state_hash());
}

#[test]
fn resume_refuses_inconsistent_input() {
    let (p, c, history) = regtest_chain(&[10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120]);
    let view = c.state.view().canonical();
    let state = || State::from_json(&view).unwrap();
    // fine
    assert!(Chain::resume(p.clone(), true, state(), &history, vec![]).is_ok());
    // another network
    assert!(Chain::resume(p.clone(), false, state(), &history, vec![]).is_err());
    // tail too short, not ending at the tip, with a gap, with a broken link
    assert!(Chain::resume(p.clone(), true, state(), &history[history.len() - 3..], vec![]).is_err());
    assert!(Chain::resume(p.clone(), true, state(), &history[..history.len() - 1], vec![]).is_err());
    let mut gap = history.clone();
    gap.remove(5);
    assert!(Chain::resume(p.clone(), true, state(), &gap, vec![]).is_err());
    let mut link = history.clone();
    link[6].previous_hash = "0".repeat(64);
    assert!(Chain::resume(p.clone(), true, state(), &link, vec![]).is_err());
    let mut forged = history.clone();
    let n = forged.len() - 1;
    forged[n].miner = "someone else".into();
    assert!(Chain::resume(p, true, state(), &forged, vec![]).is_err());
}

#[test]
fn resuming_at_every_block_of_the_attestation_chains_matches_the_continuous_run() {
    for file in ["golden_chain_attest.json", "golden_chain_claim_cap_accept.json"] {
        let g = load(file);
        let p = Params::from_lookup(&|k| g["params"].get(k).map(i)).unwrap();
        let bl = blocks(&g);
        // state after every block of the continuous run
        let mut c = Chain::new(p.clone(), true);
        let mut history = vec![c.genesis().clone()];
        let mut snaps: Vec<(String, Vec<Block>)> = vec![(c.state.view().canonical(), history.clone())];
        let mut hashes = vec![c.state_hash()];
        for (b, now) in &bl {
            c.submit_block(b, 1000, *now).unwrap();
            history.push(b.clone());
            snaps.push((c.state.view().canonical(), history.clone()));
            hashes.push(c.state_hash());
        }
        for (n, (text, hist)) in snaps.iter().enumerate() {
            let state = State::from_json(text).unwrap();
            let keep = 12usize.max(p.attest_window as usize + 1).max(artcoin_consensus::assets::NAME_FEE_WINDOW + 1).max(p.max_reorg_depth as usize + 1);
            let tail = &hist[hist.len().saturating_sub(keep)..];
            let confirmed: Vec<String> = hist.iter().flat_map(|b| b.transactions.iter().map(|t| t.tx_hash())).collect();
            let mut r = Chain::resume(p.clone(), true, state, tail, confirmed).unwrap();
            for (k, (b, now)) in bl.iter().enumerate().skip(n).take(8) {
                r.submit_block(b, 1000, *now).unwrap_or_else(|e| panic!("{file}: resumed at {n}, block {} rejected: {e:?}", k + 1));
                assert_eq!(r.state_hash(), hashes[k + 1], "{file}: resumed at {n}, block {}", k + 1);
            }
        }
    }
}
