use crate::hash::sha256;
use crate::pyhex;
use ripemd::{Digest, Ripemd160};

/// `ART1` + 32 hex (first 16 bytes of RIPEMD160(SHA256(pubkey))) + 8 hex checksum
/// (first 4 bytes of double SHA-256 of the 16-byte payload).
/// Returns `None` where Python raises (pubkey is not valid hex).
pub fn derive_address(pubkey_hex: &str) -> Option<String> {
    let pk = pyhex::from_hex(pubkey_hex)?;
    let h1 = sha256(&pk);
    let mut r = Ripemd160::new();
    r.update(h1);
    let h2 = r.finalize();
    let payload = &h2[..16];
    let cs = sha256(&sha256(payload));
    Some(format!("ART1{}{}", hex::encode(payload), hex::encode(&cs[..4])))
}

/// `re.fullmatch(r"ART1[0-9a-f]{40}", addr)` and a correct checksum.
pub fn is_valid_address(addr: &str) -> bool {
    let b = addr.as_bytes();
    if b.len() != 44 || &b[..4] != b"ART1" {
        return false;
    }
    if !b[4..].iter().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
        return false;
    }
    let payload = match hex::decode(&addr[4..36]) {
        Ok(p) => p,
        Err(_) => return false,
    };
    let cs = sha256(&sha256(&payload));
    addr[36..] == hex::encode(&cs[..4])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn derived_addresses_are_valid() {
        let a = derive_address(&"11".repeat(64)).unwrap();
        assert_eq!(a.len(), 44);
        assert!(is_valid_address(&a));
        assert!(!is_valid_address(&a.replace("ART1", "ART2")));
        let mut bad = a.clone();
        bad.replace_range(43..44, if a.ends_with('0') { "1" } else { "0" });
        assert!(!is_valid_address(&bad));
        assert!(!is_valid_address(&a.to_uppercase()));
        assert_eq!(derive_address("xyz"), None);
    }
}
