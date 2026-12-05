//! UTXO set -- a faithful port of artcoin/core/utxo.py, quirks included.
//!
//! Quirks that are part of consensus today and are therefore reproduced exactly:
//!  * spending is FIFO over the owner's oldest unspent outputs, change goes to a new
//!    output keyed `sha256("change:{addr}:{spent}:{height}:{tx_hash}"):99`;
//!  * if the owner holds fewer coins than the amount, ALL of them are spent and no
//!    change is made (the balance rules reject such a block earlier);
//!  * outputs with amount <= 0 are never stored.

use crate::models::{Block, ZERO_ADDR};
use artcoin_crypto::sha256_hex;
use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Utxo {
    pub tx_hash: String,
    pub out_idx: i128,
    pub owner: String,
    pub amount: i128,
    pub block_idx: i128,
    pub spent: bool,
    /// lock kind: 0 = none, 1 = newly minted money (coinbase / claim: locked for `maturity` blocks),
    /// 2 = money paid out of a shield / staking pool (unshield: locked for `unshield_delay` blocks)
    pub mint: u8,
}

#[derive(Debug, Clone, Default)]
pub struct UtxoSet {
    utxos: BTreeMap<String, Utxo>,
    /// keys in creation order (Python's dict order): the FIFO spending order of an owner is its subsequence
    order: Vec<String>,
    by_owner: BTreeMap<String, Vec<String>>,
    balances: BTreeMap<String, i128>,
    /// owner -> keys of mint outputs that may still be immature (kept tiny: pruned after every block)
    mints: BTreeMap<String, Vec<String>>,
    /// `C.COINBASE_MATURITY` (1 = spendable in the next block)
    maturity: i128,
    /// `C.UNSHIELD_DELAY` (1 = spendable in the next block)
    unshield_delay: i128,
}

fn key(tx_hash: &str, out_idx: i128) -> String {
    format!("{}:{}", tx_hash, out_idx)
}

impl UtxoSet {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn set_maturity(&mut self, maturity: i128) {
        self.maturity = maturity.max(1);
    }

    pub fn set_unshield_delay(&mut self, delay: i128) {
        self.unshield_delay = delay.max(1);
    }

    fn maturity(&self) -> i128 {
        self.maturity.max(1)
    }

    fn unshield_delay(&self) -> i128 {
        self.unshield_delay.max(1)
    }

    fn is_mature(&self, u: &Utxo, at_block: i128) -> bool {
        let wait = match u.mint {
            0 => return true,
            2 => self.unshield_delay(),
            _ => self.maturity(),
        };
        u.block_idx + wait <= at_block
    }

    /// Artoshi of `address` minted too recently to be spent in block `at_block`.
    pub fn immature(&self, address: &str, at_block: i128) -> i128 {
        self.mints
            .get(address)
            .map(|ks| ks.iter().filter_map(|k| self.utxos.get(k)).filter(|u| !u.spent && !self.is_mature(u, at_block)).map(|u| u.amount).sum())
            .unwrap_or(0)
    }

    /// Balance a transaction in block `at_block` can spend (total minus immature mints).
    pub fn get_spendable(&self, address: &str, at_block: i128) -> i128 {
        (*self.balances.get(address).unwrap_or(&0) - self.immature(address, at_block)).max(0)
    }

    pub fn add(&mut self, tx_hash: &str, out_idx: i128, owner: &str, amount: i128, block_idx: i128) {
        self.add_out(tx_hash, out_idx, owner, amount, block_idx, 0);
    }

    /// An output of newly created money (coinbase, claim): locked until it has matured.
    pub fn add_mint(&mut self, tx_hash: &str, out_idx: i128, owner: &str, amount: i128, block_idx: i128) {
        self.add_out(tx_hash, out_idx, owner, amount, block_idx, 1);
    }

    /// An output with an explicit lock kind (0 none, 1 minted, 2 unshield payout).
    pub fn add_locked(&mut self, tx_hash: &str, out_idx: i128, owner: &str, amount: i128, block_idx: i128, lock: u8) {
        self.add_out(tx_hash, out_idx, owner, amount, block_idx, lock);
    }

    fn add_out(&mut self, tx_hash: &str, out_idx: i128, owner: &str, amount: i128, block_idx: i128, mint: u8) {
        if amount <= 0 {
            return;
        }
        let k = key(tx_hash, out_idx);
        if !self.utxos.contains_key(&k) {
            self.order.push(k.clone());
        }
        self.utxos.insert(
            k.clone(),
            Utxo {
                tx_hash: tx_hash.to_string(),
                out_idx,
                owner: owner.to_string(),
                amount,
                block_idx,
                spent: false,
                mint,
            },
        );
        if mint != 0 {
            self.mints.entry(owner.to_string()).or_default().push(k.clone());
        }
        self.by_owner.entry(owner.to_string()).or_default().push(k);
        *self.balances.entry(owner.to_string()).or_insert(0) += amount;
    }

    pub fn get_balance(&self, address: &str) -> i128 {
        (*self.balances.get(address).unwrap_or(&0)).max(0)
    }

    pub fn is_unspent(&self, tx_hash: &str, out_idx: i128) -> bool {
        self.utxos.get(&key(tx_hash, out_idx)).map_or(false, |u| !u.spent)
    }

    pub fn total_supply(&self) -> i128 {
        self.utxos.values().filter(|u| !u.spent).map(|u| u.amount).sum()
    }

    pub fn process_block(&mut self, block: &Block) {
        for tx in &block.transactions {
            let h = tx.tx_hash();
            if tx.recipient != ZERO_ADDR && tx.recipient != "ArtCoin_Genesis" {
                self.add_out(&h, 0, &tx.recipient, tx.amount, block.index, u8::from(tx.tx_type == "coinbase"));
            }
            if tx.sender != ZERO_ADDR && tx.tx_type != "coinbase" {
                self.deduct(&tx.sender, tx.amount + tx.fee, block.index, &h);
            }
        }
        self.prune_mints(block.index);
    }

    /// Forget mint outputs that are spent or mature for every block from `block_idx` on.
    fn prune_mints(&mut self, block_idx: i128) {
        let owners: Vec<String> = self.mints.keys().cloned().collect();
        for o in owners {
            let keep: Vec<String> = self.mints[&o]
                .iter()
                .filter(|k| self.utxos.get(*k).map_or(false, |u| !u.spent && !self.is_mature(u, block_idx)))
                .cloned()
                .collect();
            if keep.is_empty() {
                self.mints.remove(&o);
            } else {
                self.mints.insert(o, keep);
            }
        }
    }

    fn deduct(&mut self, address: &str, total: i128, block_idx: i128, reference: &str) {
        let mut remaining = total;
        if remaining <= 0 {
            return;
        }
        let mut total_spent: i128 = 0;
        let keys: Vec<String> = self.by_owner.get(address).cloned().unwrap_or_default();
        for k in keys {
            if remaining <= 0 {
                break;
            }
            let mature = self.utxos.get(&k).map_or(true, |u| self.is_mature(u, block_idx));
            if let Some(u) = self.utxos.get_mut(&k) {
                if !u.spent && mature {
                    u.spent = true;
                    *self.balances.entry(address.to_string()).or_insert(0) -= u.amount;
                    total_spent += u.amount;
                    remaining -= u.amount;
                }
            }
        }
        let change = total_spent - total;
        if change > 0 {
            let reference_part = if reference.is_empty() {
                self.utxos.len().to_string()
            } else {
                reference.to_string()
            };
            let change_key = sha256_hex(
                format!("change:{}:{}:{}:{}", address, total_spent, block_idx, reference_part)
                    .as_bytes(),
            );
            self.add(&change_key, 99, address, change, block_idx);
        }
    }

    /// Rebuild from unspent outputs listed in CREATION order (a snapshot). Spent outputs are not restored: they
    /// can never matter again.
    pub fn from_unspent_in_order(list: &[(String, i128, String, i128, i128)]) -> UtxoSet {
        let mut u = UtxoSet::new();
        for (h, i, o, a, b) in list {
            u.add(h, *i, o, *a, *b);
        }
        u
    }

    /// Like `from_unspent_in_order`, with the mint marker (`(.., block_idx, mint)`).
    pub fn from_unspent_marked(list: &[(String, i128, String, i128, i128, u8)], maturity: i128) -> UtxoSet {
        let mut u = UtxoSet::new();
        u.set_maturity(maturity);
        for (h, i, o, a, b, m) in list {
            u.add_out(h, *i, o, *a, *b, *m);
        }
        u
    }

    /// Unspent outputs in creation order WITH the mint marker (what `state_view()["utxo"]` shows).
    pub fn unspent_marked_in_order(&self) -> Vec<(String, i128, String, i128, i128, u8)> {
        self.order
            .iter()
            .filter_map(|k| self.utxos.get(k))
            .filter(|u| !u.spent)
            .map(|u| (u.tx_hash.clone(), u.out_idx, u.owner.clone(), u.amount, u.block_idx, u.mint))
            .collect()
    }

    /// Unspent outputs in CREATION order (the order `state_view()["utxo"]` uses).
    pub fn unspent_in_order(&self) -> Vec<(String, i128, String, i128, i128)> {
        self.order
            .iter()
            .filter_map(|k| self.utxos.get(k))
            .filter(|u| !u.spent)
            .map(|u| (u.tx_hash.clone(), u.out_idx, u.owner.clone(), u.amount, u.block_idx))
            .collect()
    }

    /// Unspent outputs as `(tx_hash, out_idx, owner, amount, block_idx)`, sorted like
    /// `state_view()["utxo"]` in the Python reference.
    pub fn unspent_sorted(&self) -> Vec<(String, i128, String, i128, i128)> {
        let mut v: Vec<_> = self
            .utxos
            .values()
            .filter(|u| !u.spent)
            .map(|u| (u.tx_hash.clone(), u.out_idx, u.owner.clone(), u.amount, u.block_idx))
            .collect();
        v.sort();
        v
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::models::Transaction;

    fn tx(sender: &str, recipient: &str, amount: i128, fee: i128, kind: &str, nonce: i128) -> Transaction {
        Transaction {
            sender: sender.into(),
            recipient: recipient.into(),
            amount,
            fee,
            nonce,
            tx_type: kind.into(),
            ..Default::default()
        }
    }

    #[test]
    fn coinbase_then_spend_with_change() {
        let mut u = UtxoSet::new();
        let b1 = Block {
            index: 1,
            transactions: vec![tx(ZERO_ADDR, "alice", 100, 0, "coinbase", 1)],
            ..Default::default()
        };
        u.process_block(&b1);
        assert_eq!(u.get_balance("alice"), 100);
        let b2 = Block {
            index: 2,
            transactions: vec![
                tx(ZERO_ADDR, "miner", 5, 0, "coinbase", 2),
                tx("alice", "bob", 30, 1, "transfer", 1),
            ],
            ..Default::default()
        };
        u.process_block(&b2);
        assert_eq!(u.get_balance("alice"), 69);
        assert_eq!(u.get_balance("bob"), 30);
        assert_eq!(u.total_supply(), 104); // 1 fee artoshi is not re-minted here (coinbase carries it)
    }

    #[test]
    fn zero_amount_output_is_not_stored() {
        let mut u = UtxoSet::new();
        u.add("h", 0, "a", 0, 1);
        assert_eq!(u.total_supply(), 0);
    }
}
