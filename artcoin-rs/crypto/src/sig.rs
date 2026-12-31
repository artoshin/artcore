//! ECDSA/secp256k1 verification, behaviourally identical to
//! `security.verify_signature` in the Python reference:
//!   message = the tx-hash HEX TEXT (UTF-8), digest = SHA-256(message)
//!   signature: DER if the first byte is 0x30, else raw 64-byte r||s
//!   DER:  strict DER parse; high-S is REJECTED (libsecp256k1 rule, no normalisation)
//!   raw:  length 64, s <= n/2 (BIP-62), r,s in [1, n-1]
//!   public key: 64 bytes (x||y), must be a point on the curve.

use crate::hash::sha256;
use crate::pyhex;
use secp256k1::{ecdsa::Signature, Message, PublicKey, Secp256k1, VerifyOnly};
use std::sync::OnceLock;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SigError {
    NotHex,
    BadKeyLength,
    BadSignature,
    BadSignatureLength,
    HighS,
}

impl SigError {
    /// The exact message the Python reference returns.
    pub fn message(&self) -> &'static str {
        match self {
            SigError::NotHex => "Invalid format (not hex)",
            SigError::BadKeyLength => "Invalid public key format (must be 64 bytes)",
            SigError::BadSignature => "Invalid signature",
            SigError::BadSignatureLength => "Invalid signature length",
            SigError::HighS => "Malleable signature: s > n/2 (BIP-62 violation)",
        }
    }
}

fn ctx() -> &'static Secp256k1<VerifyOnly> {
    static CTX: OnceLock<Secp256k1<VerifyOnly>> = OnceLock::new();
    CTX.get_or_init(Secp256k1::verification_only)
}

/// Half the group order, big-endian: n/2 floor = 0x7FFF...5D576E7357A4501DDFE92F46681B20A0.
const HALF_N: [u8; 32] = [
    0x7f, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
    0x5d, 0x57, 0x6e, 0x73, 0x57, 0xa4, 0x50, 0x1d, 0xdf, 0xe9, 0x2f, 0x46, 0x68, 0x1b, 0x20, 0xa0,
];

pub fn verify_signature(
    public_key_hex: &str,
    signature_hex: &str,
    message: &str,
) -> Result<(), SigError> {
    let mut pub_bytes = pyhex::from_hex(public_key_hex).ok_or(SigError::NotHex)?;
    let sig_bytes = pyhex::from_hex(signature_hex).ok_or(SigError::NotHex)?;
    if pub_bytes.len() == crate::address::SPEND_KEY_BYTES {
        pub_bytes.truncate(64); // a spend key: the ECDSA key is its first 64 bytes (security.verify_signature)
    }
    if pub_bytes.len() != 64 {
        return Err(SigError::BadKeyLength);
    }
    let digest = sha256(message.as_bytes());
    let msg = Message::from_digest_slice(&digest).map_err(|_| SigError::BadSignature)?;

    let is_der = sig_bytes.first() == Some(&0x30);
    let sig = if is_der {
        Signature::from_der(&sig_bytes).map_err(|_| SigError::BadSignature)?
    } else {
        if sig_bytes.len() != 64 {
            return Err(SigError::BadSignatureLength);
        }
        if sig_bytes[32..64] > HALF_N[..] {
            return Err(SigError::HighS);
        }
        Signature::from_compact(&sig_bytes).map_err(|_| SigError::BadSignature)?
    };

    let mut full = [0u8; 65];
    full[0] = 0x04;
    full[1..].copy_from_slice(&pub_bytes);
    let pk = PublicKey::from_slice(&full).map_err(|_| SigError::BadSignature)?;

    // libsecp256k1's verify rejects high-S itself; no `normalize_s()` on purpose.
    ctx().verify_ecdsa(&msg, &sig, &pk).map_err(|_| SigError::BadSignature)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn garbage_is_rejected_with_python_messages() {
        let pk = "11".repeat(64);
        assert_eq!(verify_signature("zz", "00", "m"), Err(SigError::NotHex));
        assert_eq!(verify_signature("11", "00", "m"), Err(SigError::BadKeyLength));
        assert_eq!(verify_signature(&pk, "00", "m"), Err(SigError::BadSignatureLength));
        assert_eq!(verify_signature(&pk, &"ff".repeat(64), "m"), Err(SigError::HighS));
        assert_eq!(verify_signature(&pk, &"01".repeat(64), "m"), Err(SigError::BadSignature));
        assert_eq!(verify_signature(&pk, "3000", "m"), Err(SigError::BadSignature));
    }
}
