//! Transaction, Block, merkle root and their hashes (artcoin/core/models.py).
//!
//! Integer fields are `i128` so that any value Python can hold in a realistic
//! transaction is representable; range rules (non-negative, <= MAX_SUPPLY) are
//! consensus checks, not parsing limits.

use crate::params::Params;
use artcoin_crypto::sha256_hex;
use artcoin_primitives::json;

pub const ZERO_ADDR: &str = "0000000000000000000000000000000000000000000000000000000000000000";

/// Actions a user signs (everything except `transfer` is applied by the state machine).
pub const ACTION_TYPES: [&str; 62] = [
    "nft_transfer",
    "nft_merge",
    "validator_register",
    "validator_set_name",
    "validator_exit",
    "validator_commission",
    "validator_slash",
    "stake",
    "unstake",
    "claim",
    "gov_propose",
    "gov_vote",
    // native assets (crate::assets::ASSET_TYPES)
    "shield_deposit",
    "shield_withdraw",
    "spool_deposit",
    "spool_withdraw",
    "spool_transfer",
    "token_create",
    "token_transfer",
    "token_mint",
    "token_burn",
    "collection_create",
    "item_mint",
    "item_transfer",
    "item_burn",
    "listing_create",
    "listing_cancel",
    "listing_buy",
    "auction_create",
    "auction_bid",
    "auction_settle",
    "auction_cancel",
    "order_place",
    "order_cancel",
    "pool_create",
    "pool_add",
    "pool_remove",
    "pool_swap",
    "collection_sale",
    "public_mint",
    "item_mint_batch",
    "item_transfer_batch",
    "token_multisend",
    "name_register",
    "name_renew",
    "name_transfer",
    "name_set_primary",
    "msig_create",
    "msig_deposit",
    "msig_propose",
    "msig_approve",
    "msig_cancel",
    "lock_create",
    "lock_claim",
    "htlc_create",
    "htlc_claim",
    "htlc_refund",
    "art_multisend",
    "token_fair_create",
    "token_fair_mint",
    "token_fair_close",
    "token_fair_unlock",
];

pub fn is_fee_type(t: &str) -> bool {
    t == "transfer" || ACTION_TYPES.contains(&t)
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Transaction {
    pub sender: String,
    pub recipient: String,
    pub amount: i128,
    pub fee: i128,
    pub nonce: i128,
    pub timestamp: i128,
    pub tx_type: String,
    pub memo: String,
    pub signature: String,
    pub public_key: String,
    pub chain_id: String,
}

impl Transaction {
    /// `json.dumps(["artcoin-tx-v2", sender, recipient, amount, fee, nonce, timestamp,
    /// tx_type, memo, chain_id], separators=(",", ":"), ensure_ascii=False)`.
    pub fn signing_payload(&self) -> String {
        let mut s = String::with_capacity(160 + self.memo.len());
        s.push('[');
        s.push_str(&json::string("artcoin-tx-v2"));
        for f in [&self.sender, &self.recipient] {
            s.push(',');
            s.push_str(&json::string(f));
        }
        for n in [self.amount, self.fee, self.nonce, self.timestamp] {
            s.push(',');
            s.push_str(&n.to_string());
        }
        for f in [&self.tx_type, &self.memo, &self.chain_id] {
            s.push(',');
            s.push_str(&json::string(f));
        }
        s.push(']');
        s
    }

    pub fn tx_hash(&self) -> String {
        sha256_hex(self.signing_payload().as_bytes())
    }

    /// Approximate byte size used for fees. NOTE: Python uses `len(str)` (code points)
    /// for signature / public key and the UTF-8 byte length for the memo.
    pub fn size_bytes(&self) -> u128 {
        let mut base: u128 = 200;
        base += self.memo.len() as u128;
        if !self.signature.is_empty() {
            base += (self.signature.chars().count() / 2) as u128;
        }
        if !self.public_key.is_empty() {
            base += (self.public_key.chars().count() / 2) as u128;
        }
        base
    }

    pub fn calc_min_fee(&self, p: &Params) -> u128 {
        (self.size_bytes() * p.fee_per_byte as u128).max(p.min_tx_fee as u128)
    }
}

/// Bitcoin-style merkle root over the hex text of the transaction hashes:
/// `sha256((left + right).encode()).hexdigest()` at every level, last element
/// duplicated on odd layers, 64 zeros for an empty list.
pub fn merkle_root(tx_hashes: &[String]) -> String {
    if tx_hashes.is_empty() {
        return "0".repeat(64);
    }
    let mut layer: Vec<String> = tx_hashes.to_vec();
    while layer.len() > 1 {
        if layer.len() % 2 == 1 {
            let last = layer[layer.len() - 1].clone();
            layer.push(last);
        }
        let mut next = Vec::with_capacity(layer.len() / 2);
        for pair in layer.chunks(2) {
            let mut joined = String::with_capacity(pair[0].len() + pair[1].len());
            joined.push_str(&pair[0]);
            joined.push_str(&pair[1]);
            next.push(sha256_hex(joined.as_bytes()));
        }
        layer = next;
    }
    layer.remove(0)
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Block {
    pub index: i128,
    pub transactions: Vec<Transaction>,
    pub previous_hash: String,
    pub timestamp: i128,
    pub nonce: i128,
    pub miner: String,
    pub difficulty: i128,
    pub merkle_root: String,
    pub hash: String,
}

impl Block {
    /// `sha256(json.dumps(header, sort_keys=True, separators=(",", ":")))`, default
    /// `ensure_ascii=True`. Keys sorted: difficulty, index, merkle_root, miner, nonce,
    /// previous_hash, timestamp.
    pub fn header_json(&self) -> String {
        format!(
            "{{\"difficulty\":{},\"index\":{},\"merkle_root\":{},\"miner\":{},\"nonce\":{},\"previous_hash\":{},\"timestamp\":{}}}",
            self.difficulty,
            self.index,
            json::string_ascii(&self.merkle_root),
            json::string_ascii(&self.miner),
            self.nonce,
            json::string_ascii(&self.previous_hash),
            self.timestamp
        )
    }

    pub fn compute_hash(&self) -> String {
        sha256_hex(self.header_json().as_bytes())
    }

    pub fn total_fees(&self) -> i128 {
        self.transactions
            .iter()
            .filter(|t| is_fee_type(&t.tx_type))
            .map(|t| t.fee)
            .sum()
    }

    pub fn expected_merkle_root(&self) -> String {
        let hashes: Vec<String> = self.transactions.iter().map(|t| t.tx_hash()).collect();
        merkle_root(&hashes)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn merkle_edge_cases() {
        assert_eq!(merkle_root(&[]), "0".repeat(64));
        let a = "a".repeat(64);
        // single element: the root is that element itself
        assert_eq!(merkle_root(&[a.clone()]), a);
        // odd count duplicates the last
        let b = "b".repeat(64);
        let c = "c".repeat(64);
        let three = merkle_root(&[a.clone(), b.clone(), c.clone()]);
        let four = merkle_root(&[a, b, c.clone(), c]);
        assert_eq!(three, four);
    }

    #[test]
    fn header_json_is_sorted_and_compact() {
        let b = Block { index: 3, previous_hash: "p".into(), merkle_root: "m".into(), miner: "é".into(), ..Default::default() };
        assert_eq!(
            b.header_json(),
            "{\"difficulty\":0,\"index\":3,\"merkle_root\":\"m\",\"miner\":\"\\u00e9\",\"nonce\":0,\"previous_hash\":\"p\",\"timestamp\":0}"
        );
    }
}
