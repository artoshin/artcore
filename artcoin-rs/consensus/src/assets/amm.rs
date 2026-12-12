//! Constant-product pools of token / ART (`artcoin/core/amm.py`; docs/21-assets.md, section 8).
//!
//! swap: out = in_eff * R_out / (R_in * 10_000 + in_eff) with in_eff = in * (10_000 - AMM_FEE_BPS) (floor);
//! first deposit: shares = isqrt(token_amount * art_amount), AMM_MINIMUM_LIQUIDITY of them locked forever;
//! add liquidity: shares = min(token * L / R_token, art * L / R_art), the pool takes ceil(shares * R / L) of each;
//! remove: floor(shares * R / L) of each side. Every product goes through `BigUint`; nothing can overflow.

use super::*;

/// `_amt`: 0 < v <= 10 * MAX_TOKEN_SUPPLY.
fn amt(v: Option<i128>) -> Option<i128> {
    v.filter(|x| *x > 0 && *x <= MAX_TOKEN_SUPPLY * 10)
}

pub fn art_in(d: &M, max_supply: i128) -> Option<i128> {
    amt(int(d, "art")).filter(|a| *a <= max_supply)
}

pub fn swap_amount(d: &M, max_supply: i128) -> Option<i128> {
    let a = amt(int(d, "amount_in"))?;
    match text(d, "dir") {
        Some("buy") => (a <= max_supply).then_some(a),
        Some("sell") => Some(0),
        _ => None,
    }
}

pub fn pool_create(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["asset", "token_amount", "art"], &[]) {
        bad!("Invalid pool_create payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.tokens.contains_key(a) => a.to_string(),
        _ => bad!("Token not found"),
    };
    if st.pools.contains_key(&asset) {
        bad!("A pool for this token already exists");
    }
    if st.fair.get(&asset).map_or(false, |f| f.pool_tokens > 0 && !f.done) {
        bad!("This token's pool opens when its fair mint ends");
    }
    let tokens = match amt(int(d, "token_amount")) {
        Some(t) => t,
        None => bad!("Invalid token_amount"),
    };
    let art = int(d, "art").unwrap_or(0);
    if st.bal(&asset, tx.sender) < tokens {
        bad!("Insufficient token balance");
    }
    let shares = sat(&(big(tokens) * big(art)).sqrt());
    if shares <= AMM_MINIMUM_LIQUIDITY {
        bad!("Initial liquidity is too small");
    }
    st.add_bal(&asset, tx.sender, -tokens);
    st.pools.insert(asset.clone(), Pool { token: tokens, art, lp_total: shares });
    st.add_lp(&asset, tx.sender, shares - AMM_MINIMUM_LIQUIDITY);
    st.add_custody_art(art);
    Ok(())
}

pub fn pool_add(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["asset", "token_amount", "art", "min_lp"], &[]) {
        bad!("Invalid pool_add payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.pools.contains_key(a) => a.to_string(),
        _ => bad!("Pool not found"),
    };
    let pool = st.pools[&asset].clone();
    let tokens = amt(int(d, "token_amount"));
    let min_lp = int(d, "min_lp").filter(|m| *m >= 0);
    let (tokens, min_lp) = match (tokens, min_lp) {
        (Some(t), Some(m)) => (t, m),
        _ => bad!("Invalid amounts"),
    };
    let art = int(d, "art").unwrap_or(0);
    let by_tokens = mul_div_floor(tokens, pool.lp_total, pool.token);
    let by_art = mul_div_floor(art, pool.lp_total, pool.art);
    let shares = std::cmp::min(by_tokens, by_art);
    if shares <= 0 || shares < min_lp {
        bad!("Liquidity below the minimum shares requested");
    }
    let used_tokens = mul_div_ceil(shares, pool.token, pool.lp_total);
    let used_art = mul_div_ceil(shares, pool.art, pool.lp_total);
    if st.bal(&asset, tx.sender) < used_tokens {
        bad!("Insufficient token balance");
    }
    st.add_bal(&asset, tx.sender, -used_tokens);
    let p = st.pools.get_mut(&asset).unwrap();
    p.token += used_tokens;
    p.art += used_art;
    p.lp_total += shares;
    st.add_lp(&asset, tx.sender, shares);
    st.add_custody_art(used_art);
    pay(out, tx, tx.sender, art - used_art); // refund the ART that was not needed
    Ok(())
}

pub fn pool_remove(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["asset", "lp", "min_token", "min_art"], &[]) {
        bad!("Invalid pool_remove payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.pools.contains_key(a) => a.to_string(),
        _ => bad!("Pool not found"),
    };
    let pool = st.pools[&asset].clone();
    let lp = amt(int(d, "lp"));
    let min_t = int(d, "min_token").filter(|m| *m >= 0);
    let min_a = int(d, "min_art").filter(|m| *m >= 0);
    let (lp, min_t, min_a) = match (lp, min_t, min_a) {
        (Some(l), Some(t), Some(a)) => (l, t, a),
        _ => bad!("Invalid amounts"),
    };
    if st.lp(&asset, tx.sender) < lp {
        bad!("Insufficient LP shares");
    }
    let out_t = mul_div_floor(lp, pool.token, pool.lp_total);
    let out_a = mul_div_floor(lp, pool.art, pool.lp_total);
    if out_t < min_t || out_a < min_a || (out_t == 0 && out_a == 0) {
        bad!("Withdrawal below the minimum requested");
    }
    st.add_lp(&asset, tx.sender, -lp);
    let p = st.pools.get_mut(&asset).unwrap();
    p.token -= out_t;
    p.art -= out_a;
    p.lp_total -= lp;
    if out_t != 0 {
        st.add_bal(&asset, tx.sender, out_t);
    }
    st.add_custody_art(-out_a);
    pay(out, tx, tx.sender, out_a);
    Ok(())
}

pub fn pool_swap(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["asset", "dir", "amount_in", "min_out"], &[]) {
        bad!("Invalid pool_swap payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.pools.contains_key(a) => a.to_string(),
        _ => bad!("Pool not found"),
    };
    let min_out = match int(d, "min_out").filter(|m| *m >= 0) {
        Some(m) => m,
        None => bad!("Invalid min_out"),
    };
    let amount_in = int(d, "amount_in").unwrap_or(0);
    let pool = st.pools[&asset].clone();
    let eff = big(amount_in) * big(10_000 - AMM_FEE_BPS);
    let buy = text(d, "dir") == Some("buy");
    if buy {
        // ART in, tokens out
        let o = sat(&(&eff * big(pool.token) / (big(pool.art) * 10_000u32 + &eff)));
        if o < std::cmp::max(min_out, 1) || o >= pool.token {
            bad!("Swap output is below the minimum requested");
        }
        let p = st.pools.get_mut(&asset).unwrap();
        p.art += amount_in;
        p.token -= o;
        st.add_bal(&asset, tx.sender, o);
        st.add_custody_art(amount_in);
    } else {
        // tokens in, ART out
        if st.bal(&asset, tx.sender) < amount_in {
            bad!("Insufficient token balance");
        }
        let o = sat(&(&eff * big(pool.art) / (big(pool.token) * 10_000u32 + &eff)));
        if o < std::cmp::max(min_out, 1) || o >= pool.art {
            bad!("Swap output is below the minimum requested");
        }
        let p = st.pools.get_mut(&asset).unwrap();
        p.token += amount_in;
        p.art -= o;
        st.add_bal(&asset, tx.sender, -amount_in);
        st.add_custody_art(-o);
        pay(out, tx, tx.sender, o);
    }
    Ok(())
}
