//! Shielded staking pools: the Rust twin of `artcoin/core/spool.py` (see docs/24-shielded-staking.md).
//!
//! State lives in one flat table (`AssetState::spool`, keys exactly as in Python):
//!   pools / streaming  "V1,V2,.." (sorted)       s:V shares   a:V principal   r:V reserve   t:V stream still to come   l:V stream blocks left
//!   c:V:D notes ever created   m:V:D live notes   n:V:D:i pk   p:pk 1   k:image block index of the spend

use super::shield::{hex_bytes, Val, RING_SIZE};
use super::*;
use artcoin_crypto::{ring, sha256};
use artcoin_primitives::json;

pub const DENOMS: [i128; 5] = [1, 10, 100, 1_000, 10_000];
pub const INITIAL_PRICE: i128 = 1_000_000;      // 0.01 ART per share in a new pool (`C.SPOOL_INITIAL_PRICE`)
/// rules v16: a deposit may carry up to this many times the price of its shares now (`C.SPOOL_BUDGET_MAX`)
pub const BUDGET_MAX: i128 = 10;
const DOM_MSG: &[u8] = b"artcoin-spool-v1";

fn gi(st: &AssetState, k: &str) -> i128 {
    match st.spool.get(k) {
        Some(Val::Int(n)) => *n,
        _ => 0,
    }
}

fn put(st: &mut AssetState, k: String, v: i128) {
    st.spool.insert(k, Val::Int(v));
}

fn names(st: &AssetState, key: &str) -> Vec<String> {
    match st.spool.get(key) {
        Some(Val::Str(s)) if !s.is_empty() => s.split(',').map(|x| x.to_string()).collect(),
        _ => vec![],
    }
}

fn set_names(st: &mut AssetState, key: &str, list: &std::collections::BTreeSet<String>) {
    st.spool.insert(key.to_string(), Val::Str(list.iter().cloned().collect::<Vec<_>>().join(",")));
}

fn add_name(st: &mut AssetState, key: &str, v: &str) {
    let mut set: std::collections::BTreeSet<String> = names(st, key).into_iter().collect();
    set.insert(v.to_string());
    set_names(st, key, &set);
}

fn remove_name(st: &mut AssetState, key: &str, v: &str) {
    let mut set: std::collections::BTreeSet<String> = names(st, key).into_iter().collect();
    set.remove(v);
    if !set.is_empty() || st.spool.contains_key(key) {
        set_names(st, key, &set);
    }
}

pub fn price(st: &AssetState, v: &str) -> i128 {
    let s = gi(st, &format!("s:{v}"));
    if s <= 0 {
        return INITIAL_PRICE;
    }
    ((gi(st, &format!("a:{v}")) + gi(st, &format!("r:{v}"))) / s).max(1)
}

/// the validators that have a pool, and the principal a pool holds (input of the private-custody cap)
pub fn names_of_pools(st: &AssetState) -> Vec<String> {
    names(st, "pools")
}
pub fn principal(st: &AssetState, v: &str) -> i128 {
    gi(st, &format!("a:{v}"))
}
/// rewards already streamed into the pool (paid out minted on withdrawal) and rewards still to stream in (v4 custody cap)
pub fn reserve(st: &AssetState, v: &str) -> i128 {
    gi(st, &format!("r:{v}"))
}
pub fn streaming(st: &AssetState, v: &str) -> i128 {
    gi(st, &format!("t:{v}"))
}

/// ART of deposits that wait to join (rules v16)
pub fn waiting_art(st: &AssetState, v: &str) -> i128 {
    gi(st, &format!("x:{v}"))
}

/// Rules v16 (`spool.entry_price`): what a NEW share costs, the rewards still to stream included, rounded up.
pub fn entry_price(st: &AssetState, v: &str) -> i128 {
    let s = gi(st, &format!("s:{v}"));
    if s <= 0 {
        return INITIAL_PRICE;
    }
    let value = gi(st, &format!("a:{v}")) + gi(st, &format!("r:{v}")) + gi(st, &format!("t:{v}"));
    ((value + s - 1) / s).max(1)
}

/// Store a counter; a zero is not kept.
fn put0(st: &mut AssetState, k: String, v: i128) {
    if v != 0 {
        put(st, k, v);
    } else {
        st.spool.remove(&k);
    }
}

/// Artoshi the pool of validator `v` is worth (shares x price, and the deposits waiting to join): its stake as far as the per-validator cap is concerned.
pub fn pool_value(st: &AssetState, v: &str) -> i128 {
    gi(st, &format!("s:{v}")) * price(st, v) + waiting_art(st, v)
}

/// {validator: pool value} for every pool (input of the stake cap).
pub fn pool_values(st: &AssetState) -> BTreeMap<String, i128> {
    names(st, "pools").into_iter().map(|v| (v.clone(), pool_value(st, &v))).collect()
}

/// {validator: (shares, price)} of the pools that hold shares (taken at every epoch boundary).
pub fn pool_snapshot(st: &AssetState) -> BTreeMap<String, (i128, i128)> {
    names(st, "pools")
        .into_iter()
        .map(|v| {
            // (rules v16) deposits waiting now are active a few blocks later, for all of the next epoch
            let e = (gi(st, &format!("s:{v}")) + gi(st, &format!("y:{v}")), price(st, &v));
            (v, e)
        })
        .filter(|(_, e)| e.0 > 0)
        .collect()
}

/// Rules v16, at an epoch's last block: remember how many waiting shares count from the next epoch on.
pub fn mark_waiting(st: &mut AssetState, block_index: i128, epoch_blocks: i128) {
    if (block_index + 1) % epoch_blocks == 0 {
        for v in names(st, "pools") {
            let y = gi(st, &format!("y:{v}"));
            put0(st, format!("g:{v}"), y);
        }
    }
}

/// Rules v16 (`spool.activate_deposits`): the deposits made up to block `boundary` (the settled epoch's last) become active, all at
/// one price per pool; a budget that is too small or a validator that left: the deposit comes back. -> [(address, artoshi)] to pay back.
pub fn activate_deposits(st: &mut AssetState, boundary: i128, live: &BTreeSet<String>) -> Vec<(String, i128)> {
    let mut refunds = vec![];
    let mut prices: BTreeMap<String, i128> = BTreeMap::new();
    let mut failed: BTreeSet<String> = BTreeSet::new();
    let (start, end) = (gi(st, "qd"), gi(st, "qc"));
    let mut i = start;
    while i < end {
        let q = match st.spool.get(&format!("q:{i}")) {
            Some(Val::Str(s)) => s.clone(),
            _ => panic!("spool: queue entry {i} missing"),
        };
        let f: Vec<&str> = q.split('|').collect();
        let (v, pk, sender) = (f[0], f[2], f[3]);
        let num = |k: usize| f[k].parse::<i128>().expect("spool: queue entry");
        let (denom, amount) = (num(1), num(4));
        if num(5) > boundary {
            break;
        }
        let price = match prices.get(v) {
            Some(p) => *p,
            None => {
                let p = entry_price(st, v);
                prices.insert(v.to_string(), p);
                p
            }
        };
        st.spool.remove(&format!("q:{i}"));
        i += 1;
        let (x, y) = (gi(st, &format!("x:{v}")) - amount, gi(st, &format!("y:{v}")) - denom);
        put0(st, format!("x:{v}"), x);
        put0(st, format!("y:{v}"), y);
        let need = denom * price;
        let back = if live.contains(v) && need <= amount {
            put(st, format!("s:{v}"), gi(st, &format!("s:{v}")) + denom);
            put(st, format!("a:{v}"), gi(st, &format!("a:{v}")) + need);
            put(st, format!("m:{v}:{denom}"), gi(st, &format!("m:{v}:{denom}")) + 1);
            append_note(st, v, denom, pk);
            amount - need
        } else {
            st.spool.remove(&format!("p:{pk}"));
            failed.insert(v.to_string());
            amount
        };
        if back > 0 {
            st.add_custody_art(-back);
            refunds.push((sender.to_string(), back));
        }
    }
    if i != start {
        put(st, "qd".into(), i);
    }
    for v in names(st, "pools") {
        put0(st, format!("g:{v}"), 0);
    }
    for v in failed {
        let now = gi(st, &format!("s:{v}"));
        let low = if st.spool.contains_key(&format!("w:{v}")) { gi(st, &format!("w:{v}")).min(now) } else { now };
        put(st, format!("w:{v}"), low);
    }
    refunds
}

/// Rules v16: what a pool without shares still had to stream (goes back to the validator pool of the running epoch).
pub fn return_orphans(st: &mut AssetState) -> i128 {
    let mut total = 0;
    for v in names(st, "streaming") {
        if gi(st, &format!("s:{v}")) <= 0 {
            total += gi(st, &format!("t:{v}"));
            put(st, format!("t:{v}"), 0);
            put(st, format!("l:{v}"), 0);
            remove_name(st, "streaming", &v);
        }
    }
    total
}

pub fn refund_key(block_index: i128, i: usize) -> String {
    sha256_hex(format!("spoolrefund:{block_index}:{i}").as_bytes())
}

/// Rules v15 (`spool.take_low`): fewest shares every pool somebody left held since the epoch began, forgotten at the epoch's last block.
pub fn take_low(st: &mut AssetState, block_index: i128, epoch_blocks: i128) -> BTreeMap<String, i128> {
    let mut out = BTreeMap::new();
    if (block_index + 1) % epoch_blocks != 0 {
        return out;
    }
    for v in names(st, "pools") {
        if let Some(Val::Int(n)) = st.spool.remove(&format!("w:{v}")) {
            out.insert(v, n);
        }
    }
    out
}

/// The 32 bytes a withdrawal / transfer signature commits to (Python `message`).
pub fn message(chain_id: &str, kind: &str, validator: &str, denom: i128, target: &str, rfee: i128, relayer: &str) -> [u8; 32] {
    let payload = format!(
        "[{},{},{},{},{},{},{}]",
        json::string(chain_id),
        json::string(kind),
        json::string(validator),
        denom,
        json::string(target),
        rfee,
        json::string(relayer)
    );
    let mut buf = DOM_MSG.to_vec();
    buf.extend_from_slice(payload.as_bytes());
    sha256(&buf)
}

pub fn deposit_amount(st: &AssetState, d: &M, v16: bool) -> Option<i128> {
    let denom = int(d, "denom").filter(|x| DENOMS.contains(x))?;
    let v = text(d, "validator")?;
    Some(denom * if v16 { entry_price(st, v) } else { price(st, v) })
}

fn note_ok(st: &AssetState, pk: Option<&str>) -> Result<String, &'static str> {
    match hex_bytes(pk, 33) {
        Some(b) if ring::parse_point(&b).is_some() => {}
        _ => return Err("Invalid pool note key"),
    }
    let pk = pk.unwrap().to_string();
    if st.spool.contains_key(&format!("p:{pk}")) {
        return Err("Pool note key already used");
    }
    Ok(pk)
}

fn append_note(st: &mut AssetState, v: &str, denom: i128, pk: &str) {
    let count = gi(st, &format!("c:{v}:{denom}"));
    st.spool.insert(format!("n:{v}:{denom}:{count}"), Val::Str(pk.to_string()));
    put(st, format!("p:{pk}"), 1);
    put(st, format!("c:{v}:{denom}"), count + 1);
}

pub fn spool_deposit(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["validator", "denom", "pk"], &[]) {
        bad!("Invalid spool_deposit payload");
    }
    let denom = match int(d, "denom") {
        Some(x) if DENOMS.contains(&x) => x,
        _ => bad!("Invalid pool denomination"),
    };
    let v = match text(d, "validator") {
        Some(v) if tx.live_validators.contains(v) => v.to_string(),
        _ => bad!("Validator is not available for staking"),
    };
    // the per-validator stake cap covers pool money too (None = no cap yet)
    if let Some(room) = tx.stake_room {
        if tx.amount > room {
            bad!("Validator is at its stake cap");
        }
    }
    let pk = match note_ok(st, text(d, "pk")) {
        Ok(pk) => pk,
        Err(e) => bad!(e),
    };
    if let Some(room) = tx.private_room {
        if tx.amount > room {
            bad!(super::cap::SPOOL_CAP_MESSAGE);
        }
    }
    if !names(st, "pools").contains(&v) {
        add_name(st, "pools", &v);
    }
    if tx.v16 {
        let i = gi(st, "qc");
        st.spool.insert(format!("q:{i}"), Val::Str(format!("{v}|{denom}|{pk}|{}|{}|{}", tx.sender, tx.amount, tx.block_index)));
        put(st, "qc".into(), i + 1);
        put(st, format!("p:{pk}"), 1); // the key is taken from now on
        put(st, format!("x:{v}"), gi(st, &format!("x:{v}")) + tx.amount);
        put(st, format!("y:{v}"), gi(st, &format!("y:{v}")) + denom);
        st.add_custody_art(tx.amount);
        return Ok(());
    }
    put(st, format!("s:{v}"), gi(st, &format!("s:{v}")) + denom);
    put(st, format!("a:{v}"), gi(st, &format!("a:{v}")) + tx.amount);
    put(st, format!("m:{v}:{denom}"), gi(st, &format!("m:{v}:{denom}")) + 1);
    append_note(st, &v, denom, &pk);
    st.add_custody_art(tx.amount);
    Ok(())
}

/// Ring, key image and signature of a withdraw / transfer. -> the key image (hex) or an error.
fn ring_and_sig(st: &AssetState, d: &M, v: &str, denom: i128, msg: [u8; 32]) -> Result<String, &'static str> {
    let count = gi(st, &format!("c:{v}:{denom}"));
    if gi(st, &format!("m:{v}:{denom}")) <= 0 {
        return Err("Pool has no such note");
    }
    let first = gi(st, &format!("f:{v}:{denom}"));
    let n = (RING_SIZE as i128).min(count - first) as usize;
    let ring_v = match d.get("ring") {
        Some(PyJson::Arr(a)) if a.len() == n => a,
        _ => return Err("Invalid pool ring"),
    };
    let mut idx: Vec<i128> = Vec::with_capacity(n);
    for x in ring_v {
        match x.as_int() {
            Some(i) if i >= 0 => idx.push(i),
            _ => return Err("Invalid pool ring"),
        }
    }
    if idx.windows(2).any(|w| w[0] >= w[1]) {
        return Err("Pool ring must be strictly ascending");
    }
    if idx[0] < first {
        return Err("Pool ring uses a note from before the pool was last empty");
    }
    if idx[n - 1] >= count {
        return Err("Pool ring refers to a note that does not exist");
    }
    let image_hex = text(d, "image");
    let image = match hex_bytes(image_hex, 33) {
        Some(b) if ring::parse_point(&b).is_some() => b,
        _ => return Err("Invalid key image"),
    };
    let image_hex = image_hex.unwrap().to_string();
    if st.spool.contains_key(&format!("k:{image_hex}")) {
        return Err("Pool note already spent");
    }
    let c0: [u8; 32] = match hex_bytes(text(d, "c0"), 32) {
        Some(b) => b.try_into().unwrap(),
        None => return Err("Invalid pool signature"),
    };
    let s_v = match d.get("s") {
        Some(PyJson::Arr(a)) if a.len() == n => a,
        _ => return Err("Invalid pool signature"),
    };
    let mut sigs: Vec<[u8; 32]> = Vec::with_capacity(n);
    for x in s_v {
        match hex_bytes(x.as_str(), 32) {
            Some(b) => sigs.push(b.try_into().unwrap()),
            None => return Err("Invalid pool signature"),
        }
    }
    let mut pks: Vec<Vec<u8>> = Vec::with_capacity(n);
    for i in &idx {
        match st.spool.get(&format!("n:{v}:{denom}:{i}")) {
            Some(Val::Str(pk)) => pks.push(hex::decode(pk).unwrap()),
            _ => return Err("Pool ring refers to a note that does not exist"),
        }
    }
    if !ring::verify(&pks, &msg, &image, &c0, &sigs) {
        return Err("Invalid pool ring signature");
    }
    Ok(image_hex)
}

pub fn spool_withdraw(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["validator", "denom", "ring", "image", "to", "rfee", "c0", "s"], &[]) {
        bad!("Invalid spool_withdraw payload");
    }
    let v = match text(d, "validator") {
        Some(v) => v.to_string(),
        None => bad!("Invalid pool denomination"),
    };
    let denom = match int(d, "denom") {
        Some(x) if DENOMS.contains(&x) => x,
        _ => bad!("Invalid pool denomination"),
    };
    let shares = gi(st, &format!("s:{v}"));
    if shares < denom {
        bad!("Pool is empty");
    }
    let to = text(d, "to");
    if !valid_holder(to) {
        bad!("Invalid pool recipient");
    }
    let to = to.unwrap().to_string();
    let a = gi(st, &format!("a:{v}"));
    let r = gi(st, &format!("r:{v}"));
    let principal = denom * a / shares;
    let reward = denom * r / shares;
    let rfee = match int(d, "rfee") {
        Some(x) if (0..=principal).contains(&x) => x,
        _ => bad!("Invalid relayer fee"),
    };
    let image = match ring_and_sig(st, d, &v, denom, message(tx.chain_id, "withdraw", &v, denom, &to, rfee, tx.sender)) {
        Ok(i) => i,
        Err(e) => bad!(e),
    };
    put(st, format!("k:{image}"), tx.block_index);
    let live = gi(st, &format!("m:{v}:{denom}")) - 1;
    put(st, format!("m:{v}:{denom}"), live);
    if live == 0 && tx.v16 {
        let c = gi(st, &format!("c:{v}:{denom}"));
        put(st, format!("f:{v}:{denom}"), c);
    }
    put(st, format!("s:{v}"), shares - denom);
    if tx.block_index >= tx.low_height {
        let now = shares - denom + gi(st, &format!("g:{v}")); // (g: about to become active, already counted at the epoch's start)
        let low = if st.spool.contains_key(&format!("w:{v}")) { gi(st, &format!("w:{v}")).min(now) } else { now };
        put(st, format!("w:{v}"), low);
    }
    put(st, format!("a:{v}"), a - principal);
    put(st, format!("r:{v}"), r - reward);
    st.add_custody_art(-principal);
    pay_delayed(out, tx, &to, principal - rfee); // unshield: spendable after UNSHIELD_DELAY blocks
    pay_delayed(out, tx, tx.sender, rfee);
    if reward > 0 {
        // rewards are minted here, like a claim (supply cap + COINBASE_MATURITY apply)
        let key = sha256_hex(format!("spoolmint:{}", tx.hash).as_bytes());
        out.mints.push((key, to, reward));
    }
    Ok(())
}

pub fn spool_transfer(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["validator", "denom", "ring", "image", "new_pk", "c0", "s"], &[]) {
        bad!("Invalid spool_transfer payload");
    }
    let v = match text(d, "validator") {
        Some(v) => v.to_string(),
        None => bad!("Invalid pool denomination"),
    };
    let denom = match int(d, "denom") {
        Some(x) if DENOMS.contains(&x) => x,
        _ => bad!("Invalid pool denomination"),
    };
    let new_pk = match note_ok(st, text(d, "new_pk")) {
        Ok(pk) => pk,
        Err(e) => bad!(e),
    };
    let image = match ring_and_sig(st, d, &v, denom, message(tx.chain_id, "transfer", &v, denom, &new_pk, 0, tx.sender)) {
        Ok(i) => i,
        Err(e) => bad!(e),
    };
    put(st, format!("k:{image}"), tx.block_index);
    append_note(st, &v, denom, &new_pk); // shares, principal and the live-note count do not change
    Ok(())
}

/// The settlement of an epoch gives pool `v` `amount` artoshi: they stream in over the next `epoch_blocks` blocks.
pub fn stream_add(st: &mut AssetState, v: &str, amount: i128, epoch_blocks: i128) {
    if amount <= 0 {
        return;
    }
    put(st, format!("t:{v}"), gi(st, &format!("t:{v}")) + amount);
    put(st, format!("l:{v}"), epoch_blocks);
    add_name(st, "streaming", v);
}

/// Once per block: every pool with a stream releases 1/left of what is still to come (paused while it holds no shares).
pub fn block_hook(st: &mut AssetState) {
    for v in names(st, "streaming") {
        let left = gi(st, &format!("l:{v}"));
        let shares = gi(st, &format!("s:{v}"));
        if left <= 0 {
            remove_name(st, "streaming", &v);
            continue;
        }
        if shares <= 0 {
            continue;
        }
        let t = gi(st, &format!("t:{v}"));
        let x = t / left;
        put(st, format!("t:{v}"), t - x);
        put(st, format!("r:{v}"), gi(st, &format!("r:{v}")) + x);
        put(st, format!("l:{v}"), left - 1);
        if left - 1 <= 0 {
            remove_name(st, "streaming", &v);
        }
    }
}

/// The queued deposits: (validator, denom, amount).
fn waiting(st: &AssetState) -> Vec<(String, i128, i128)> {
    (gi(st, "qd")..gi(st, "qc"))
        .filter_map(|i| match st.spool.get(&format!("q:{i}")) {
            Some(Val::Str(s)) => {
                let f: Vec<&str> = s.split('|').collect();
                Some((f[0].to_string(), f[1].parse().ok()?, f[4].parse().ok()?))
            }
            _ => None,
        })
        .collect()
}

/// Principal the pools hold in custody and the deposits that wait to join.
pub fn custody_total(st: &AssetState) -> i128 {
    waiting(st).iter().map(|q| q.2).sum::<i128>() + st.spool.iter().filter(|(k, _)| k.starts_with("a:")).map(|(_, v)| if let Val::Int(n) = v { *n } else { 0 }).sum::<i128>()
}

pub fn check_invariants(st: &AssetState, errs: &mut Vec<String>) {
    for v in names(st, "pools") {
        let live: i128 = DENOMS.iter().map(|d| d * gi(st, &format!("m:{v}:{d}"))).sum();
        if gi(st, &format!("s:{v}")) != live {
            errs.push(format!("spool {v}: shares != live notes"));
        }
        if gi(st, &format!("a:{v}")).min(gi(st, &format!("r:{v}"))).min(gi(st, &format!("t:{v}"))) < 0 {
            errs.push(format!("spool {v}: negative amount"));
        }
        for d in DENOMS {
            let m = gi(st, &format!("m:{v}:{d}"));
            if m < 0 || m > gi(st, &format!("c:{v}:{d}")) {
                errs.push(format!("spool {v}/{d}: live notes out of range"));
            }
        }
    }
    let notes = st.spool.keys().filter(|k| k.starts_with("n:")).count();
    let keys = st.spool.keys().filter(|k| k.starts_with("p:")).count();
    let q = waiting(st);
    for v in names(st, "pools") {
        let (x, y) = q.iter().filter(|w| w.0 == v).fold((0, 0), |(x, y), w| (x + w.2, y + w.1));
        if gi(st, &format!("x:{v}")) != x || gi(st, &format!("y:{v}")) != y {
            errs.push(format!("spool {v}: waiting deposits do not add up"));
        }
    }
    if notes + q.len() != keys {
        errs.push("spool: note count != key marks".into());
    }
}
