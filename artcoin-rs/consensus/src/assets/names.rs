//! ArtNames (rules v8; `artcoin/core/names.py`, docs/21-assets.md section 5b): human-readable names that point to an
//! address, rented by the year, renewable by anybody, transferable and sellable through the marketplace.

use super::*;

pub fn valid_artname(s: &str) -> bool {
    let n = s.chars().count();
    (ARTNAME_MIN_LEN..=ARTNAME_MAX_LEN).contains(&n)
        && s.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
        && !s.starts_with('-')
        && !s.ends_with('-')
}

pub fn yearly_price(name: &str) -> i128 {
    match name.chars().count() {
        3 => ARTNAME_PRICE_3,
        4 => ARTNAME_PRICE_4,
        5 => ARTNAME_PRICE_5,
        _ => ARTNAME_PRICE_6,
    }
}

/// Rules v10 (`names.split_fee`): miners of the recent blocks by blocks found (address order, rounded down), the grants
/// address, the rest to the validator pool.
fn split_fee(tx: &Tx, out: &mut Out, amount: i128) {
    let miners_part = amount * NAME_FEE_MINERS_BPS / 10_000;
    let grants_part = amount * NAME_FEE_GRANTS_BPS / 10_000;
    let mut found: BTreeMap<&str, i128> = BTreeMap::new();
    for m in tx.recent_miners.iter().filter(|m| is_valid_address(m)) {
        *found.entry(m.as_str()).or_insert(0) += 1;
    }
    let blocks: i128 = found.values().sum();
    let mut paid = 0;
    for (addr, n) in &found {
        let share = miners_part * n / blocks;
        pay(out, tx, addr, share);
        paid += share;
    }
    if !tx.grants.is_empty() {
        pay(out, tx, tx.grants, grants_part);
        paid += grants_part;
    }
    pool_fee(out, amount - paid);
}

fn years(d: &M) -> Option<i128> {
    int(d, "years").filter(|y| (1..=ARTNAME_MAX_YEARS).contains(y))
}

/// Artoshi a name_register / name_renew must carry (`names.name_amount`).
pub fn name_amount(d: &M) -> Option<i128> {
    let name = text(d, "name").filter(|n| valid_artname(n))?;
    Some(yearly_price(name) * years(d)?)
}

fn payload_ok(d: &M) -> bool {
    check_keys(d, &["name", "years"], &[]) && text(d, "name").map_or(false, valid_artname) && years(d).is_some()
}

pub fn name_register(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !payload_ok(d) {
        bad!("Invalid name_register payload");
    }
    let name = text(d, "name").unwrap().to_string();
    if let Some(rec) = st.names.get(&name) {
        if rec.owner.starts_with(CUSTODY_PREFIX) || tx.block_index < rec.expires + ARTNAME_GRACE_BLOCKS {
            bad!("Name is taken");
        }
    }
    let expires = tx.block_index + years(d).unwrap() * ARTNAME_YEAR_BLOCKS;
    st.names.insert(name, Name { owner: tx.sender.to_string(), expires, created: tx.block_index });
    split_fee(tx, out, name_amount(d).unwrap_or(0)); // without any app fee
    Ok(())
}

pub fn name_renew(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !payload_ok(d) {
        bad!("Invalid name_renew payload");
    }
    let name = text(d, "name").unwrap().to_string();
    let rec = match st.names.get(&name) {
        Some(r) => r.clone(),
        None => bad!("Name not found"),
    };
    if tx.block_index >= rec.expires + ARTNAME_GRACE_BLOCKS && !rec.owner.starts_with(CUSTODY_PREFIX) {
        bad!("Name has expired; register it again");
    }
    let expires = rec.expires + years(d).unwrap() * ARTNAME_YEAR_BLOCKS;
    if expires - tx.block_index > ARTNAME_MAX_YEARS * ARTNAME_YEAR_BLOCKS {
        bad!("A name can be paid at most ARTNAME_MAX_YEARS years ahead");
    }
    st.names.get_mut(&name).unwrap().expires = expires;
    split_fee(tx, out, name_amount(d).unwrap_or(0)); // without any app fee
    Ok(())
}

/// The sender must own the active name `name` (`names.owned_active`). Returns its expiry height.
pub fn owned_active(st: &AssetState, name: Option<&str>, sender: &str, height: i128) -> Result<i128, String> {
    let rec = match name.and_then(|n| st.names.get(n)) {
        Some(r) => r,
        None => bad!("Name not found"),
    };
    if rec.owner != sender {
        bad!("Not your name");
    }
    if height >= rec.expires {
        bad!("Name has expired");
    }
    Ok(rec.expires)
}

pub fn name_transfer(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["name", "to"], &[]) {
        bad!("Invalid name_transfer payload");
    }
    owned_active(st, text(d, "name"), tx.sender, tx.block_index)?;
    let to = match text(d, "to") {
        Some(t) if valid_holder(Some(t)) && t != tx.sender => t.to_string(),
        _ => bad!("Invalid recipient address"),
    };
    st.names.get_mut(text(d, "name").unwrap()).unwrap().owner = to;
    Ok(())
}

pub fn name_set_primary(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["name"], &[]) {
        bad!("Invalid name_set_primary payload");
    }
    let name = match text(d, "name") {
        Some(n) => n.to_string(),
        None => bad!("Invalid name_set_primary payload"),
    };
    if name.is_empty() {
        if st.primary.remove(tx.sender).is_none() {
            bad!("No primary name is set");
        }
        return Ok(());
    }
    owned_active(st, Some(&name), tx.sender, tx.block_index)?;
    st.primary.insert(tx.sender.to_string(), name);
    Ok(())
}
