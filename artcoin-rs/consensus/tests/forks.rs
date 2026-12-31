//! Replays docs/golden_forks.json (made by the Python oracle): after EVERY submitted block the Rust
//! `ForkChain` must give the same verdict (extended / reorg / orphan / rejected), the same tip, height and
//! state hash, and hold the same number of cached side blocks and orphans.

use artcoin_consensus::fork::{ForkChain, Outcome};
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

#[test]
fn python_oracle_fork_scenarios() {
    let path = format!("{}/../vectors/golden_forks.json", env!("CARGO_MANIFEST_DIR"));
    let g: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let mut reorgs = 0;
    for sc in g["scenarios"].as_array().unwrap() {
        let p = Params::from_lookup(&|k| sc["params"].get(k).map(i)).unwrap();
        let mut fc = ForkChain::new(p, true);
        for (n, st) in sc["steps"].as_array().unwrap().iter().enumerate() {
            let b = block(&st["block"]);
            let res = fc.submit_block(&b, i(&st["bytes"]) as usize, i(&st["now"]));
            let kind = match &res {
                Ok(Outcome::Extended) => "extended",
                Ok(Outcome::Reorg { .. }) => {
                    reorgs += 1;
                    "reorg"
                }
                Ok(Outcome::Orphan) => "orphan",
                Err(_) => "rejected",
            };
            let ctx = format!("{} step {} ({})", sc["name"], n, st["note"]);
            assert_eq!(kind, st["py"]["kind"].as_str().unwrap(), "verdict at {ctx}: {res:?} / python: {}", st["py"]["msg"]);
            assert_eq!(fc.height() as i128, i(&st["height"]), "height at {ctx}");
            assert_eq!(fc.tip_hash(), st["tip"].as_str().unwrap(), "tip at {ctx}");
            assert_eq!(fc.state_hash(), st["state_hash"].as_str().unwrap(), "state hash at {ctx}");
            assert_eq!(fc.side_len() as i128, i(&st["side"]), "side cache at {ctx}");
            assert_eq!(fc.orphan_len() as i128, i(&st["orphans"]), "orphan cache at {ctx}");
        }
    }
    assert!(reorgs >= 4, "the scenarios must contain real reorganisations");
}

// ── anchored reorg replay: same results as replaying from genesis, at a cost bounded by the finality depth ──────────

#[test]
fn anchored_reorgs_equal_genesis_replay_on_every_scenario() {
    let path = format!("{}/../vectors/golden_forks.json", env!("CARGO_MANIFEST_DIR"));
    let g: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let (mut reorgs, mut shorter) = (0, 0);
    for sc in g["scenarios"].as_array().unwrap() {
        let p = Params::from_lookup(&|k| sc["params"].get(k).map(i)).unwrap();
        let mut fast = ForkChain::new(p.clone(), true);
        let mut slow = ForkChain::new(p, true);
        slow.set_anchor_step(None); // always from genesis: the original behaviour
        for (n, st) in sc["steps"].as_array().unwrap().iter().enumerate() {
            let b = block(&st["block"]);
            let (bytes, now) = (i(&st["bytes"]) as usize, i(&st["now"]));
            let (rf, rs) = (fast.submit_block(&b, bytes, now), slow.submit_block(&b, bytes, now));
            let at = format!("{} step {}", sc["name"], n);
            assert_eq!(format!("{rf:?}"), format!("{rs:?}"), "outcome at {at}");
            assert_eq!(fast.tip_hash(), slow.tip_hash(), "tip at {at}");
            assert_eq!(fast.state_hash(), slow.state_hash(), "state hash at {at}");
            assert_eq!((fast.side_len(), fast.orphan_len()), (slow.side_len(), slow.orphan_len()), "caches at {at}");
            if matches!(rf, Ok(Outcome::Reorg { .. })) {
                reorgs += 1;
                if fast.last_replay < slow.last_replay {
                    shorter += 1;
                }
            }
        }
    }
    assert!(reorgs >= 4, "need real reorganisations");
    assert!(shorter >= 1, "at least one scenario must have used an anchor ({shorter} of {reorgs})");
}

#[test]
fn a_reorg_on_a_long_chain_replays_only_a_bounded_tail() {
    long_chain_reorg(None, 4); // the shipped depth (144), a shallow fork
    long_chain_reorg(Some(20), 20); // depth 20, a fork exactly at the finality limit
    long_chain_reorg(Some(20), 7);
}

/// 240 real blocks, then a competing branch of `d + 2` blocks that forks `d` blocks below the tip must win; the anchored node
/// must end exactly where the genesis-replaying one ends, having replayed at most one anchor spacing + the branch.
fn long_chain_reorg(depth: Option<i128>, d: usize) {
    use artcoin_consensus::chain::{Chain, Mempool, PoolConfig};
    use artcoin_consensus::codec::{block_from_json, block_to_json};
    let path = format!("{}/../vectors/golden_chain_a.json", env!("CARGO_MANIFEST_DIR"));
    let g: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let mut p = Params::from_lookup(&|k| g["params"].get(k).map(i)).unwrap();
    if let Some(dp) = depth {
        p.max_reorg_depth = dp; // the blocks are valid whatever the finality depth is
    }
    let blocks: Vec<Block> = g["blocks"].as_array().unwrap().iter().map(|e| block_from_json(&e["block"].to_string()).unwrap()).collect();
    let n = blocks.len(); // 240
    assert!(n as i128 > p.max_reorg_depth + 50 || depth.is_some());
    let now = blocks.last().unwrap().timestamp + 1000;

    let mut fast = ForkChain::new(p.clone(), true);
    let mut slow = ForkChain::new(p.clone(), true);
    slow.set_anchor_step(None);
    for b in &blocks {
        let size = block_to_json(b).len();
        fast.submit_block(b, size, now).unwrap();
        slow.submit_block(b, size, now).unwrap();
    }
    assert_eq!(fast.height() as usize, n);
    assert!(!fast.anchor_heights().is_empty(), "anchors are laid down while the chain grows");

    let fork_h = n - d;
    let mut ch = Chain::new(p.clone(), true);
    for b in &blocks[..fork_h] {
        ch.submit_block(b, block_to_json(b).len(), now).unwrap();
    }
    let mut pool = Mempool::new(PoolConfig::default());
    let mut branch: Vec<Block> = Vec::new();
    for _ in 0..d + 2 {
        let rival = blocks[1].miner.clone(); // a real address (miners must be valid addresses )
        let mut t = ch.build_template(&mut pool, &rival, ch_tip_ts(&blocks, &branch, fork_h) + 1);
        assert!(artcoin_consensus::mining::mine(&mut t, 5_000_000, 1), "mining a 4-bit block must succeed");
        ch.submit_block(&t, block_to_json(&t).len(), now).unwrap();
        branch.push(t);
    }
    let (mut rf, mut rs) = (None, None);
    for b in &branch {
        let size = block_to_json(b).len();
        let a = fast.submit_block(b, size, now).unwrap();
        let c = slow.submit_block(b, size, now).unwrap();
        assert_eq!(format!("{a:?}"), format!("{c:?}"));
        if matches!(a, Outcome::Reorg { .. }) {
            rf = Some(fast.last_replay);
            rs = Some(slow.last_replay);
        }
    }
    let (rf, rs) = (rf.expect("the longer branch must win"), rs.unwrap());
    assert_eq!(fast.tip_hash(), slow.tip_hash());
    assert_eq!(fast.state_hash(), slow.state_hash());
    assert_eq!(fast.height() as usize, fork_h + d + 2);
    assert!(rs >= fork_h, "slow path replays the whole chain ({rs})");
    let bound = p.max_reorg_depth as usize + d + 2;
    assert!(rf <= bound, "depth {} fork {d}: fast path replayed {rf} blocks, bound {bound}", p.max_reorg_depth);
    assert!(rf < rs);
}

fn ch_tip_ts(blocks: &[Block], branch: &[Block], fork_h: usize) -> i128 {
    branch.last().map_or(blocks[fork_h - 1].timestamp, |b| b.timestamp)
}

// ── ChainLocks: a block attested (in blocks) by > 2/3 of the capped lock weight and chainlock_depth deep is never reorganised,
// however heavy the rival branch, and a lighter branch that carries a lock is followed ─────────────────────────────────────

fn golden_a() -> (Params, Vec<Block>) {
    use artcoin_consensus::codec::block_from_json;
    let path = format!("{}/../vectors/golden_chain_a.json", env!("CARGO_MANIFEST_DIR"));
    let g: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    let mut p = Params::from_lookup(&|k| g["params"].get(k).map(i)).unwrap();
    p.chainlock_min_validators = 1; // the golden chain has three validators
    let blocks: Vec<Block> = g["blocks"].as_array().unwrap().iter().map(|e| block_from_json(&e["block"].to_string()).unwrap()).collect();
    (p, blocks)
}

/// a rival branch of `len` blocks on top of `blocks[..fork_h]`, without attestations
fn rival_branch(p: &Params, blocks: &[Block], fork_h: usize, len: usize, now: i128) -> Vec<Block> {
    use artcoin_consensus::chain::{Chain, Mempool, PoolConfig};
    use artcoin_consensus::codec::block_to_json;
    let mut ch = Chain::new(p.clone(), true);
    for b in &blocks[..fork_h] {
        ch.submit_block(b, block_to_json(b).len(), now).unwrap();
    }
    let mut pool = Mempool::new(PoolConfig::default());
    let mut branch: Vec<Block> = Vec::new();
    for _ in 0..len {
        let rival = blocks[1].miner.clone();
        let mut t = ch.build_template(&mut pool, &rival, ch_tip_ts(blocks, &branch, fork_h) + 1);
        assert!(artcoin_consensus::mining::mine(&mut t, 5_000_000, 1));
        ch.submit_block(&t, block_to_json(&t).len(), now).unwrap();
        branch.push(t);
    }
    branch
}

#[test]
fn a_chainlocked_block_is_never_replaced_by_a_heavier_branch() {
    use artcoin_consensus::codec::block_to_json;
    let (p, blocks) = golden_a();
    let n = blocks.len();
    let now = blocks.last().unwrap().timestamp + 1000;
    let mut p_free = p.clone();
    p_free.chainlock_min_validators = 1_000; // locks off
    let (mut locked, mut free) = (ForkChain::new(p.clone(), true), ForkChain::new(p_free, true));
    for b in &blocks {
        let size = block_to_json(b).len();
        locked.submit_block(b, size, now).unwrap();
        free.submit_block(b, size, now).unwrap();
    }
    let ws = locked.lock_weights();
    assert!(!ws.is_empty(), "the golden chain ends with active validators");
    // the attestations INCLUDED in the golden blocks lock the highest fully attested block at least chainlock_depth below
    // the tip (how close to tip - depth depends on which attestations the generated chain happened to carry)
    let lh = locked.locked_height;
    assert!(lh > 0 && lh <= n as u64 - p.chainlock_depth && lh + 4 >= n as u64 - p.chainlock_depth, "lock {lh} near tip - depth");
    assert_eq!(free.locked_height, 0);
    // attestations waiting in the pool never lock
    let all: Vec<(i128, String)> = ws.keys().map(|a| (n as i128, a.clone())).collect();
    locked.update_locks(&all);
    assert_eq!(locked.locked_height, lh);
    // a heavier rival branch forking below the lock
    let fork_h = lh as usize - 2;
    let branch = rival_branch(&p, &blocks, fork_h, p.chainlock_depth as usize + 6, now);
    let mut free_reorged = false;
    for b in &branch {
        let size = block_to_json(b).len();
        assert!(!matches!(locked.submit_block(b, size, now), Ok(Outcome::Reorg { .. })), "a locked block was replaced");
        free_reorged |= matches!(free.submit_block(b, size, now), Ok(Outcome::Reorg { .. }));
    }
    assert!(free_reorged, "without the lock the heavier branch wins");
    assert_eq!(locked.tip_hash(), blocks.last().unwrap().hash);
}

#[test]
fn a_lighter_branch_that_carries_a_lock_is_followed() {
    use artcoin_consensus::codec::block_to_json;
    let (p, blocks) = golden_a();
    let n = blocks.len();
    let now = blocks.last().unwrap().timestamp + 1000;
    let lh = {
        let mut all = ForkChain::new(p.clone(), true);
        for b in &blocks {
            all.submit_block(b, block_to_json(b).len(), now).unwrap();
        }
        all.locked_height
    };
    assert!(lh > 0);
    let fork_h = lh as usize - 2; // the golden tail from here carries the lock at lh
    let branch = rival_branch(&p, &blocks, fork_h, p.chainlock_depth as usize + 6, now);
    let mut p_free = p.clone();
    p_free.chainlock_min_validators = 1_000;
    for (params, follows) in [(p.clone(), true), (p_free, false)] {
        let mut fc = ForkChain::new(params, true);
        for b in blocks[..fork_h].iter().chain(branch.iter()) {
            fc.submit_block(b, block_to_json(b).len(), now).unwrap();
        }
        assert_eq!(fc.tip_hash(), branch.last().unwrap().hash);
        for b in &blocks[fork_h..] {
            let _ = fc.submit_block(b, block_to_json(b).len(), now);
        }
        if follows {
            assert_eq!(fc.tip_hash(), blocks.last().unwrap().hash, "the locked branch is followed although it is lighter");
            assert_eq!(fc.locked_height, lh);
        } else {
            assert_eq!(fc.tip_hash(), branch.last().unwrap().hash, "without locks the heavier rival stays");
        }
    }
}

#[test]
fn lock_weights_are_capped_at_a_third() {
    use artcoin_consensus::fork::cap_lock_weights;
    let m = |v: &[(&str, u128)]| v.iter().map(|(a, w)| (a.to_string(), *w)).collect::<std::collections::BTreeMap<String, u128>>();
    // the testnet of 6 Dec 2026: one validator held 99.3 % of the weight (same numbers as test_chainlock.py)
    assert_eq!(cap_lock_weights(&m(&[("v1", 495 * 5030), ("v2", 305 * 40), ("v3", 290 * 20)]), 1, 3), m(&[("v1", 5800), ("v2", 5800), ("v3", 5800)]));
    assert_eq!(cap_lock_weights(&m(&[("a", 5), ("b", 5), ("c", 5)]), 1, 3), m(&[("a", 5), ("b", 5), ("c", 5)]));
    assert_eq!(cap_lock_weights(&m(&[("a", 100), ("b", 150), ("c", 200), ("d", 100)]), 1, 3), m(&[("a", 100), ("b", 150), ("c", 175), ("d", 100)]));
    for v in [m(&[("a", 7)]), m(&[("a", 7), ("b", 1)]), m(&[("a", 9), ("b", 3), ("c", 2), ("d", 1), ("e", 1)])] {
        let w = cap_lock_weights(&v, 1, 3);
        let t: u128 = w.values().sum();
        assert!(w.values().all(|x| 3 * x <= t));
    }
}

#[test]
fn rules_v17_cap_every_validator_at_30_percent() {
    use artcoin_consensus::fork::cap_lock_weights;
    let m = |v: &[u128]| v.iter().enumerate().map(|(i, w)| (format!("v{i}"), *w)).collect::<std::collections::BTreeMap<String, u128>>();
    // the same numbers as test_chainlock.py
    assert_eq!(cap_lock_weights(&m(&[100, 150, 200, 100]), 3, 10), m(&[100, 150, 150, 100]));
    assert_eq!(cap_lock_weights(&m(&[1_000_000, 100, 100, 100]), 3, 10), m(&[128, 100, 100, 100]));
    assert_eq!(cap_lock_weights(&m(&[5000, 5000, 5000, 7]), 3, 10), m(&[21, 21, 21, 7]));
    // whichever one is offline, the others hold more than 2/3
    let mut x: u64 = 7;
    for n in 4..40usize {
        for _ in 0..50 {
            let v: Vec<u128> = (0..n).map(|_| { x = x.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407); 1 + ((x >> 20) as u128 >> ((x >> 58) as u32 % 40)) }).collect();
            let w = cap_lock_weights(&m(&v), 3, 10);
            let t: u128 = w.values().sum();
            assert!(w.values().all(|c| *c > 0 && 3 * (t - c) > 2 * t), "{v:?}");
        }
    }
}
