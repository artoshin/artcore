//! Fixed-price listings and English auctions (`artcoin/core/market.py`; docs/21-assets.md, section 6).
//! The sale settlement, custody and rounding rules are identical to the Python reference.

use super::*;

fn expiry_ok(block_index: i128, expires: Option<i128>) -> bool {
    match expires {
        Some(e) => e == 0 || (block_index < e && e <= block_index + MAX_LISTING_BLOCKS),
        None => false,
    }
}

/// Hand the custody of listing / auction `rid` (an item or a token lot) to address `to`.
fn release_item(st: &mut AssetState, collection: &str, token: i128, to: &str) {
    let key = format!("{collection}:{token}");
    st.items.get_mut(&key).expect("custody item exists").owner = to.to_string();
}

fn release_name(st: &mut AssetState, name: &str, to: &str) {
    st.names.get_mut(name).expect("custody name exists").owner = to.to_string();
}

/// The sender must own the active name in the memo and it must stay active until height `until` (`market._name_problem`).
fn name_ok(st: &AssetState, tx: &Tx, d: &M, until: i128) -> R {
    let expires = names::owned_active(st, text(d, "name"), tx.sender, tx.block_index)?;
    if until > expires {
        bad!("The sale must end before the name expires");
    }
    Ok(())
}

fn release_lot(st: &mut AssetState, rid: &str, asset: &str, qty: i128, to: &str) {
    st.add_bal(asset, &custody_holder(rid), -qty);
    st.add_bal(asset, to, qty);
}

/// Check that the memo's ArtNFT exists, belongs to the sender and is not locked by a validator (`market._artnft_problem`).
fn artnft_ok(tx: &Tx) -> R {
    match &tx.nft {
        None => bad!("NFT not found"),
        Some((owner, _)) if owner != tx.sender => bad!("Not your NFT"),
        Some((_, true)) => bad!("NFT is locked by a validator"),
        Some(_) => Ok(()),
    }
}

/// Pay out a sale of `price` artoshi: protocol fee (validator pool), royalty (items), proceeds (seller).
fn settle_sale(st: &AssetState, tx: &Tx, out: &mut Out, seller: &str, collection: Option<&str>, price: i128) {
    let fee = price * MARKET_FEE_BPS / 10_000;
    let mut royalty = 0;
    if let Some(cid) = collection {
        let col = &st.collections[cid];
        royalty = price * col.royalty_bps / 10_000;
        pay(out, tx, &col.creator, royalty);
    }
    pool_fee(out, fee);
    pay(out, tx, seller, price - fee - royalty);
}

// -- fixed-price listings ------------------------------------------------------------------------------------

pub fn listing_create(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    let kind = text(d, "kind");
    match kind {
        Some("item") => {
            if !check_keys(d, &["kind", "collection", "token", "price"], &["expires"]) {
                bad!("Invalid listing_create payload");
            }
        }
        Some("token") => {
            if !check_keys(d, &["kind", "asset", "qty", "price"], &["expires"]) {
                bad!("Invalid listing_create payload");
            }
        }
        Some("artnft") => {
            if !check_keys(d, &["kind", "nft", "price"], &["expires"]) {
                bad!("Invalid listing_create payload");
            }
        }
        Some("name") => {
            if !check_keys(d, &["kind", "name", "price", "expires"], &[]) {
                bad!("Invalid listing_create payload");
            }
        }
        _ => bad!("Invalid listing kind"),
    }
    let price = match int(d, "price") {
        Some(p) if (MIN_FILL_QUOTE..=tx.max_supply).contains(&p) => p,
        _ => bad!("Invalid price"),
    };
    let expires = if d.contains_key("expires") { int(d, "expires") } else { Some(0) };
    if !expiry_ok(tx.block_index, expires) || (kind == Some("name") && expires == Some(0)) {
        bad!("Invalid expiry height");
    }
    let expires = expires.unwrap();
    if count_where(&st.listings, |l| l.seller == tx.sender) >= MAX_LISTINGS_PER_ADDRESS {
        bad!("Too many open listings for this address");
    }
    let lid = next_id(tx);
    if st.listings.contains_key(&lid) {
        bad!("Listing id collision");
    }
    let mut rec = Listing {
        seller: tx.sender.to_string(), is_item: kind == Some("item"), price, expires, created: tx.block_index,
        collection: String::new(), token: 0, asset: String::new(), qty: 0, nft: String::new(), name: String::new(),
    };
    if kind == Some("name") {
        name_ok(st, tx, d, expires)?;
        rec.name = text(d, "name").unwrap().to_string();
        release_name(st, &rec.name, &custody_holder(&lid));
    } else if kind == Some("artnft") {
        artnft_ok(tx)?;
        rec.nft = text(d, "nft").unwrap().to_string();
        out.nft_moves.push((rec.nft.clone(), custody_holder(&lid)));
    } else if rec.is_item {
        let (key, owner) = match find_item(st, d) {
            Some((k, it)) => (k, it.owner.clone()),
            None => bad!("Item not found"),
        };
        if owner != tx.sender {
            bad!("Not your item");
        }
        rec.collection = text(d, "collection").unwrap().to_string();
        rec.token = int(d, "token").unwrap();
        st.items.get_mut(&key).unwrap().owner = custody_holder(&lid);
    } else {
        let asset = match text(d, "asset") {
            Some(a) if st.tokens.contains_key(a) => a.to_string(),
            _ => bad!("Token not found"),
        };
        let qty = match int(d, "qty") {
            Some(q) if q > 0 && st.bal(&asset, tx.sender) >= q => q,
            _ => bad!("Invalid quantity or insufficient token balance"),
        };
        rec.asset = asset.clone();
        rec.qty = qty;
        st.add_bal(&asset, tx.sender, -qty);
        st.add_bal(&asset, &custody_holder(&lid), qty);
    }
    st.listings.insert(lid, rec);
    Ok(())
}

pub fn listing_cancel(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["listing"], &[]) {
        bad!("Invalid listing_cancel payload");
    }
    let lid = match text(d, "listing") {
        Some(l) if st.listings.contains_key(l) => l.to_string(),
        _ => bad!("Listing not found"),
    };
    let rec = st.listings[&lid].clone();
    if rec.seller != tx.sender {
        bad!("Not your listing");
    }
    if !rec.name.is_empty() {
        release_name(st, &rec.name, &rec.seller);
    } else if !rec.nft.is_empty() {
        out.nft_moves.push((rec.nft.clone(), rec.seller.clone()));
    } else if rec.is_item {
        release_item(st, &rec.collection, rec.token, &rec.seller);
    } else {
        release_lot(st, &lid, &rec.asset, rec.qty, &rec.seller);
    }
    st.listings.remove(&lid);
    Ok(())
}

pub fn buy_amount(st: &AssetState, d: &M) -> Option<i128> {
    st.listings.get(text(d, "listing")?).map(|l| l.price)
}

pub fn listing_buy(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["listing"], &[]) {
        bad!("Invalid listing_buy payload");
    }
    let lid = text(d, "listing").unwrap().to_string();
    let rec = match st.listings.get(&lid) {
        Some(r) => r.clone(),
        None => bad!("Listing not found"),
    };
    if rec.expires != 0 && tx.block_index >= rec.expires {
        bad!("Listing has expired");
    }
    if !rec.name.is_empty() {
        release_name(st, &rec.name, tx.sender);
        settle_sale(st, tx, out, &rec.seller, None, rec.price);
    } else if !rec.nft.is_empty() {
        out.nft_moves.push((rec.nft.clone(), tx.sender.to_string()));
        settle_sale(st, tx, out, &rec.seller, None, rec.price);
    } else if rec.is_item {
        release_item(st, &rec.collection, rec.token, tx.sender);
        settle_sale(st, tx, out, &rec.seller, Some(&rec.collection), rec.price);
    } else {
        release_lot(st, &lid, &rec.asset, rec.qty, tx.sender);
        settle_sale(st, tx, out, &rec.seller, None, rec.price);
    }
    st.listings.remove(&lid);
    Ok(())
}

// -- English auctions ----------------------------------------------------------------------------------------------

pub fn auction_create(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    let artnft = d.contains_key("nft");
    let aname = !artnft && d.contains_key("name");
    let keys: &[&str] = if artnft {
        &["nft", "reserve", "duration", "min_increment_bps"]
    } else if aname {
        &["name", "reserve", "duration", "min_increment_bps"]
    } else {
        &["collection", "token", "reserve", "duration", "min_increment_bps"]
    };
    if !check_keys(d, keys, &[]) {
        bad!("Invalid auction_create payload");
    }
    let reserve = match int(d, "reserve") {
        Some(r) if (MIN_FILL_QUOTE..=tx.max_supply).contains(&r) => r,
        _ => bad!("Invalid reserve price"),
    };
    let duration = match int(d, "duration") {
        Some(v) if (MIN_AUCTION_BLOCKS..=MAX_AUCTION_BLOCKS).contains(&v) => v,
        _ => bad!("Invalid auction duration"),
    };
    let inc = match int(d, "min_increment_bps") {
        Some(v) if (0..=10_000).contains(&v) => v,
        _ => bad!("Invalid min_increment_bps"),
    };
    let mut key = String::new();
    if artnft {
        artnft_ok(tx)?;
    } else if aname {
        name_ok(st, tx, d, tx.block_index + duration)?;
    } else {
        let owner = match find_item(st, d) {
            Some((k, it)) => {
                key = k;
                it.owner.clone()
            }
            None => bad!("Item not found"),
        };
        if owner != tx.sender {
            bad!("Not your item");
        }
    }
    if count_where(&st.auctions, |a| a.seller == tx.sender) + count_where(&st.listings, |l| l.seller == tx.sender)
        >= MAX_LISTINGS_PER_ADDRESS
    {
        bad!("Too many open listings for this address");
    }
    let aid = next_id(tx);
    if st.auctions.contains_key(&aid) {
        bad!("Auction id collision");
    }
    let mut au = Auction {
        seller: tx.sender.to_string(), nft: String::new(), name: String::new(), collection: String::new(), token: 0, reserve,
        end: tx.block_index + duration, inc, bidder: String::new(), bid: 0, created: tx.block_index,
    };
    if aname {
        au.name = text(d, "name").unwrap().to_string();
        release_name(st, &au.name, &custody_holder(&aid));
    } else if artnft {
        au.nft = text(d, "nft").unwrap().to_string();
        out.nft_moves.push((au.nft.clone(), custody_holder(&aid)));
    } else {
        au.collection = text(d, "collection").unwrap().to_string();
        au.token = int(d, "token").unwrap();
        st.items.get_mut(&key).unwrap().owner = custody_holder(&aid);
    }
    st.auctions.insert(aid, au);
    Ok(())
}

pub fn bid_amount(d: &M) -> Option<i128> {
    match int(d, "amount") {
        Some(a) if a > 0 => Some(a),
        _ => None,
    }
}

pub fn auction_bid(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["auction", "amount"], &[]) {
        bad!("Invalid auction_bid payload");
    }
    let aid = match text(d, "auction") {
        Some(a) if st.auctions.contains_key(a) => a.to_string(),
        _ => bad!("Auction not found"),
    };
    let mut au = st.auctions[&aid].clone();
    if tx.block_index >= au.end {
        bad!("Auction has ended");
    }
    if tx.sender == au.seller {
        bad!("The seller cannot bid");
    }
    let amount = int(d, "amount").unwrap();
    if au.bid == 0 {
        if amount < au.reserve {
            bad!("Bid is below the reserve price");
        }
    } else if amount < au.bid + std::cmp::max(1, au.bid * au.inc / 10_000) {
        bad!("Bid is below the minimum increment");
    }
    if au.bid != 0 {
        pay(out, tx, &au.bidder, au.bid); // refund the outbid bidder
    }
    st.add_custody_art(amount - au.bid);
    au.bidder = tx.sender.to_string();
    au.bid = amount;
    if au.end - tx.block_index <= AUCTION_EXTENSION_BLOCKS {
        au.end = tx.block_index + AUCTION_EXTENSION_BLOCKS;
    }
    st.auctions.insert(aid, au);
    Ok(())
}

pub fn auction_settle(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["auction"], &[]) {
        bad!("Invalid auction_settle payload");
    }
    let aid = match text(d, "auction") {
        Some(a) if st.auctions.contains_key(a) => a.to_string(),
        _ => bad!("Auction not found"),
    };
    let au = st.auctions[&aid].clone();
    if tx.block_index < au.end {
        bad!("Auction has not ended yet");
    }
    if au.bid != 0 {
        if !au.name.is_empty() {
            release_name(st, &au.name, &au.bidder);
            settle_sale(st, tx, out, &au.seller, None, au.bid);
        } else if au.nft.is_empty() {
            release_item(st, &au.collection, au.token, &au.bidder);
            settle_sale(st, tx, out, &au.seller, Some(&au.collection), au.bid);
        } else {
            out.nft_moves.push((au.nft.clone(), au.bidder.clone()));
            settle_sale(st, tx, out, &au.seller, None, au.bid);
        }
        st.add_custody_art(-au.bid);
    } else if !au.name.is_empty() {
        release_name(st, &au.name, &au.seller);
    } else if au.nft.is_empty() {
        release_item(st, &au.collection, au.token, &au.seller);
    } else {
        out.nft_moves.push((au.nft.clone(), au.seller.clone()));
    }
    st.auctions.remove(&aid);
    Ok(())
}

pub fn auction_cancel(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["auction"], &[]) {
        bad!("Invalid auction_cancel payload");
    }
    let aid = match text(d, "auction") {
        Some(a) if st.auctions.contains_key(a) => a.to_string(),
        _ => bad!("Auction not found"),
    };
    let au = st.auctions[&aid].clone();
    if au.seller != tx.sender {
        bad!("Not your auction");
    }
    if au.bid != 0 {
        bad!("An auction with bids cannot be cancelled");
    }
    if !au.name.is_empty() {
        release_name(st, &au.name, &au.seller);
    } else if au.nft.is_empty() {
        release_item(st, &au.collection, au.token, &au.seller);
    } else {
        out.nft_moves.push((au.nft.clone(), au.seller.clone()));
    }
    st.auctions.remove(&aid);
    Ok(())
}
