use artcoin_consensus::codec::block_from_json;
use artcoin_consensus::fork::Outcome;
use artcoin_consensus::models::Block;
use artcoin_consensus::params::Params;
use artcoin_store::{ChainStore, PersistentChain, StoreError};
use serde_json::Value;

fn i(v: &Value) -> i128 {
    v.as_i64().map(|x| x as i128).or_else(|| v.as_u64().map(|x| x as i128)).unwrap()
}
fn load(name: &str) -> Value {
    let path = format!("{}/../vectors/{}", env!("CARGO_MANIFEST_DIR"), name);
    serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap()
}
fn params(g: &Value) -> Params {
    Params::from_lookup(&|k| g["params"].get(k).map(i)).unwrap()
}
fn tmp(name: &str) -> String {
    let p = std::env::temp_dir().join(format!("artcoin-store-test-{}-{}.db", name, std::process::id()));
    for ext in ["", "-wal", "-shm"] {
        let _ = std::fs::remove_file(format!("{}{}", p.display(), ext));
    }
    p.display().to_string()
}
fn cleanup(path: &str) {
    for ext in ["", "-wal", "-shm"] {
        let _ = std::fs::remove_file(format!("{path}{ext}"));
    }
}
fn chain_blocks(g: &Value) -> Vec<(Block, i128, String)> {
    g["blocks"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| (block_from_json(&r["block"].to_string()).unwrap(), i(&r["now"]), s(&r["state_hash"])))
        .collect()
}
fn s(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}
const NOW: i128 = 1_800_000_000;

#[test]
fn reopening_gives_the_same_chain_with_and_without_snapshot() {
    let g = load("golden_chain_a.json");
    let p = params(&g);
    let path = tmp("reopen");
    let blocks = chain_blocks(&g);
    let mut pc = PersistentChain::open(&path, p.clone(), true, 25, NOW).unwrap();
    for (n, (b, now, want)) in blocks.iter().enumerate() {
        assert_eq!(pc.submit_block(b, 1000, *now).unwrap(), Outcome::Extended);
        assert_eq!(&pc.state_hash(), want, "block {}", n + 1);
        if [9, 59, 130, 199, 239].contains(&n) {
            drop(pc);
            pc = PersistentChain::open(&path, p.clone(), true, 25, NOW).unwrap();
            assert_eq!(&pc.state_hash(), want, "after reopening at block {}", n + 1);
            let h = (n + 1) as i128;
            let expect_snap = (h / 25) * 25;
            if expect_snap > 0 {
                assert_eq!(pc.report.from_snapshot, Some(expect_snap), "restored from the newest snapshot at {h}");
                assert_eq!(pc.report.replayed as i128, h - expect_snap);
            }
            assert!(pc.report.snapshot_rejected.is_none());
        }
    }
    // no snapshot at all (what a database written by the Python node looks like): everything is replayed ...
    pc.store().clear_snapshot().unwrap();
    drop(pc);
    let pc = PersistentChain::open(&path, p.clone(), true, 25, NOW).unwrap();
    assert_eq!(pc.report.from_snapshot, None);
    assert_eq!(pc.report.replayed, 240);
    assert_eq!(pc.state_hash(), blocks.last().unwrap().2);
    drop(pc);
    // ... and a snapshot is left behind, so the next start does not replay again
    let pc = PersistentChain::open(&path, p.clone(), true, 25, NOW).unwrap();
    assert_eq!((pc.report.from_snapshot, pc.report.replayed), (Some(240), 0));
    drop(pc);
    cleanup(&path);
}

#[test]
fn a_bad_snapshot_is_never_trusted() {
    let g = load("golden_chain_a.json");
    let p = params(&g);
    let blocks = chain_blocks(&g);
    let want = |n: usize| blocks[n - 1].2.clone();
    for case in ["changed_content", "changed_hash", "wrong_schema", "ahead_of_blocks", "garbage"] {
        let path = tmp(case);
        let mut pc = PersistentChain::open(&path, p.clone(), true, 50, NOW).unwrap();
        for (b, now, _) in blocks.iter().take(120) {
            pc.submit_block(b, 1000, *now).unwrap();
        }
        let snap = pc.store().load_snapshot().unwrap().unwrap();
        assert_eq!(snap.height, 100);
        let c = pc.store().raw();
        match case {
            "changed_content" => {
                let broken = snap.state_json.replacen("\"utxo\":[[", "\"utxo\":[[\"x\",0,\"y\",1,1],[", 1);
                pc.store().meta_set("rs_snapshot", &broken).unwrap();
            }
            "changed_hash" => pc.store().meta_set("rs_snapshot_hash", &"0".repeat(64)).unwrap(),
            "wrong_schema" => pc.store().meta_set("rs_schema", "artcoin-rs-state-v0").unwrap(),
            "ahead_of_blocks" => {
                c.execute("DELETE FROM blocks WHERE height > 90", []).unwrap();
            }
            _ => pc.store().meta_set("rs_snapshot", "not json").unwrap(),
        }
        drop(pc);
        let pc = PersistentChain::open(&path, p.clone(), true, 50, NOW).unwrap();
        let expect_height = if case == "ahead_of_blocks" { 90 } else { 120 };
        assert_eq!(pc.height(), expect_height, "{case}");
        assert_eq!(pc.state_hash(), want(expect_height as usize), "{case}");
        if case != "wrong_schema" {
            assert!(pc.report.snapshot_rejected.is_some(), "{case}: rejection must be reported");
        }
        assert_eq!(pc.report.from_snapshot, None, "{case}");
        assert_eq!(pc.report.replayed as usize, expect_height as usize, "{case}: full replay");
        drop(pc);
        cleanup(&path);
    }
}

#[test]
fn another_chains_database_and_damaged_blocks_are_refused() {
    let g = load("golden_chain_a.json");
    let p = params(&g);
    let blocks = chain_blocks(&g);
    let path = tmp("wrong");
    let mut pc = PersistentChain::open(&path, p.clone(), true, 0, NOW).unwrap();
    for (b, now, _) in blocks.iter().take(30) {
        pc.submit_block(b, 1000, *now).unwrap();
    }
    drop(pc);
    // mainnet instead of testnet: another genesis
    assert!(matches!(PersistentChain::open(&path, p.clone(), false, 0, NOW), Err(StoreError::WrongChain(_))));
    // a database whose first block is not our genesis
    {
        let st = ChainStore::open(&path).unwrap();
        st.raw().execute("UPDATE blocks SET hash = ?1 WHERE height = 0", ["f".repeat(64)]).unwrap();
    }
    assert!(matches!(PersistentChain::open(&path, p.clone(), true, 0, NOW), Err(StoreError::WrongChain(_))));
    {
        let st = ChainStore::open(&path).unwrap();
        let g = artcoin_consensus::chain::Chain::new(p.clone(), true).genesis().hash.clone();
        st.raw().execute("UPDATE blocks SET hash = ?1 WHERE height = 0", [g]).unwrap();
    }
    // a stored block whose content was changed
    let st = ChainStore::open(&path).unwrap();
    let text: String = st.raw().query_row("SELECT data FROM blocks WHERE height = 7", [], |r| r.get(0)).unwrap();
    st.raw().execute("UPDATE blocks SET data = ?1 WHERE height = 7", [text.replacen("\"fee\": ", "\"fee\": 9", 1).replacen("\"amount\": ", "\"amount\": 9", 1)]).unwrap();
    st.raw().execute("UPDATE blocks SET data = ?1 WHERE height = 7", [text.replacen("\"nonce\": ", "\"nonce\": 1", 1)]).unwrap();
    drop(st);
    match PersistentChain::open(&path, p.clone(), true, 0, NOW) {
        Err(StoreError::CorruptBlock { height, .. }) => assert_eq!(height, 7),
        other => panic!("expected a corrupt block at 7, got {:?}", other.map(|c| c.height())),
    }
    cleanup(&path);
}

#[test]
fn reorgs_are_written_and_the_database_always_equals_the_main_chain() {
    let g = load("golden_forks.json");
    let mut reorgs = 0;
    for sc in g["scenarios"].as_array().unwrap().iter().take(12) {
        let p = Params::from_lookup(&|k| sc["params"].get(k).map(i)).unwrap();
        let path = tmp(&s(&sc["name"]));
        let mut pc = PersistentChain::open(&path, p.clone(), true, 3, NOW).unwrap();
        let mut last = None;
        for (n, st) in sc["steps"].as_array().unwrap().iter().enumerate() {
            let b = block_from_json(&st["block"].to_string()).unwrap();
            let out = pc.submit_block(&b, i(&st["bytes"]) as usize, i(&st["now"]));
            if let Ok(Outcome::Reorg { .. }) = out {
                reorgs += 1;
            }
            assert_eq!(pc.state_hash(), s(&st["state_hash"]), "{} step {n}", sc["name"]);
            // the database holds exactly the main chain
            let stored = pc.store().blocks_from(0).unwrap();
            let main = pc.fork().main_blocks();
            assert_eq!(stored.len(), main.len(), "{} step {n}", sc["name"]);
            for ((h, text), blk) in stored.iter().zip(main) {
                assert_eq!(*h, blk.index);
                assert_eq!(block_from_json(text).unwrap().hash, blk.hash);
            }
            last = Some((i(&st["height"]), s(&st["state_hash"])));
        }
        drop(pc);
        let pc = PersistentChain::open(&path, p, true, 3, NOW).unwrap();
        let (h, hash) = last.unwrap();
        assert_eq!((pc.height() as i128, pc.state_hash()), (h, hash), "{} after reopening", sc["name"]);
        // a snapshot of an abandoned branch must have been deleted by the reorg, not merely rejected later
        assert!(pc.report.snapshot_rejected.is_none(), "{}: stale snapshot survived a reorg: {:?}", sc["name"], pc.report);
        drop(pc);
        cleanup(&path);
    }
    assert!(reorgs >= 4, "the scenarios must contain reorganisations");
}

#[test]
fn a_damaged_block_below_a_valid_snapshot_is_still_found() {
    let g = load("golden_chain_a.json");
    let p = params(&g);
    let blocks = chain_blocks(&g);
    let path = tmp("below");
    let mut pc = PersistentChain::open(&path, p.clone(), true, 50, NOW).unwrap();
    for (b, now, _) in blocks.iter().take(120) {
        pc.submit_block(b, 1000, *now).unwrap();
    }
    assert_eq!(pc.store().load_snapshot().unwrap().unwrap().height, 100);
    // block 7 gets a different nonce: its hash no longer matches its content. The snapshot itself is intact.
    let text: String = pc.store().raw().query_row("SELECT data FROM blocks WHERE height = 7", [], |r| r.get(0)).unwrap();
    pc.store().raw().execute("UPDATE blocks SET data = ?1 WHERE height = 7", [text.replacen("\"nonce\": ", "\"nonce\": 1", 1)]).unwrap();
    drop(pc);
    match PersistentChain::open(&path, p.clone(), true, 50, NOW) {
        Err(StoreError::CorruptBlock { height, .. }) => assert_eq!(height, 7),
        other => panic!("the damaged block must be reported, got {:?}", other.map(|c| c.height())),
    }
    cleanup(&path);

    // the height stored next to the snapshot disagrees with the state inside it
    let path = tmp("height");
    let mut pc = PersistentChain::open(&path, p.clone(), true, 50, NOW).unwrap();
    for (b, now, _) in blocks.iter().take(120) {
        pc.submit_block(b, 1000, *now).unwrap();
    }
    pc.store().meta_set("rs_snapshot_height", "99").unwrap();
    drop(pc);
    let pc = PersistentChain::open(&path, p, true, 50, NOW).unwrap();
    assert!(pc.report.snapshot_rejected.is_some());
    assert_eq!((pc.height(), pc.state_hash()), (120, blocks[119].2.clone()));
    drop(pc);
    cleanup(&path);
}


#[test]
fn a_stored_block_that_does_not_link_to_its_parent_is_refused() {
    use artcoin_consensus::codec::block_to_json;
    let g = load("golden_chain_a.json");
    let p = params(&g);
    let blocks = chain_blocks(&g);
    let path = tmp("link");
    let mut pc = PersistentChain::open(&path, p.clone(), true, 0, NOW).unwrap();
    for (b, now, _) in blocks.iter().take(20) {
        pc.submit_block(b, 1000, *now).unwrap();
    }
    drop(pc);
    // block 7 now claims another parent, and its hash is recomputed so the block is internally consistent
    let st = ChainStore::open(&path).unwrap();
    let text: String = st.raw().query_row("SELECT data FROM blocks WHERE height = 7", [], |r| r.get(0)).unwrap();
    let mut b = block_from_json(&text).unwrap();
    b.previous_hash = "ab".repeat(32);
    // re-mine it, so the only thing wrong with the block is its parent (a valid side block, not a failed one)
    loop {
        b.nonce += 1;
        b.hash = b.compute_hash();
        if artcoin_consensus::difficulty::meets_difficulty(&b.hash, b.difficulty) {
            break;
        }
    }
    st.raw().execute("UPDATE blocks SET data = ?1, hash = ?2 WHERE height = 7", [block_to_json(&b), b.hash.clone()]).unwrap();
    drop(st);
    match PersistentChain::open(&path, p, true, 0, NOW) {
        Err(StoreError::CorruptBlock { height, .. }) => assert_eq!(height, 7),
        other => panic!("expected a corrupt block at 7, got {:?}", other.map(|c| c.height())),
    }
    cleanup(&path);
}
