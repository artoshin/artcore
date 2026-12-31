//! Conformance suite: the Rust core must reproduce EVERY value of the reference vectors
//! produced by the Python implementation (tools/gen_*_vectors.py). No Python needed to run it.

use artcoin_consensus::difficulty as d;
use artcoin_consensus::models::{merkle_root, Block, Transaction};
use artcoin_consensus::params::Params;
use artcoin_consensus::registry_math::{pay_int, Delegations, ValidatorRec};
use artcoin_consensus::utxo::UtxoSet;
use artcoin_consensus::poaw;
use artcoin_crypto as crypto;
use num_bigint::BigUint;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

fn load(name: &str) -> Value {
    let path = format!("{}/../vectors/{}", env!("CARGO_MANIFEST_DIR"), name);
    let text = std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}"));
    serde_json::from_str(&text).unwrap()
}

fn big(v: &Value) -> BigUint {
    BigUint::parse_bytes(v.as_str().unwrap().as_bytes(), 16).unwrap()
}
fn i(v: &Value) -> i128 {
    v.as_i64().map(|x| x as i128).or_else(|| v.as_u64().map(|x| x as i128)).unwrap()
}
fn s(v: &Value) -> String {
    v.as_str().unwrap().to_string()
}

fn tx_from(v: &Value) -> Transaction {
    Transaction {
        sender: s(&v["sender"]),
        recipient: s(&v["recipient"]),
        amount: i(&v["amount"]),
        fee: i(&v["fee"]),
        nonce: i(&v["nonce"]),
        timestamp: i(&v["timestamp"]),
        tx_type: s(&v["tx_type"]),
        memo: s(&v["memo"]),
        signature: v.get("signature").map(s).unwrap_or_default(),
        public_key: v.get("public_key").map(s).unwrap_or_default(),
        chain_id: s(&v["chain_id"]),
    }
}

fn params(v: &Value) -> Params {
    Params {
        block_time: i(&v["block_time"]) as i64,
        asert_halflife: i(&v["halflife"]) as i64,
        stall_threshold: i(&v["stall_threshold"]) as i64,
        stall_step: i(&v["stall_step"]) as i64,
        min_difficulty_bits: i(&v["min_bits"]) as u32,
        ..Params::mainnet()
    }
}

#[test]
fn mainnet_params_match_the_vector_params() {
    let c = load("consensus_vectors.json");
    let p = params(&c["params"]);
    let m = Params::mainnet();
    assert_eq!(
        (p.block_time, p.asert_halflife, p.stall_threshold, p.stall_step, p.min_difficulty_bits),
        (m.block_time, m.asert_halflife, m.stall_threshold, m.stall_step, m.min_difficulty_bits)
    );
}

#[test]
fn transactions() {
    let c = load("consensus_vectors.json");
    for case in c["tx_cases"].as_array().unwrap() {
        let t = tx_from(&case["tx"]);
        assert_eq!(t.signing_payload(), s(&case["payload"]));
        assert_eq!(t.tx_hash(), s(&case["hash"]));
        assert_eq!(t.size_bytes(), i(&case["size"]) as u128);
    }
    let spec = load("tx_hash_vectors.json");
    for v in spec["vectors"].as_array().unwrap() {
        let t = tx_from(&v["tx"]);
        assert_eq!(t.signing_payload(), s(&v["payload"]));
        assert_eq!(t.tx_hash(), s(&v["hash"]));
    }
}

#[test]
fn merkle_and_block_hash() {
    let c = load("consensus_vectors.json");
    for case in c["merkle_cases"].as_array().unwrap() {
        let hs: Vec<String> = case["hashes"].as_array().unwrap().iter().map(s).collect();
        assert_eq!(merkle_root(&hs), s(&case["root"]));
    }
    for case in c["block_hash_cases"].as_array().unwrap() {
        let b = Block {
            index: i(&case["index"]),
            previous_hash: s(&case["previous_hash"]),
            timestamp: i(&case["timestamp"]),
            nonce: i(&case["nonce"]),
            miner: s(&case["miner"]),
            difficulty: i(&case["difficulty"]),
            merkle_root: s(&case["merkle_root"]),
            ..Default::default()
        };
        assert_eq!(b.compute_hash(), s(&case["hash"]));
    }
}

#[test]
fn difficulty_functions() {
    let c = load("consensus_vectors.json");
    let p = params(&c["params"]);
    for case in c["compact_cases"].as_array().unwrap() {
        let t = big(&case["target_hex"]);
        let compact = d::target_to_compact(&t);
        assert_eq!(compact as i128, i(&case["compact"]));
        assert_eq!(d::compact_to_target(compact), big(&case["back_hex"]));
        assert_eq!(d::block_work(compact), big(&case["work_hex"]));
    }
    for case in c["scale_cases"].as_array().unwrap() {
        let out = d::scale_target(&big(&case["target_hex"]), i(&case["exp"]), &big(&case["max_hex"]));
        assert_eq!(out, big(&case["out_hex"]));
    }
    for case in c["bits_to_target"].as_array().unwrap() {
        assert_eq!(d::bits_to_target(i(&case["bits"]) as u32, &p), big(&case["target_hex"]));
    }
    for case in c["asert_cases"].as_array().unwrap() {
        let out = d::asert_target(&p, &big(&case["anchor_hex"]), i(&case["anchor_time"]),
                                  i(&case["prev_height"]), i(&case["prev_time"]));
        assert_eq!(out, big(&case["out_hex"]));
    }
    for case in c["stall_cases"].as_array().unwrap() {
        let out = d::stall_eased_target(&p, &big(&case["base_hex"]), i(&case["gap"]));
        assert_eq!(out, big(&case["out_hex"]));
    }
}

#[test]
fn addresses_and_signatures() {
    let c = load("consensus_vectors.json");
    for case in c["address_cases"].as_array().unwrap() {
        let a = crypto::derive_address(&s(&case["pubkey"])).unwrap();
        assert_eq!(a, s(&case["address"]));
        assert!(crypto::is_valid_address(&a));
    }
    for case in c["signature_cases"].as_array().unwrap() {
        let r = crypto::verify_signature(&s(&case["pub"]), &s(&case["sig"]), &s(&case["msg"]));
        let want_ok = case["ok"].as_bool().unwrap();
        assert_eq!(r.is_ok(), want_ok, "{case}");
        if !want_ok {
            assert_eq!(r.unwrap_err().message(), s(&case["why"]), "{case}");
        }
    }
}

#[test]
fn rescue_keys_match_python() {
    use artcoin_crypto::rescue;
    let c = load("consensus_vectors.json");
    let cases = c["rescue_cases"].as_array().unwrap();
    assert!(!cases.is_empty());
    for case in cases {
        let ent = hex::decode(s(&case["entropy"])).unwrap();
        let acct = i(&case["account"]) as u32;
        let pk = rescue::public_key(&rescue::master_secret(&ent, acct).unwrap());
        assert_eq!(hex::encode(&pk), s(&case["public_key"]));
        assert_eq!(hex::encode(rescue::commitment(&ent, acct).unwrap()), s(&case["commitment"]));
        let msg = hex::decode(s(&case["message"])).unwrap();
        let sig = hex::decode(s(&case["signature"])).unwrap();
        assert!(rescue::verify(&pk, &msg, &sig));
        let mut other = msg.clone();
        other.push(1);
        assert!(!rescue::verify(&pk, &other, &sig));
    }
}

#[test]
fn utxo_replay_matches_python() {
    let c = load("consensus_vectors.json");
    let mut u = UtxoSet::new();
    u.set_maturity(i(&c["maturity"])); // minted outputs are locked: the random spends exercise the rule
    for blk in c["utxo_replay"].as_array().unwrap() {
        let txs = blk["txs"].as_array().unwrap().iter().map(tx_from).collect();
        u.process_block(&Block { index: i(&blk["index"]), transactions: txs, ..Default::default() });
        let want: Vec<(String, i128, String, i128, i128)> = blk["unspent"]
            .as_array()
            .unwrap()
            .iter()
            .map(|r| (s(&r[0]), i(&r[1]), s(&r[2]), i(&r[3]), i(&r[4])))
            .collect();
        assert_eq!(u.unspent_sorted(), want, "block {}", blk["index"]);
        assert_eq!(u.total_supply(), i(&blk["supply"]));
        for (o, b) in blk["balances"].as_object().unwrap() {
            assert_eq!(u.get_balance(o), i(b));
        }
        let next = i(&blk["index"]) + 1;
        for (o, b) in blk["immature"].as_object().unwrap() {
            assert_eq!(u.immature(o, next), i(b), "immature {o} after block {}", blk["index"]);
        }
        for (o, b) in blk["spendable"].as_object().unwrap() {
            assert_eq!(u.get_spendable(o, next), i(b), "spendable {o} after block {}", blk["index"]);
        }
    }
}

#[test]
fn registry_payouts() {
    let c = load("consensus_vectors.json");
    for case in c["pay_cases"].as_array().unwrap() {
        let mut vs: BTreeMap<String, ValidatorRec> = BTreeMap::new();
        for (a, t) in case["validators"].as_object().unwrap() {
            let t = t.as_array().unwrap();
            vs.insert(a.clone(), ValidatorRec {
                stake_sat: i(&t[0]) as u64, nft_boost: i(&t[1]) as u64, ema_bond_sat: i(&t[2]) as u64,
                reputation_pm: i(&t[3]) as i64, commission_bps: i(&t[4]) as u64, total_earned_sat: i(&t[5]) as u64,
            });
        }
        let mut dels: Delegations = BTreeMap::new();
        for (v, m) in case["delegations"].as_object().unwrap() {
            for (st, amt) in m.as_object().unwrap() {
                dels.entry(v.clone()).or_default().insert(st.clone(), i(amt) as u64);
            }
        }
        let mut rewards: BTreeMap<String, u64> = case["staker_rewards"].as_object().unwrap()
            .iter().map(|(k, v)| (k.clone(), i(v) as u64)).collect();
        let weights: BTreeMap<String, u128> = case["weights"].as_object().unwrap()
            .iter().map(|(k, v)| (k.clone(), s(v).parse().unwrap())).collect();
        for (a, w) in &weights {
            assert_eq!(vs[a].weight().unwrap(), *w);
        }
        let only: Option<BTreeSet<String>> = case["only"].as_array()
            .map(|a| a.iter().map(s).collect());
        let total_w: u128 = s(&case["total_w"]).parse().unwrap();
        let paid = pay_int(i(&case["pool"]) as u64, &weights, total_w, only.as_ref(), &mut vs, &dels, &mut rewards).unwrap();
        assert_eq!(paid as i128, i(&case["paid"]));
        for (a, e) in case["earned"].as_object().unwrap() {
            assert_eq!(vs[a].total_earned_sat as i128, i(e));
        }
        let want: BTreeMap<String, u64> = case["rewards_after"].as_object().unwrap()
            .iter().map(|(k, v)| (k.clone(), i(v) as u64)).filter(|(_, v)| *v != 0).collect();
        let got: BTreeMap<String, u64> = rewards.into_iter().filter(|(_, v)| *v != 0).collect();
        assert_eq!(got, want);
    }
}

#[test]
fn poaw_reference_vectors() {
    let v = load("poaw_vectors.json");
    let tbl = |k: &str| -> Vec<u64> { v[k].as_array().unwrap().iter().map(|x| x.as_u64().unwrap()).collect() };
    // component tables (index -> score)
    let sym = tbl("symmetry_by_hits");
    let ent = tbl("entropy_by_distinct");
    let bal = tbl("balance_by_sum");
    let har = tbl("harmony_by_diffsum");
    assert_eq!((sym.len(), ent.len(), bal.len(), har.len()), (257, 17, 3841, 7201));
    for (k, want) in sym.iter().enumerate() {
        assert_eq!(artcoin_primitives::round_div(k as u128 * 10_000, 256) as u64, *want);
    }
    for case in v["total_cases"].as_array().unwrap() {
        let c: Vec<u64> = case.as_array().unwrap().iter().map(|x| x.as_u64().unwrap()).collect();
        assert_eq!(poaw::total_q(c[0], c[1], c[2], c[3]), c[4]);
    }
    for case in v["rarity_boundary_cases"].as_array().unwrap() {
        let (r, b) = poaw::nft_rarity_q(case[0].as_u64().unwrap(), case[1].as_u64().unwrap());
        assert_eq!((r, b), (case[2].as_str().unwrap(), case[3].as_u64().unwrap()));
    }
    for case in v["hash_cases"].as_array().unwrap() {
        let got = poaw::aesthetic_score_q(case[0].as_str().unwrap()).unwrap();
        let want: Vec<u64> = case.as_array().unwrap()[1..].iter().map(|x| x.as_u64().unwrap()).collect();
        assert_eq!(vec![got.0, got.1, got.2, got.3, got.4], want, "{}", case[0]);
        // the table lookups used by the spec must agree with the closed forms
        let g = poaw::hash_to_grid(case[0].as_str().unwrap()).unwrap();
        let hits_total: u64 = g.iter().flatten().map(|&c| c as u64).sum();
        assert_eq!(bal[hits_total as usize], got.2);
    }
}

#[test]
fn nft_tables() {
    use artcoin_consensus::nft_ops::{merge_fee, merge_needed, rarity_boost, RARITY_ORDER};
    let c = load("consensus_vectors.json");
    let t = &c["nft_tables"];
    let order: Vec<String> = t["order"].as_array().unwrap().iter().map(s).collect();
    assert_eq!(order, RARITY_ORDER.to_vec());
    for r in RARITY_ORDER {
        assert_eq!(rarity_boost(r) as i128, i(&t["boost"][r]), "boost {r}");
        assert_eq!(merge_needed(r) as i128, i(&t["needed"][r]), "needed {r}");
        assert_eq!(merge_fee(r) as i128, i(&t["fee"][r]), "fee {r}");
    }
}
