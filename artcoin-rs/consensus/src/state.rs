//! Consensus state and its canonical digest (`state_hash`).
//!
//! `view()` must produce, byte for byte, what `artcoin/core/state_hash.py::state_view` produces.

use crate::assets::AssetState;
use crate::governance::Governance;
use crate::registry::Registry;
use crate::utxo::UtxoSet;
use artcoin_crypto::sha256_hex;
use artcoin_primitives::json::Json;
use num_bigint::BigUint;
use std::collections::{BTreeMap, BTreeSet};

pub const STATE_HASH_VERSION: &str = "artcoin-state-v2";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Nft {
    pub nft_id: String,
    pub block_idx: i128,
    pub block_height: i128,
    pub miner: String,
    pub art_score_q: u64,
    pub art_hash: String,
    pub symmetry_q: u64,
    pub entropy_q: u64,
    pub era: u64,
    pub rarity: String,
    pub boost_pct: u64,
    pub owner: String,
    pub generation: i128,
    pub parents: Vec<String>,
    pub burned_count: i128,
    pub timestamp: i128,
    pub mint_timestamp: i128,
    pub staked_to: String,
}

impl Nft {
    /// `ArtNFT.create(block_hash, block_idx, miner, score, era, rarity, boost, timestamp=...)`.
    /// NOTE: the Python mint never passes symmetry/entropy, so both are 0 for minted NFTs.
    pub fn mint(block_hash: &str, block_idx: u64, miner: &str, total_q: u64, era: u64, rarity: &str, boost: u64, timestamp: i128) -> Nft {
        let id = sha256_hex(format!("NFT:{}:{}", block_hash, block_idx).as_bytes());
        Nft {
            nft_id: id,
            block_idx: block_idx as i128,
            block_height: block_idx as i128,
            miner: miner.to_string(),
            art_score_q: total_q,
            art_hash: block_hash.to_string(),
            symmetry_q: 0,
            entropy_q: 0,
            era,
            rarity: rarity.to_string(),
            boost_pct: boost,
            owner: miner.to_string(),
            generation: 0,
            parents: vec![],
            burned_count: 0,
            timestamp,
            mint_timestamp: timestamp,
            staked_to: String::new(),
        }
    }

    fn view(&self) -> Json {
        Json::obj([
            ("nft_id", Json::str(&self.nft_id)),
            ("block_idx", Json::Int(self.block_idx)),
            ("block_height", Json::Int(self.block_height)),
            ("miner", Json::str(&self.miner)),
            ("art_score_q", Json::Int(self.art_score_q as i128)),
            ("art_hash", Json::str(&self.art_hash)),
            ("symmetry_q", Json::Int(self.symmetry_q as i128)),
            ("entropy_q", Json::Int(self.entropy_q as i128)),
            ("era", Json::Int(self.era as i128)),
            ("rarity", Json::str(&self.rarity)),
            ("boost_pct", Json::Int(self.boost_pct as i128)),
            ("owner", Json::str(&self.owner)),
            ("generation", Json::Int(self.generation)),
            ("parents", Json::Arr(self.parents.iter().map(|p| Json::str(p)).collect())),
            ("burned_count", Json::Int(self.burned_count)),
            ("timestamp", Json::Int(self.timestamp)),
            ("mint_timestamp", Json::Int(self.mint_timestamp)),
            ("staked_to", Json::str(&self.staked_to)),
        ])
    }
}

/// Everything that is consensus state (stage A: no validators / governance yet).
#[derive(Debug, Clone)]
pub struct State {
    pub tip_height: u64,
    pub tip_hash: String,
    pub chain_id: String,
    pub difficulty: u64,
    pub anchor_target: BigUint,
    pub anchor_time: Option<i128>,
    /// Timestamp of block #1 (Python back-fills `anchor_time` from it when PoW is off).
    pub block1_ts: Option<i128>,
    pub reward_pool: i128,
    pub account_nonces: BTreeMap<String, i128>,
    pub utxo: UtxoSet,
    pub nfts: BTreeMap<String, Nft>,
    pub attest_book: BTreeMap<i128, BTreeSet<String>>,
    pub registry: Registry,
    pub governance: Governance,
    /// native tokens, NFT collections, marketplace, order book and pools
    pub assets: AssetState,
}

impl State {
    pub fn view(&self) -> Json {
        // Python normalises a missing anchor_time to the timestamp of block 1 once a block exists.
        let anchor_time = match (self.anchor_time, self.block1_ts) {
            (Some(t), _) => Json::Int(t),
            (None, Some(t)) if self.tip_height >= 1 => Json::Int(t),
            _ => Json::Null,
        };
        let utxo = self
            .utxo
            .unspent_marked_in_order()
            .into_iter()
            .map(|(h, i, o, a, b, m)| {
                let mut row = vec![Json::Str(h), Json::Int(i), Json::Str(o), Json::Int(a), Json::Int(b)];
                if m != 0 {
                    row.push(Json::Int(m as i128)); // a locked output carries a 6th element: 1 minted, 2 unshield payout
                }
                Json::Arr(row)
            })
            .collect();
        Json::obj([
            ("tip", Json::obj([("height", Json::Int(self.tip_height as i128)), ("hash", Json::str(&self.tip_hash))])),
            ("chain_id", Json::str(&self.chain_id)),
            ("difficulty", Json::Int(self.difficulty as i128)),
            ("anchor_target", Json::Str(format!("{:x}", self.anchor_target))),
            ("anchor_time", anchor_time),
            ("reward_pool", Json::Int(self.reward_pool)),
            (
                "account_nonces",
                Json::Obj(
                    self.account_nonces
                        .iter()
                        .filter(|(_, n)| **n != 0)
                        .map(|(a, n)| (a.clone(), Json::Int(*n)))
                        .collect(),
                ),
            ),
            ("utxo", Json::Arr(utxo)),
            ("nfts", Json::Obj(self.nfts.iter().map(|(k, n)| (k.clone(), n.view())).collect())),
            ("registry", self.registry.view()),
            ("governance", self.governance.view()),
            (
                "attest_book",
                Json::Obj(
                    self.attest_book
                        .iter()
                        .filter(|(_, v)| !v.is_empty())
                        .map(|(h, v)| (h.to_string(), Json::Arr(v.iter().map(|a| Json::str(a)).collect())))
                        .collect(),
                ),
            ),
            ("assets", self.assets.view()),
        ])
    }

    /// `sha256("artcoin-state-v2" || 0x00 || canonical_json(view))`.
    pub fn hash(&self) -> String {
        hash_view(&self.view())
    }
}

pub fn hash_view(view: &Json) -> String {
    let mut data = Vec::new();
    data.extend_from_slice(STATE_HASH_VERSION.as_bytes());
    data.push(0);
    data.extend_from_slice(view.canonical().as_bytes());
    sha256_hex(&data)
}
