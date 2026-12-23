//! Signature-scheme dispatch: the Rust twin of `artcoin/core/sigscheme.py` (docs/25-post-quantum.md).
//!
//! The scheme that may spend from an address is named by its 4-character prefix:
//!   `ART1`  scheme 1  ECDSA / secp256k1                  (active)
//!   `ART2`  reserved for a post-quantum scheme           (NOT active: rejected with an explicit message)
//! `sender` is already inside the signed payload (`artcoin-tx-v2`), so the scheme is committed to by the signature and no
//! transaction hash changes. `verify_sender` is the one function every consensus path goes through.

use crate::address::derive_address;
use crate::sig::{verify_signature, SigError};

pub const SCHEME_ECDSA_SECP256K1: u8 = 1;
/// DER: at most 72 bytes; raw r||s: 64
pub const MAX_SIGNATURE_HEX: usize = 144;
/// prefixes that are set aside for a future scheme and must not verify today
pub const RESERVED_PREFIXES: [&str; 1] = ["ART2"];
/// the exact message the Python reference returns for a reserved address type
pub const SCHEME_INACTIVE_MSG: &str = "Signature scheme of this address type is not active on this network";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SenderError {
    /// the public key is not readable (not hex)
    BadKeyFormat,
    /// the public key does not belong to the sender address
    AddressMismatch,
    /// the sender's address type is reserved / not active
    SchemeInactive,
    /// the signature itself is bad
    Sig(SigError),
}

/// The scheme that may spend from `addr`; `None` when the prefix is unknown or reserved.
pub fn scheme_of(addr: &str) -> Option<u8> {
    if addr.starts_with("ART1") {
        Some(SCHEME_ECDSA_SECP256K1)
    } else {
        None
    }
}

pub fn is_reserved(addr: &str) -> bool {
    RESERVED_PREFIXES.iter().any(|p| addr.starts_with(p))
}

fn ecdsa_secp256k1(sender: &str, public_key: &str, signature: &str, message: &str) -> Result<(), SenderError> {
    match derive_address(public_key) {
        None => return Err(SenderError::BadKeyFormat),
        Some(a) if a != sender => return Err(SenderError::AddressMismatch),
        Some(_) => {}
    }
    verify_signature(public_key, signature, message).map_err(SenderError::Sig)?;
    // valid, but written differently (the hex reader skips spaces and takes capitals): no hash covers these two fields, so a relay
    // could blow up the honest text with 1 MB of spaces. One spelling only (sigscheme.py)
    let plain = |s: &str| s.bytes().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f'));
    if signature.len() > MAX_SIGNATURE_HEX || !plain(signature) || !plain(public_key) {
        return Err(SenderError::Sig(SigError::NotHex));
    }
    Ok(())
}

/// Binds `public_key` to `sender` and verifies `signature` over `message` with the sender's scheme.
/// An unknown, non-reserved prefix takes the legacy ART1 path and so fails with `AddressMismatch`, exactly as before.
pub fn verify_sender(sender: &str, public_key: &str, signature: &str, message: &str) -> Result<(), SenderError> {
    if is_reserved(sender) {
        return Err(SenderError::SchemeInactive);
    }
    match scheme_of(sender).unwrap_or(SCHEME_ECDSA_SECP256K1) {
        SCHEME_ECDSA_SECP256K1 => ecdsa_secp256k1(sender, public_key, signature, message),
        _ => Err(SenderError::SchemeInactive),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reserved_and_unknown_prefixes() {
        let pk = "11".repeat(96);
        let a1 = derive_address(&pk).unwrap();
        assert_eq!(scheme_of(&a1), Some(1));
        assert_eq!(scheme_of("ART2abc"), None);
        assert!(is_reserved("ART2abc") && !is_reserved(&a1));
        // a reserved sender is never verified, whatever key / signature comes with it
        assert_eq!(verify_sender("ART2abc", &pk, "00", "m"), Err(SenderError::SchemeInactive));
        // unknown prefix: legacy behaviour (address mismatch), unreadable key still reported as such
        assert_eq!(verify_sender("bob", &pk, "00", "m"), Err(SenderError::AddressMismatch));
        assert_eq!(verify_sender("bob", "zz", "00", "m"), Err(SenderError::BadKeyFormat));
        // right address, junk signature: the signature verifier's own error comes through
        assert_eq!(verify_sender(&a1, &pk, "00", "m"), Err(SenderError::Sig(SigError::BadSignatureLength)));
    }
}
