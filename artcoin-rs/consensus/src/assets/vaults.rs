//! Vaults (rules v9; `artcoin/core/vaults.py`, docs/21-assets.md section 9a): multisig accounts, time locks /
//! vesting and hash time-locked contracts. Records are flat text / integer maps, exactly the Python view.

use super::shield::Val;
use super::*;

pub type Rec = BTreeMap<String, Val>;

pub const TYPES: [&str; 11] = [
    "art_multisend", "msig_create", "msig_deposit", "msig_propose", "msig_approve", "msig_cancel",
    "lock_create", "lock_claim", "htlc_create", "htlc_claim", "htlc_refund",
];

pub fn gi(r: &Rec, k: &str) -> i128 {
    match r.get(k) {
        Some(Val::Int(n)) => *n,
        _ => panic!("vault record field {k} is not an integer"),
    }
}

pub fn gs<'a>(r: &'a Rec, k: &str) -> &'a str {
    match r.get(k) {
        Some(Val::Str(s)) => s,
        _ => panic!("vault record field {k} is not text"),
    }
}

fn rec(fields: Vec<(&str, Val)>) -> Rec {
    fields.into_iter().map(|(k, v)| (k.to_string(), v)).collect()
}

fn s(x: &str) -> Val {
    Val::Str(x.to_string())
}

/// "" for ART, the token id, or None when `asset` names no token (`vaults._asset`).
fn asset_of(st: &AssetState, d: &M) -> Option<String> {
    match d.get("asset") {
        None => Some(String::new()),
        Some(PyJson::Str(a)) if a.is_empty() => Some(String::new()),
        Some(PyJson::Str(a)) if st.tokens.contains_key(a) => Some(a.clone()),
        _ => None,
    }
}

fn amount_ok(v: Option<i128>) -> Option<i128> {
    v.filter(|a| *a > 0 && *a <= MAX_TOKEN_SUPPLY)
}

/// ART a vault action must carry (`vaults.vault_amount`).
/// [(to, amount)] of an art_multisend memo (`vaults._art_outputs`); `sender` = None skips the not-to-self rule.
fn art_outputs(d: &M, sender: Option<&str>, max_supply: i128) -> Option<Vec<(String, i128)>> {
    if d.len() != 1 {
        return None;
    }
    let outs = match d.get("outputs") {
        Some(PyJson::Arr(v)) if (1..=MAX_BATCH_ITEMS).contains(&v.len()) => v,
        _ => return None,
    };
    let (mut res, mut total) = (Vec::new(), 0i128);
    for o in outs {
        let o = o.as_obj()?;
        if o.len() != 2 || !o.contains_key("to") || !o.contains_key("amount") {
            return None;
        }
        let to = text(o, "to").filter(|t| valid_holder(Some(t)) && Some(*t) != sender)?;
        let amount = int(o, "amount").filter(|a| *a > 0 && *a <= max_supply)?;
        total += amount;
        res.push((to.to_string(), amount));
    }
    if total > max_supply {
        return None;
    }
    Some(res)
}

fn art_multisend(tx: &Tx, d: &M, out: &mut Out) -> R {
    let outs = match art_outputs(d, Some(tx.sender), tx.max_supply) {
        Some(o) => o,
        None => bad!("Invalid art_multisend payload"),
    };
    for (to, amount) in outs {
        pay(out, tx, &to, amount);
    }
    Ok(())
}

pub fn vault_amount(t: &str, d: &M, max_supply: i128) -> Option<i128> {
    if t == "art_multisend" {
        return art_outputs(d, None, max_supply).map(|o| o.iter().map(|x| x.1).sum());
    }
    if t == "msig_deposit" || t == "lock_create" || t == "htlc_create" {
        match d.get("asset") {
            None => {}
            Some(PyJson::Str(a)) if a.is_empty() => {}
            Some(_) => return Some(0),
        }
        return int(d, "amount").filter(|a| *a > 0 && *a <= max_supply);
    }
    Some(0)
}

fn take(st: &mut AssetState, tx: &Tx, asset: &str, amount: i128, rid: &str) -> R {
    if asset.is_empty() {
        st.add_custody_art(amount);
        return Ok(());
    }
    if st.bal(asset, tx.sender) < amount {
        bad!("Insufficient token balance");
    }
    st.add_bal(asset, tx.sender, -amount);
    st.add_bal(asset, &custody_holder(rid), amount);
    Ok(())
}

fn give(st: &mut AssetState, tx: &Tx, out: &mut Out, asset: &str, amount: i128, rid: &str, to: &str) {
    if amount <= 0 {
        return;
    }
    if asset.is_empty() {
        st.add_custody_art(-amount);
        pay(out, tx, to, amount);
    } else {
        st.add_bal(asset, &custody_holder(rid), -amount);
        st.add_bal(asset, to, amount);
    }
}

fn count(st: &AssetState, sender: &str) -> usize {
    st.msigs.values().filter(|r| gs(r, "creator") == sender).count()
        + st.locks.values().filter(|r| gs(r, "from") == sender).count()
        + st.htlcs.values().filter(|r| gs(r, "from") == sender).count()
}

fn new_id(st: &AssetState, tx: &Tx) -> Option<String> {
    if count(st, tx.sender) >= MAX_VAULTS_PER_ADDRESS {
        return None;
    }
    let rid = next_id(tx);
    if st.msigs.contains_key(&rid) || st.locks.contains_key(&rid) || st.htlcs.contains_key(&rid) {
        return None;
    }
    Some(rid)
}

fn owners(r: &Rec) -> Vec<&str> {
    gs(r, "owners").split(',').collect()
}

// -- multisig -------------------------------------------------------------------------------------------------------

fn msig_create(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["owners", "threshold"], &[]) {
        bad!("Invalid msig_create payload");
    }
    let list: Vec<String> = match d.get("owners") {
        Some(PyJson::Arr(v)) if (2..=MSIG_MAX_OWNERS).contains(&v.len()) => {
            let mut o = Vec::new();
            for e in v {
                match e.as_str() {
                    Some(a) if valid_holder(Some(a)) => o.push(a.to_string()),
                    _ => bad!("Invalid owners"),
                }
            }
            o
        }
        _ => bad!("Invalid owners"),
    };
    let mut sorted = list.clone();
    sorted.sort();
    sorted.dedup();
    if sorted.len() != list.len() {
        bad!("Invalid owners");
    }
    let k = match int(d, "threshold") {
        Some(k) if k >= 1 && k <= list.len() as i128 => k,
        _ => bad!("Invalid threshold"),
    };
    let rid = match new_id(st, tx) {
        Some(r) => r,
        None => bad!("Too many vaults for this address"),
    };
    st.msigs.insert(rid, rec(vec![
        ("owners", Val::Str(sorted.join(","))), ("threshold", Val::Int(k)), ("art", Val::Int(0)),
        ("created", Val::Int(tx.block_index)), ("creator", s(tx.sender)),
    ]));
    Ok(())
}

fn msig_deposit(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["msig", "amount"], &["asset"]) {
        bad!("Invalid msig_deposit payload");
    }
    let mid = match text(d, "msig") {
        Some(m) if st.msigs.contains_key(m) => m.to_string(),
        _ => bad!("Multisig not found"),
    };
    let asset = match asset_of(st, d) {
        Some(a) => a,
        None => bad!("Token not found"),
    };
    let amount = match amount_ok(int(d, "amount")) {
        Some(a) => a,
        None => bad!("Invalid amount"),
    };
    take(st, tx, &asset, amount, &mid)?;
    if asset.is_empty() {
        let m = st.msigs.get_mut(&mid).unwrap();
        let art = gi(m, "art") + amount;
        m.insert("art".into(), Val::Int(art));
    }
    Ok(())
}

fn execute(st: &mut AssetState, tx: &Tx, out: &mut Out, pid: &str, p: Rec) -> R {
    let (mid, asset, amount, to) = (gs(&p, "msig").to_string(), gs(&p, "asset").to_string(), gi(&p, "amount"), gs(&p, "to").to_string());
    if asset.is_empty() {
        let art = gi(&st.msigs[&mid], "art");
        if art < amount {
            bad!("Multisig balance is too low");
        }
        st.msigs.get_mut(&mid).unwrap().insert("art".into(), Val::Int(art - amount));
    } else if st.bal(&asset, &custody_holder(&mid)) < amount {
        bad!("Multisig balance is too low");
    }
    give(st, tx, out, &asset, amount, &mid, &to);
    st.mprops.remove(pid);
    Ok(())
}

fn msig_propose(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["msig", "to", "amount"], &["asset"]) {
        bad!("Invalid msig_propose payload");
    }
    let mid = match text(d, "msig") {
        Some(m) if st.msigs.contains_key(m) => m.to_string(),
        _ => bad!("Multisig not found"),
    };
    let m = st.msigs[&mid].clone();
    if !owners(&m).contains(&tx.sender) {
        bad!("Not an owner of this multisig");
    }
    let asset = match asset_of(st, d) {
        Some(a) => a,
        None => bad!("Token not found"),
    };
    let amount = match amount_ok(int(d, "amount")) {
        Some(a) if !(asset.is_empty() && a > tx.max_supply) => a,
        _ => bad!("Invalid amount"),
    };
    let to = match text(d, "to") {
        Some(t) if valid_holder(Some(t)) => t.to_string(),
        _ => bad!("Invalid recipient address"),
    };
    if st.mprops.values().filter(|p| gs(p, "msig") == mid).count() >= MSIG_MAX_PROPOSALS {
        bad!("Too many open proposals for this multisig");
    }
    // rules v16: each owner has his own share of the slots, so that one of them cannot fill all and freeze the money of the others
    let mine = st.mprops.values().filter(|p| gs(p, "msig") == mid && gs(p, "by") == tx.sender).count();
    if tx.v16 && mine >= MSIG_MAX_PROPOSALS / owners(&m).len() {
        bad!("You have too many open proposals for this multisig: cancel one first");
    }
    let pid = next_id(tx);
    if st.mprops.contains_key(&pid) {
        bad!("Proposal id collision");
    }
    let p = rec(vec![
        ("msig", s(&mid)), ("to", s(&to)), ("asset", s(&asset)), ("amount", Val::Int(amount)), ("by", s(tx.sender)),
        ("approvals", s(tx.sender)), ("created", Val::Int(tx.block_index)),
    ]);
    if gi(&m, "threshold") == 1 {
        return execute(st, tx, out, &pid, p);
    }
    st.mprops.insert(pid, p);
    Ok(())
}

fn msig_approve(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["proposal"], &[]) {
        bad!("Invalid msig_approve payload");
    }
    let pid = match text(d, "proposal") {
        Some(p) if st.mprops.contains_key(p) => p.to_string(),
        _ => bad!("Proposal not found"),
    };
    let mut p = st.mprops[&pid].clone();
    let m = st.msigs[gs(&p, "msig")].clone();
    if !owners(&m).contains(&tx.sender) {
        bad!("Not an owner of this multisig");
    }
    let mut approvals: Vec<String> = gs(&p, "approvals").split(',').map(|x| x.to_string()).collect();
    if approvals.iter().any(|a| a == tx.sender) {
        bad!("Already approved");
    }
    approvals.push(tx.sender.to_string());
    approvals.sort();
    p.insert("approvals".into(), Val::Str(approvals.join(",")));
    if approvals.len() as i128 >= gi(&m, "threshold") {
        return execute(st, tx, out, &pid, p);
    }
    st.mprops.insert(pid, p);
    Ok(())
}

fn msig_cancel(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["proposal"], &[]) {
        bad!("Invalid msig_cancel payload");
    }
    let pid = match text(d, "proposal") {
        Some(p) if st.mprops.contains_key(p) => p.to_string(),
        _ => bad!("Proposal not found"),
    };
    if gs(&st.mprops[&pid], "by") != tx.sender {
        bad!("Only the proposer can cancel");
    }
    st.mprops.remove(&pid);
    Ok(())
}

// -- locks / vesting ---------------------------------------------------------------------------------------------------

pub fn vested(lk: &Rec, h: i128) -> i128 {
    let (amount, start, end, cliff) = (gi(lk, "amount"), gi(lk, "start"), gi(lk, "end"), gi(lk, "cliff"));
    if h < cliff {
        0
    } else if h >= end {
        amount
    } else {
        amount * (h - start) / (end - start)
    }
}

fn lock_create(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["to", "amount", "start", "end"], &["cliff", "asset"]) {
        bad!("Invalid lock_create payload");
    }
    let to = match text(d, "to") {
        Some(t) if valid_holder(Some(t)) => t.to_string(),
        _ => bad!("Invalid recipient address"),
    };
    let asset = match asset_of(st, d) {
        Some(a) => a,
        None => bad!("Token not found"),
    };
    let amount = match amount_ok(int(d, "amount")) {
        Some(a) => a,
        None => bad!("Invalid amount"),
    };
    let (start, end) = (int(d, "start"), int(d, "end"));
    let cliff = if d.contains_key("cliff") { int(d, "cliff") } else { start };
    let (start, end, cliff) = match (start, end, cliff) {
        (Some(s0), Some(e0), Some(c0))
            if 0 <= s0 && s0 <= e0 && s0 <= c0 && c0 <= e0 && tx.block_index < e0 && e0 <= tx.block_index + MAX_LOCK_BLOCKS =>
        {
            (s0, e0, c0)
        }
        _ => bad!("Invalid lock schedule"),
    };
    let rid = match new_id(st, tx) {
        Some(r) => r,
        None => bad!("Too many vaults for this address"),
    };
    take(st, tx, &asset, amount, &rid)?;
    st.locks.insert(rid, rec(vec![
        ("from", s(tx.sender)), ("to", s(&to)), ("asset", s(&asset)), ("amount", Val::Int(amount)), ("claimed", Val::Int(0)),
        ("start", Val::Int(start)), ("end", Val::Int(end)), ("cliff", Val::Int(cliff)), ("created", Val::Int(tx.block_index)),
    ]));
    Ok(())
}

fn lock_claim(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["lock"], &[]) {
        bad!("Invalid lock_claim payload");
    }
    let lid = match text(d, "lock") {
        Some(l) if st.locks.contains_key(l) => l.to_string(),
        _ => bad!("Lock not found"),
    };
    let lk = st.locks[&lid].clone();
    if gs(&lk, "to") != tx.sender {
        bad!("Not your lock");
    }
    let claimed = gi(&lk, "claimed");
    let due = vested(&lk, tx.block_index) - claimed;
    if due <= 0 {
        bad!("Nothing to claim yet");
    }
    give(st, tx, out, gs(&lk, "asset"), due, &lid, gs(&lk, "to"));
    if claimed + due == gi(&lk, "amount") {
        st.locks.remove(&lid);
    } else {
        st.locks.get_mut(&lid).unwrap().insert("claimed".into(), Val::Int(claimed + due));
    }
    Ok(())
}

// -- HTLC --------------------------------------------------------------------------------------------------------------

fn lower_hex(s: &str) -> bool {
    s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

fn unhex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}

fn htlc_create(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["to", "amount", "hash", "timeout"], &["asset"]) {
        bad!("Invalid htlc_create payload");
    }
    let to = match text(d, "to") {
        Some(t) if valid_holder(Some(t)) => t.to_string(),
        _ => bad!("Invalid recipient address"),
    };
    let asset = match asset_of(st, d) {
        Some(a) => a,
        None => bad!("Token not found"),
    };
    let amount = match amount_ok(int(d, "amount")) {
        Some(a) => a,
        None => bad!("Invalid amount"),
    };
    let hash = match text(d, "hash") {
        Some(h) if h.len() == 64 && lower_hex(h) => h.to_string(),
        _ => bad!("Invalid hash (64 lower-case hex)"),
    };
    let timeout = match int(d, "timeout") {
        Some(t) if tx.block_index < t && t <= tx.block_index + MAX_LOCK_BLOCKS => t,
        _ => bad!("Invalid timeout height"),
    };
    let rid = match new_id(st, tx) {
        Some(r) => r,
        None => bad!("Too many vaults for this address"),
    };
    take(st, tx, &asset, amount, &rid)?;
    st.htlcs.insert(rid, rec(vec![
        ("from", s(tx.sender)), ("to", s(&to)), ("asset", s(&asset)), ("amount", Val::Int(amount)), ("hash", s(&hash)),
        ("timeout", Val::Int(timeout)), ("created", Val::Int(tx.block_index)),
    ]));
    Ok(())
}

fn htlc_id(st: &AssetState, d: &M) -> Option<String> {
    text(d, "htlc").filter(|h| st.htlcs.contains_key(*h)).map(|h| h.to_string())
}

fn htlc_claim(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["htlc", "preimage"], &[]) {
        bad!("Invalid htlc_claim payload");
    }
    let hid = match htlc_id(st, d) {
        Some(h) => h,
        None => bad!("HTLC not found"),
    };
    let h = st.htlcs[&hid].clone();
    if tx.block_index >= gi(&h, "timeout") {
        bad!("HTLC has timed out");
    }
    let ok = match text(d, "preimage") {
        Some(p) if !p.is_empty() && p.len() <= 128 && p.len() % 2 == 0 && lower_hex(p) => sha256_hex(&unhex(p)) == gs(&h, "hash"),
        _ => false,
    };
    if !ok {
        bad!("Wrong preimage");
    }
    give(st, tx, out, gs(&h, "asset"), gi(&h, "amount"), &hid, gs(&h, "to"));
    st.htlcs.remove(&hid);
    Ok(())
}

fn htlc_refund(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["htlc"], &[]) {
        bad!("Invalid htlc_refund payload");
    }
    let hid = match htlc_id(st, d) {
        Some(h) => h,
        None => bad!("HTLC not found"),
    };
    let h = st.htlcs[&hid].clone();
    if tx.block_index < gi(&h, "timeout") {
        bad!("HTLC has not timed out yet");
    }
    give(st, tx, out, gs(&h, "asset"), gi(&h, "amount"), &hid, gs(&h, "from"));
    st.htlcs.remove(&hid);
    Ok(())
}

pub fn apply(st: &mut AssetState, tx: &Tx, t: &str, d: &M, out: &mut Out) -> R {
    match t {
        "art_multisend" => art_multisend(tx, d, out),
        "msig_create" => msig_create(st, tx, d),
        "msig_deposit" => msig_deposit(st, tx, d),
        "msig_propose" => msig_propose(st, tx, d, out),
        "msig_approve" => msig_approve(st, tx, d, out),
        "msig_cancel" => msig_cancel(st, tx, d),
        "lock_create" => lock_create(st, tx, d),
        "lock_claim" => lock_claim(st, tx, d, out),
        "htlc_create" => htlc_create(st, tx, d),
        "htlc_claim" => htlc_claim(st, tx, d, out),
        "htlc_refund" => htlc_refund(st, tx, d, out),
        _ => bad!(format!("Unknown action {t:?}")),
    }
}

/// ART held by vaults (for the conservation check).
pub fn custody_art(st: &AssetState) -> i128 {
    st.msigs.values().map(|m| gi(m, "art")).sum::<i128>()
        + st.locks.values().filter(|l| gs(l, "asset").is_empty()).map(|l| gi(l, "amount") - gi(l, "claimed")).sum::<i128>()
        + st.htlcs.values().filter(|h| gs(h, "asset").is_empty()).map(|h| gi(h, "amount")).sum::<i128>()
}

pub fn view_table(t: &BTreeMap<String, Rec>) -> Json {
    Json::Obj(t.iter().map(|(k, r)| {
        (k.clone(), Json::Obj(r.iter().map(|(f, v)| (f.clone(), match v { Val::Int(n) => Json::Int(*n), Val::Str(x) => Json::str(x) })).collect()))
    }).collect())
}

pub fn table_from_view(v: &PyJson) -> Result<BTreeMap<String, Rec>, String> {
    let mut t = BTreeMap::new();
    for (k, r) in v.as_obj().ok_or("snapshot: vault table is not an object")? {
        let mut rr = Rec::new();
        for (f, x) in r.as_obj().ok_or("snapshot: vault record is not an object")? {
            rr.insert(f.clone(), match x {
                PyJson::Int(n) => Val::Int(*n),
                PyJson::Str(s0) => Val::Str(s0.clone()),
                _ => return Err("snapshot: vault field".into()),
            });
        }
        t.insert(k.clone(), rr);
    }
    Ok(t)
}

#[cfg(test)]
mod tests {
    use super::super::{apply as act, Listing};
    use super::*;

    fn addr(b: u8) -> String {
        artcoin_crypto::address::derive_address(&hex::encode([b; 96])).unwrap()
    }

    fn create(owners: &[&str], threshold: i128) -> M {
        let list = owners.iter().map(|o| PyJson::Str(o.to_string())).collect();
        [("owners".to_string(), PyJson::Arr(list)), ("threshold".to_string(), PyJson::Int(threshold.into()))].into_iter().collect()
    }

    fn propose(mid: &str, to: &str) -> M {
        [
            ("msig".to_string(), PyJson::Str(mid.into())),
            ("to".to_string(), PyJson::Str(to.into())),
            ("amount".to_string(), PyJson::Int(1.into())),
        ]
        .into_iter()
        .collect()
    }

    /// Rules v16 (`test_custody_ids.py`): one id, one record in all tables; one owner cannot use up the proposals of the others.
    #[test]
    fn ids_and_proposal_slots() {
        let (a, b) = (addr(1), addr(2));
        let live = std::collections::BTreeSet::new();
        let run = |st: &mut AssetState, who: &str, hash: &str, v16: bool, t: &str, d: &M| {
            let tx = Tx {
                sender: who, amount: 0, hash, block_index: 5, max_supply: 1 << 60, chain_id: "x", live_validators: &live, stake_room: None,
                private_room: None, nft: None, recent_miners: &[], grants: "", app_fee_height: 0, low_height: 0, v16,
            };
            act(st, &tx, t, d, &mut Out::default())
        };
        let id = "00000000000000aa";
        let mut st = AssetState::default();
        st.locks.insert(id.into(), Rec::default());
        st.locks.get_mut(id).unwrap().insert("from".into(), s(&a));
        let mut lst = AssetState::default();
        lst.listings.insert(id.into(), Listing {
            seller: a.clone(), is_item: false, price: 1, expires: 90, created: 1, collection: String::new(), token: 0, asset: String::new(), qty: 0,
            nft: String::new(), name: String::new(),
        });
        assert!(run(&mut lst, &a, id, true, "msig_create", &create(&[&a, &b], 2)).unwrap_err().contains("Id collision"));
        assert!(run(&mut lst, &a, id, false, "msig_create", &create(&[&a, &b], 2)).is_ok()); // the old rule
        assert!(run(&mut st, &a, "m000000000000001", true, "msig_create", &create(&[&a, &b], 2)).is_ok());
        for i in 0..25 {
            run(&mut st, &a, &format!("p{i:015}"), true, "msig_propose", &propose("m000000000000001", &a)).unwrap();
        }
        assert!(run(&mut st, &a, "q000000000000001", true, "msig_propose", &propose("m000000000000001", &a)).is_err());
        assert!(run(&mut st, &b, "q000000000000001", true, "msig_propose", &propose("m000000000000001", &b)).is_ok());
    }
}
