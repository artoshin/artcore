//! Native order book exchange for token / ART markets (`artcoin/core/orderbook.py`; docs/21-assets.md, section 7).
//!
//! `price` = artoshi per ONE WHOLE token (10^decimals smallest units), `qty` in the token's smallest units.
//! A buying taker pays ceil(x*p/D), a selling taker receives floor(x*p/D) (rounding favours the resting order);
//! the seller pays `ORDERBOOK_FEE_BPS` of the quote value to the validator pool. All arithmetic is integer.

use super::*;

fn is_tif(s: &str) -> bool {
    matches!(s, "gtc" | "ioc" | "post_only")
}

struct Parsed {
    tok: Token,
    is_buy: bool,
    price: i128,
    qty: i128,
    expires: i128,
    tif: String,
}

fn parse(st: &AssetState, d: &M) -> Option<Parsed> {
    if !check_keys(d, &["asset", "side", "price", "qty"], &["expires", "tif"]) {
        return None;
    }
    let tok = st.tokens.get(text(d, "asset")?)?.clone();
    let is_buy = match text(d, "side")? {
        "buy" => true,
        "sell" => false,
        _ => return None,
    };
    let tif = if d.contains_key("tif") { text(d, "tif")?.to_string() } else { "gtc".to_string() };
    if !is_tif(&tif) {
        return None;
    }
    let price = int(d, "price")?;
    let qty = int(d, "qty")?;
    if !(1..=MAX_PRICE).contains(&price) || !(1..=MAX_TOKEN_SUPPLY).contains(&qty) {
        return None;
    }
    let expires = if d.contains_key("expires") { int(d, "expires")? } else { 0 };
    Some(Parsed { tok, is_buy, price, qty, expires, tif })
}

/// ART that the transaction must carry: a buy order brings its lock, a sell order nothing.
pub fn place_amount(st: &AssetState, d: &M) -> Option<i128> {
    let p = parse(st, d)?;
    if !p.is_buy {
        return Some(0);
    }
    let unit = 10i128.pow(p.tok.decimals as u32);
    Some(mul_div_ceil(p.qty, p.price, unit).saturating_add(MAX_FILLS_PER_ORDER as i128))
}

fn quote(x: i128, price: i128, unit: i128, round_up: bool) -> i128 {
    if round_up {
        mul_div_ceil(x, price, unit)
    } else {
        mul_div_floor(x, price, unit)
    }
}

/// Resting orders of the opposite side that cross a taker at `taker_price`, best first.
fn crossing_book(st: &AssetState, asset: &str, taker_is_buy: bool, taker_price: i128, block_index: i128) -> Vec<(String, Order)> {
    let mut out: Vec<(String, Order)> = st
        .orders
        .iter()
        .filter(|(_, o)| o.asset == asset && o.is_buy != taker_is_buy)
        .filter(|(_, o)| !(o.expires != 0 && block_index >= o.expires))
        .filter(|(_, o)| if taker_is_buy { o.price <= taker_price } else { o.price >= taker_price })
        .map(|(k, o)| (k.clone(), o.clone()))
        .collect();
    if taker_is_buy {
        out.sort_by(|a, b| (a.1.price, a.1.seq).cmp(&(b.1.price, b.1.seq)));
    } else {
        out.sort_by(|a, b| (-a.1.price, a.1.seq).cmp(&(-b.1.price, b.1.seq)));
    }
    out
}

pub fn order_place(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    let p = match parse(st, d) {
        Some(p) => p,
        None => bad!("Invalid order_place payload"),
    };
    let asset = text(d, "asset").unwrap().to_string();
    let unit = 10i128.pow(p.tok.decimals as u32);
    let (is_buy, price, qty, expires, tif) = (p.is_buy, p.price, p.qty, p.expires, p.tif.as_str());
    if !(expires == 0 || (tx.block_index < expires && expires <= tx.block_index + MAX_LISTING_BLOCKS)) {
        bad!("Invalid expiry height");
    }
    if mul_div_ceil(qty, price, unit) < MIN_FILL_QUOTE {
        bad!("Order value is below the minimum");
    }
    if count_where(&st.orders, |o| o.owner == tx.sender) >= MAX_ORDERS_PER_ADDRESS {
        bad!("Too many open orders for this address");
    }
    let oid = next_id(tx);
    if st.orders.contains_key(&oid) {
        bad!("Order id collision");
    }
    if !is_buy && st.bal(&asset, tx.sender) < qty {
        bad!("Insufficient token balance");
    }

    // ---- plan the fills without touching the state (every rejection happens before any change)
    let crossing = crossing_book(st, &asset, is_buy, price, tx.block_index);
    if tif == "post_only" && !crossing.is_empty() {
        bad!("Post-only order would trade");
    }
    let mut plan: Vec<(String, i128, i128)> = Vec::new();
    let mut rem = qty;
    let mut stopped_early = false;
    for (moid, mo) in &crossing {
        if rem == 0 {
            break;
        }
        if mo.owner == tx.sender {
            bad!("Order would trade against your own order");
        }
        if plan.len() >= MAX_FILLS_PER_ORDER {
            stopped_early = true;
            break;
        }
        let x = std::cmp::min(rem, mo.rem);
        let q = quote(x, mo.price, unit, is_buy);
        if q < 1 || (q < MIN_FILL_QUOTE && x != mo.rem) {
            stopped_early = true;
            break;
        }
        plan.push((moid.clone(), x, q));
        rem -= x;
    }

    // ---- escrow
    let mut locked: i128 = 0;
    if !is_buy {
        st.add_bal(&asset, tx.sender, -qty);
        st.add_bal(&asset, &custody_holder(&oid), qty);
    } else {
        locked = place_amount(st, d).unwrap_or(0); // tx.amount minus any app fee
        st.add_custody_art(locked);
    }

    // ---- execute the fills
    for (moid, x, q) in &plan {
        let (x, q) = (*x, *q);
        let mut mo = st.orders[moid].clone();
        let fee = q * ORDERBOOK_FEE_BPS / 10_000;
        pool_fee(out, fee);
        if is_buy {
            // taker buys from resting seller `mo`
            st.add_bal(&asset, &custody_holder(moid), -x);
            st.add_bal(&asset, tx.sender, x);
            pay(out, tx, &mo.owner, q - fee);
            locked -= q;
        } else {
            // taker sells to resting buyer `mo`
            st.add_bal(&asset, &custody_holder(&oid), -x);
            st.add_bal(&asset, &mo.owner, x);
            pay(out, tx, tx.sender, q - fee);
            mo.locked_art -= q;
        }
        st.add_custody_art(-q);
        mo.rem -= x;
        if mo.rem == 0 {
            if mo.is_buy && mo.locked_art != 0 {
                // refund the rounding dust of a finished buy order
                pay(out, tx, &mo.owner, mo.locked_art);
                st.add_custody_art(-mo.locked_art);
            }
            st.orders.remove(moid);
        } else {
            st.orders.insert(moid.clone(), mo);
        }
    }

    // ---- what is left of the taker order
    let rests = rem > 0 && (tif == "gtc" || tif == "post_only") && !stopped_early;
    if rests {
        if is_buy {
            let needed = mul_div_ceil(rem, price, unit);
            if locked < needed {
                bad!("buy order lock too small (a rounding bug)");
            }
            if locked > needed {
                pay(out, tx, tx.sender, locked - needed);
                st.add_custody_art(needed - locked);
                locked = needed;
            }
        }
        st.order_seq += 1;
        let seq = st.order_seq;
        st.orders.insert(oid, Order {
            owner: tx.sender.to_string(), asset, is_buy, price, rem, locked_art: if is_buy { locked } else { 0 }, expires, seq,
        });
    } else {
        if !is_buy && rem != 0 {
            st.add_bal(&asset, &custody_holder(&oid), -rem);
            st.add_bal(&asset, tx.sender, rem);
        }
        if is_buy && locked != 0 {
            pay(out, tx, tx.sender, locked);
            st.add_custody_art(-locked);
        }
    }
    Ok(())
}

pub fn order_cancel(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["order"], &[]) {
        bad!("Invalid order_cancel payload");
    }
    let oid = match text(d, "order") {
        Some(o) if st.orders.contains_key(o) => o.to_string(),
        _ => bad!("Order not found"),
    };
    let o = st.orders[&oid].clone();
    if o.owner != tx.sender {
        bad!("Not your order");
    }
    if !o.is_buy {
        st.add_bal(&o.asset, &custody_holder(&oid), -o.rem);
        st.add_bal(&o.asset, &o.owner, o.rem);
    } else if o.locked_art != 0 {
        pay(out, tx, &o.owner, o.locked_art);
        st.add_custody_art(-o.locked_art);
    }
    st.orders.remove(&oid);
    Ok(())
}
