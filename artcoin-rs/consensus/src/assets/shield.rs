//! Native shield pool: the Rust twin of `artcoin/core/shield.py` (see docs/22-shield-pool.md).
//!
//! `shield_deposit` locks one denomination of ART in custody and records a one-time public key; `shield_withdraw`
//! pays a denomination out with a linkable ring signature (artcoin_crypto::ring) over RING_SIZE notes, and records the
//! key image as the nullifier. State lives in one flat table (`AssetState::shield`), keys exactly as in Python:
//!   c:<denom> deposits, s:<denom> withdrawals, n:<denom>:<i> pk hex, p:<pk> 1, k:<image> block index of the spend.

use super::*;
use artcoin_crypto::{ring, sha256};
use artcoin_primitives::json;

pub const RING_SIZE: usize = 16;
pub const DENOMS: [i128; 5] = [ARTOSHI, 10 * ARTOSHI, 100 * ARTOSHI, 1_000 * ARTOSHI, 10_000 * ARTOSHI];
const DOM_MSG: &[u8] = b"artcoin-shield-withdraw-v1";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Val {
    Int(i128),
    Str(String),
}

/// notes ever deposited / withdrawn in a denomination (the cap counts the difference)
pub fn count(st: &AssetState, denom: i128) -> i128 {
    get_int(st, &format!("c:{denom}"))
}
pub fn spent(st: &AssetState, denom: i128) -> i128 {
    get_int(st, &format!("s:{denom}"))
}

fn get_int(st: &AssetState, k: &str) -> i128 {
    match st.shield.get(k) {
        Some(Val::Int(n)) => *n,
        _ => 0,
    }
}

/// Lowercase hex of exactly `n` bytes (Python `_hex`).
pub(super) fn hex_bytes(v: Option<&str>, n: usize) -> Option<Vec<u8>> {
    let s = v?;
    if s.len() != n * 2 || !s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
        return None;
    }
    hex::decode(s).ok()
}

pub fn deposit_amount(d: &M) -> Option<i128> {
    int(d, "denom").filter(|x| DENOMS.contains(x))
}

/// The 32 bytes a withdrawal signature commits to (Python `withdraw_message`).
pub fn withdraw_message(chain_id: &str, denom: i128, to: &str, rfee: i128, relayer: &str) -> [u8; 32] {
    let payload = format!("[{},{},{},{},{}]", json::string(chain_id), denom, json::string(to), rfee, json::string(relayer));
    let mut buf = DOM_MSG.to_vec();
    buf.extend_from_slice(payload.as_bytes());
    sha256(&buf)
}

pub fn shield_deposit(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["denom", "pk"], &[]) {
        bad!("Invalid shield_deposit payload");
    }
    let denom = match int(d, "denom") {
        Some(x) if DENOMS.contains(&x) => x,
        _ => bad!("Invalid shield denomination"),
    };
    let pk = text(d, "pk");
    match hex_bytes(pk, 33) {
        Some(b) if ring::parse_point(&b).is_some() => {}
        _ => bad!("Invalid shield note key"),
    }
    let pk = pk.unwrap().to_string();
    if st.shield.contains_key(&format!("p:{pk}")) {
        bad!("Shield note key already used");
    }
    if let Some(room) = tx.private_room {
        if denom > room {
            bad!(super::cap::SHIELD_CAP_MESSAGE);
        }
    }
    let count = get_int(st, &format!("c:{denom}"));
    st.shield.insert(format!("n:{denom}:{count}"), Val::Str(pk.clone()));
    st.shield.insert(format!("p:{pk}"), Val::Int(1));
    st.shield.insert(format!("c:{denom}"), Val::Int(count + 1));
    st.add_custody_art(denom);
    Ok(())
}

pub fn shield_withdraw(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["denom", "ring", "image", "to", "rfee", "c0", "s"], &[]) {
        bad!("Invalid shield_withdraw payload");
    }
    let denom = match int(d, "denom") {
        Some(x) if DENOMS.contains(&x) => x,
        _ => bad!("Invalid shield denomination"),
    };
    let count = get_int(st, &format!("c:{denom}"));
    let spent = get_int(st, &format!("s:{denom}"));
    if spent >= count {
        bad!("Shield pool is empty");
    }
    // the ring is every note of a small pool, RING_SIZE of a big one; never the sender's choice
    // (rules v16: notes before `first` were all spent, the pool was empty once: they hide nothing)
    let first = get_int(st, &format!("f:{denom}"));
    let n = (RING_SIZE as i128).min(count - first) as usize;
    let ring_v = match d.get("ring") {
        Some(PyJson::Arr(a)) if a.len() == n => a,
        _ => bad!("Invalid shield ring"),
    };
    let mut idx: Vec<i128> = Vec::with_capacity(n);
    for x in ring_v {
        match x.as_int() {
            Some(i) if i >= 0 => idx.push(i),
            _ => bad!("Invalid shield ring"),
        }
    }
    if idx.windows(2).any(|w| w[0] >= w[1]) {
        bad!("Shield ring must be strictly ascending");
    }
    if n > 0 && idx[0] < first {
        bad!("Shield ring uses a note from before the pool was last empty");
    }
    if n > 0 && idx[n - 1] >= count {
        bad!("Shield ring refers to a note that does not exist");
    }
    let rfee = match int(d, "rfee") {
        Some(r) if (0..denom).contains(&r) => r,
        _ => bad!("Invalid relayer fee"),
    };
    let to = text(d, "to");
    if !valid_holder(to) {
        bad!("Invalid shield recipient");
    }
    let to = to.unwrap();
    let image_hex = text(d, "image");
    let image = match hex_bytes(image_hex, 33) {
        Some(b) if ring::parse_point(&b).is_some() => b,
        _ => bad!("Invalid key image"),
    };
    let image_hex = image_hex.unwrap().to_string();
    if st.shield.contains_key(&format!("k:{image_hex}")) {
        bad!("Shield note already spent");
    }
    let c0: [u8; 32] = match hex_bytes(text(d, "c0"), 32) {
        Some(b) => b.try_into().unwrap(),
        None => bad!("Invalid shield signature"),
    };
    let s_v = match d.get("s") {
        Some(PyJson::Arr(a)) if a.len() == n => a,
        _ => bad!("Invalid shield signature"),
    };
    let mut sigs: Vec<[u8; 32]> = Vec::with_capacity(n);
    for x in s_v {
        match hex_bytes(x.as_str(), 32) {
            Some(b) => sigs.push(b.try_into().unwrap()),
            None => bad!("Invalid shield signature"),
        }
    }
    let mut pks: Vec<Vec<u8>> = Vec::with_capacity(n);
    for i in &idx {
        match st.shield.get(&format!("n:{denom}:{i}")) {
            Some(Val::Str(pk)) => pks.push(hex::decode(pk).unwrap()),
            _ => bad!("Shield ring refers to a note that does not exist"),
        }
    }
    let msg = withdraw_message(tx.chain_id, denom, to, rfee, tx.sender);
    if !ring::verify(&pks, &msg, &image, &c0, &sigs) {
        bad!("Invalid shield ring signature");
    }
    st.shield.insert(format!("k:{image_hex}"), Val::Int(tx.block_index));
    st.shield.insert(format!("s:{denom}"), Val::Int(spent + 1));
    if spent + 1 == count && tx.v16 {
        st.shield.insert(format!("f:{denom}"), Val::Int(count));
    }
    st.add_custody_art(-denom);
    pay_delayed(out, tx, to, denom - rfee); // unshield: spendable after UNSHIELD_DELAY blocks
    pay_delayed(out, tx, tx.sender, rfee);
    Ok(())
}

/// ART the pool holds according to the shield table.
pub fn custody_total(st: &AssetState) -> i128 {
    DENOMS.iter().map(|d| (get_int(st, &format!("c:{d}")) - get_int(st, &format!("s:{d}"))) * d).sum()
}

pub fn check_invariants(st: &AssetState, errs: &mut Vec<String>) {
    for d in DENOMS {
        let (c, s) = (get_int(st, &format!("c:{d}")), get_int(st, &format!("s:{d}")));
        if s > c {
            errs.push(format!("shield {d}: more withdrawals than deposits"));
        }
        for i in 0..c {
            if !st.shield.contains_key(&format!("n:{d}:{i}")) {
                errs.push(format!("shield {d}: note {i} missing"));
            }
        }
    }
    let notes = st.shield.keys().filter(|k| k.starts_with("n:")).count();
    let keys = st.shield.keys().filter(|k| k.starts_with("p:")).count();
    if notes != keys {
        errs.push("shield: note count != key marks".into());
    }
    let images = st.shield.keys().filter(|k| k.starts_with("k:")).count() as i128;
    if images != DENOMS.iter().map(|d| get_int(st, &format!("s:{d}"))).sum::<i128>() {
        errs.push("shield: key images != withdrawals".into());
    }
}
