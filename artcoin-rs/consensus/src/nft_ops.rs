//! NFT rules: merge tables, merged-NFT construction and the overlay used while a block is validated
//! (artcoin/core/nft.py `create_merged`, artcoin/core/nft_ops.py, the nft part of core/actions.py).

use crate::state::Nft;
use artcoin_crypto::sha256_hex;
use artcoin_primitives::ARTOSHI;
use std::collections::BTreeMap;

pub const RARITY_ORDER: [&str; 6] = ["Common", "Uncommon", "Rare", "Epic", "Legendary", "Mythic"];

pub fn rarity_boost(r: &str) -> u64 {
    match r {
        "Common" => 5,
        "Uncommon" => 15,
        "Rare" => 25,
        "Epic" => 35,
        "Legendary" => 40,
        "Mythic" => 50,
        _ => 5,
    }
}

/// NFTs needed to merge into the next rarity (0 = cannot be merged).
pub fn merge_needed(r: &str) -> usize {
    match r {
        "Common" => 10,
        "Uncommon" => 5,
        "Rare" => 3,
        "Epic" => 2,
        "Legendary" => 2,
        _ => 0,
    }
}

/// Fee burned by a merge, in artoshi (0 for rarities that cannot merge).
pub fn merge_fee(r: &str) -> u64 {
    match r {
        "Common" => 10 * ARTOSHI,
        "Uncommon" => 25 * ARTOSHI,
        "Rare" => 60 * ARTOSHI,
        "Epic" => 150 * ARTOSHI,
        "Legendary" => 400 * ARTOSHI,
        _ => 0,
    }
}

/// Copy-on-write view of the NFT map: changes made while validating a block are visible to the
/// following transactions of the same block, and are only committed when the whole block is valid.
pub struct NftOverlay<'a> {
    base: &'a BTreeMap<String, Nft>,
    changes: BTreeMap<String, Option<Nft>>,
}

impl<'a> NftOverlay<'a> {
    pub fn new(base: &'a BTreeMap<String, Nft>) -> Self {
        NftOverlay { base, changes: BTreeMap::new() }
    }
    pub fn get(&self, id: &str) -> Option<&Nft> {
        match self.changes.get(id) {
            Some(c) => c.as_ref(),
            None => self.base.get(id),
        }
    }
    pub fn put(&mut self, n: Nft) {
        self.changes.insert(n.nft_id.clone(), Some(n));
    }
    pub fn remove(&mut self, id: &str) {
        self.changes.insert(id.to_string(), None);
    }
    pub fn into_changes(self) -> BTreeMap<String, Option<Nft>> {
        self.changes
    }
}

/// `validate_merge(nfts, owner, balance=fee)` -> error text or Ok.
pub fn validate_merge(nfts: &[&Nft], owner: &str) -> Result<(), String> {
    let first = nfts.first().ok_or("No NFTs")?;
    let rarity = first.rarity.as_str();
    if !nfts.iter().all(|n| n.rarity == rarity) {
        return Err("All NFTs must be the same rarity".into());
    }
    let needed = merge_needed(rarity);
    if needed == 0 {
        return Err(format!("{rarity} cannot be merged (top rarity)"));
    }
    if nfts.len() != needed {
        return Err(format!("{rarity} merge needs {needed} NFTs (have {})", nfts.len()));
    }
    for n in nfts {
        if n.owner != owner {
            return Err("NFT is not your property".into());
        }
        if !n.staked_to.is_empty() {
            return Err("NFT is staked -- unstake it first".into());
        }
    }
    Ok(())
}

/// Average in integer ten-thousandths, half-up (`(2*sum + n) // (2*n)`).
fn avg_q(vals: impl Iterator<Item = u64>) -> u64 {
    let v: Vec<u128> = vals.map(|x| x as u128).collect();
    let n = v.len() as u128;
    ((2 * v.iter().sum::<u128>() + n) / (2 * n)) as u64
}

/// `ArtNFT.create_merged(parents, new_rarity, new_boost, owner, seed=tx_hash, timestamp=block_ts)`.
/// `parents` are in transaction order (the stored `parents` list keeps that order).
pub fn create_merged(parents: &[&Nft], owner: &str, seed: &str, timestamp: i128) -> Nft {
    let rarity = parents[0].rarity.as_str();
    let idx = RARITY_ORDER.iter().position(|r| *r == rarity).expect("known rarity");
    let new_rarity = RARITY_ORDER[idx + 1];
    let ids: Vec<String> = parents.iter().map(|n| n.nft_id.clone()).collect();
    let mut sorted = ids.clone();
    sorted.sort();
    let nft_id = sha256_hex(format!("MERGE:{}:{}", sorted.concat(), seed).as_bytes());
    // the oldest parent (first among equal block_idx, like Python's min())
    let oldest = parents.iter().fold(parents[0], |best, n| if n.block_idx < best.block_idx { n } else { best });
    Nft {
        nft_id,
        block_idx: 0,
        block_height: 0,
        miner: oldest.miner.clone(),
        art_score_q: avg_q(parents.iter().map(|n| n.art_score_q)),
        art_hash: oldest.art_hash.clone(),
        symmetry_q: avg_q(parents.iter().map(|n| n.symmetry_q)),
        entropy_q: avg_q(parents.iter().map(|n| n.entropy_q)),
        era: parents.iter().map(|n| n.era).max().unwrap_or(0),
        rarity: new_rarity.to_string(),
        boost_pct: rarity_boost(new_rarity),
        owner: owner.to_string(),
        generation: parents.iter().map(|n| n.generation).max().unwrap_or(0) + 1,
        parents: ids,
        burned_count: parents.iter().map(|n| n.burned_count + 1).sum(),
        timestamp,
        mint_timestamp: timestamp,
        staked_to: String::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn nft(id: &str, rarity: &str, owner: &str, block_idx: i128, score: u64) -> Nft {
        let mut n = Nft::mint(id, block_idx as u64, "m", score, 0, rarity, rarity_boost(rarity), 5);
        n.nft_id = id.to_string();
        n.owner = owner.to_string();
        n
    }

    #[test]
    fn tables() {
        assert_eq!(merge_needed("Common"), 10);
        assert_eq!(merge_fee("Epic"), 150 * ARTOSHI);
        assert_eq!(merge_needed("Mythic"), 0);
    }

    #[test]
    fn merged_nft_fields() {
        let ps: Vec<Nft> = (0..5).map(|i| nft(&format!("n{i}"), "Uncommon", "o", 10 - i as i128, 6000 + i as u64)).collect();
        let refs: Vec<&Nft> = ps.iter().collect();
        assert!(validate_merge(&refs, "o").is_ok());
        assert!(validate_merge(&refs, "x").is_err());
        let m = create_merged(&refs, "o", "seed", 77);
        assert_eq!((m.rarity.as_str(), m.boost_pct, m.generation, m.burned_count), ("Rare", 25, 1, 5));
        assert_eq!(m.art_score_q, 6002);
        assert_eq!(m.miner, "m");
        assert_eq!(m.parents.len(), 5);
        assert_eq!(m.art_hash, "n4"); // lowest block_idx = 6
    }
}
