//! Block <-> JSON text, in the shape Python's `Block.to_dict()` writes (so one SQLite file can be read by both).
//! Reading uses the strict `json.loads` clone: no float, no lone surrogate, no hidden type confusion in the
//! consensus fields; extra keys (`art_score`, `nft`, ...) are ignored.

use crate::models::{Block, Transaction};
use crate::pyjson::{self, PyJson};
use artcoin_primitives::json;
use std::collections::BTreeMap;

fn obj<'a>(v: &'a PyJson, what: &str) -> Result<&'a BTreeMap<String, PyJson>, String> {
    v.as_obj().ok_or_else(|| format!("{what}: not an object"))
}
fn s(m: &BTreeMap<String, PyJson>, k: &str) -> Result<String, String> {
    m.get(k).and_then(|v| v.as_str()).map(|x| x.to_string()).ok_or_else(|| format!("field {k}: missing or not text"))
}
fn i(m: &BTreeMap<String, PyJson>, k: &str) -> Result<i128, String> {
    m.get(k).and_then(|v| v.as_int()).ok_or_else(|| format!("field {k}: missing or not an integer"))
}

pub fn tx_from_value(v: &PyJson) -> Result<Transaction, String> {
    let m = obj(v, "transaction")?;
    Ok(Transaction {
        sender: s(m, "sender")?,
        recipient: s(m, "recipient")?,
        amount: i(m, "amount")?,
        fee: i(m, "fee")?,
        nonce: i(m, "nonce")?,
        timestamp: i(m, "timestamp")?,
        tx_type: s(m, "tx_type")?,
        memo: s(m, "memo")?,
        signature: s(m, "signature")?,
        public_key: s(m, "public_key")?,
        chain_id: m.get("chain_id").map_or(Ok(String::new()), |_| s(m, "chain_id"))?,
    })
}

pub fn block_from_json(text: &str) -> Result<Block, String> {
    let v = pyjson::loads(text).ok_or("block: not valid JSON")?;
    let m = obj(&v, "block")?;
    let txs = match m.get("transactions") {
        Some(PyJson::Arr(a)) => a.iter().map(tx_from_value).collect::<Result<Vec<_>, _>>()?,
        _ => return Err("field transactions: missing or not a list".into()),
    };
    Ok(Block {
        index: i(m, "index")?,
        previous_hash: s(m, "previous_hash")?,
        timestamp: i(m, "timestamp")?,
        nonce: i(m, "nonce")?,
        miner: s(m, "miner")?,
        difficulty: i(m, "difficulty")?,
        merkle_root: s(m, "merkle_root")?,
        hash: s(m, "hash")?,
        transactions: txs,
    })
}

fn tx_to_json(t: &Transaction) -> String {
    format!(
        "{{\"sender\": {}, \"recipient\": {}, \"amount\": {}, \"fee\": {}, \"nonce\": {}, \"timestamp\": {}, \"tx_type\": {}, \"memo\": {}, \"signature\": {}, \"public_key\": {}, \"chain_id\": {}}}",
        json::string_ascii(&t.sender),
        json::string_ascii(&t.recipient),
        t.amount,
        t.fee,
        t.nonce,
        t.timestamp,
        json::string_ascii(&t.tx_type),
        json::string_ascii(&t.memo),
        json::string_ascii(&t.signature),
        json::string_ascii(&t.public_key),
        json::string_ascii(&t.chain_id)
    )
}

/// Exact bytes the transaction takes inside a block's JSON (`Transaction.wire_size()`): its JSON plus the ", " separator.
pub fn tx_wire_size(t: &Transaction) -> usize {
    tx_to_json(t).len() + 2
}

/// What Python's `json.dumps(block.to_dict())` would contain for a freshly accepted block
/// (`art_score` and `nft` are display data derived from the hash and are left empty).
pub fn block_to_json(b: &Block) -> String {
    let txs: Vec<String> = b.transactions.iter().map(tx_to_json).collect();
    format!(
        "{{\"index\": {}, \"transactions\": [{}], \"previous_hash\": {}, \"timestamp\": {}, \"nonce\": {}, \"miner\": {}, \"difficulty\": {}, \"merkle_root\": {}, \"hash\": {}, \"art_score\": {{}}, \"nft\": null}}",
        b.index,
        txs.join(", "),
        json::string_ascii(&b.previous_hash),
        b.timestamp,
        b.nonce,
        json::string_ascii(&b.miner),
        b.difficulty,
        json::string_ascii(&b.merkle_root),
        json::string_ascii(&b.hash)
    )
}

/// The bytes `MAX_BLOCK_BYTES` limits (`Block.consensus_size` in Python): the text above, so the same number on every node,
/// whatever spacing, escapes, extra keys or display data the sender's copy had.
pub fn consensus_size(b: &Block) -> usize {
    block_to_json(b).len()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_and_python_shape() {
        let b = Block {
            index: 7,
            previous_hash: "p".into(),
            timestamp: 5,
            nonce: 9,
            miner: "mé".into(),
            difficulty: 3,
            merkle_root: "m".into(),
            hash: "h".into(),
            transactions: vec![Transaction { sender: "a".into(), recipient: "b".into(), amount: 1, fee: 2, nonce: 3, timestamp: 4, tx_type: "transfer".into(), memo: "q\"é".into(), signature: "s".into(), public_key: "k".into(), chain_id: "c".into() }],
        };
        let text = block_to_json(&b);
        assert_eq!(block_from_json(&text).unwrap(), b);
        // extra keys and Python's float display fields are ignored
        let with_extra = text.replace("\"art_score\": {}", "\"art_score\": {\"total\": 0.6623, \"x\": NaN}");
        assert_eq!(block_from_json(&with_extra).unwrap(), b);
        assert!(block_from_json("[]").is_err());
        assert!(block_from_json(&text.replace("\"amount\": 1", "\"amount\": 1.5")).is_err());
    }
}
