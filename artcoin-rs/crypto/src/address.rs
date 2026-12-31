use crate::hash::sha256;
use crate::pyhex;

/// domain tag of the address hash (`security.ADDRESS_TAG`)
pub const ADDRESS_TAG: &[u8] = b"artcoin-addr-v1";
/// 64-byte ECDSA public key + 32-byte rescue commitment (`security.SPEND_KEY_BYTES`)
pub const SPEND_KEY_BYTES: usize = 96;
/// "ART1" + 64 hex payload + 8 hex checksum
pub const ADDRESS_LEN: usize = 76;

/// `ART1` + hex(SHA-256("artcoin-addr-v1" || spend key)) + 8 hex checksum (first 4 bytes of double SHA-256 of the hash).
/// Returns `None` where Python raises (the spend key is not hex, or not 96 bytes).
pub fn derive_address(spend_key_hex: &str) -> Option<String> {
    let key = pyhex::from_hex(spend_key_hex)?;
    if key.len() != SPEND_KEY_BYTES {
        return None;
    }
    let mut pre = ADDRESS_TAG.to_vec();
    pre.extend_from_slice(&key);
    let h = sha256(&pre);
    let cs = sha256(&sha256(&h));
    Some(format!("ART1{}{}", hex::encode(h), hex::encode(&cs[..4])))
}

/// `re.fullmatch(r"ART1[0-9a-f]{72}", addr)` and a correct checksum.
pub fn is_valid_address(addr: &str) -> bool {
    let b = addr.as_bytes();
    if b.len() != ADDRESS_LEN || &b[..4] != b"ART1" {
        return false;
    }
    if !b[4..].iter().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
        return false;
    }
    let payload = match hex::decode(&addr[4..68]) {
        Ok(p) => p,
        Err(_) => return false,
    };
    let cs = sha256(&sha256(&payload));
    addr[68..] == hex::encode(&cs[..4])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn derived_addresses_are_valid() {
        let a = derive_address(&"11".repeat(96)).unwrap();
        assert_eq!(a.len(), 76);
        assert_eq!(derive_address(&"11".repeat(64)), None); // an ECDSA key alone is not a spend key
        assert!(is_valid_address(&a));
        assert!(!is_valid_address(&a.replace("ART1", "ART2")));
        let mut bad = a.clone();
        bad.replace_range(75..76, if a.ends_with('0') { "1" } else { "0" });
        assert!(!is_valid_address(&bad));
        assert!(!is_valid_address(&a.to_uppercase()));
        assert_eq!(derive_address("xyz"), None);
    }
}
