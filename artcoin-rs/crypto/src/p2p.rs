//! P2P peer authentication primitives, byte-compatible with `artcoin/network/auth.py` (protocol v3).
//!
//! Every node has a secp256k1 identity key; its node id is the first 16 hex digits of sha256(compressed pubkey). A handshake signature
//! commits to the network (chain id + params hash), both fresh nonces, both public keys and a role ("resp" = the verack, "init" = the
//! auth message): digest = sha256(DOMAIN \0 role \0 chain \0 params \0 nonce_i \0 nonce_r \0 pub_i \0 pub_r). Signatures are DER, low-S.

use crate::hash::sha256;
use secp256k1::{ecdsa::Signature, Message, PublicKey, Secp256k1, SecretKey};

pub const DOMAIN: &[u8] = b"artcoin-p2p-auth-v1";
pub const NONCE_BYTES: usize = 16;

/// Exactly `2*n` lowercase hex digits (the Python side's `_hex`).
fn hex_exact(v: &str, n: usize) -> Option<Vec<u8>> {
    if v.len() != 2 * n || !v.bytes().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
        return None;
    }
    hex::decode(v).ok()
}

pub fn valid_nonce(v: &str) -> bool {
    hex_exact(v, NONCE_BYTES).is_some()
}

pub fn valid_pubkey(v: &str) -> bool {
    hex_exact(v, 33).map_or(false, |b| (b[0] == 2 || b[0] == 3) && PublicKey::from_slice(&b).is_ok())
}

/// The node id that belongs to a public key (hex of the compressed key).
pub fn node_id_of(pubkey_hex: &str) -> Option<String> {
    let b = hex::decode(pubkey_hex).ok()?;
    Some(hex::encode(sha256(&b))[..16].to_string())
}

/// What a handshake signature commits to; `None` for a malformed argument.
pub fn digest(role: &str, chain_id: &str, params_hash: &str, nonce_i: &str, nonce_r: &str, pub_i: &str, pub_r: &str) -> Option<[u8; 32]> {
    if role != "init" && role != "resp" {
        return None;
    }
    let parts: [Vec<u8>; 8] = [
        DOMAIN.to_vec(),
        role.as_bytes().to_vec(),
        chain_id.as_bytes().to_vec(),
        params_hash.as_bytes().to_vec(),
        hex_exact(nonce_i, NONCE_BYTES)?,
        hex_exact(nonce_r, NONCE_BYTES)?,
        hex_exact(pub_i, 33)?,
        hex_exact(pub_r, 33)?,
    ];
    let mut buf = Vec::new();
    for (k, p) in parts.iter().enumerate() {
        if k > 0 {
            buf.push(0);
        }
        buf.extend_from_slice(p);
    }
    Some(sha256(&buf))
}

/// True iff `sig_hex` (DER, low-S) is a valid signature of `dig` by `pubkey_hex`.
pub fn verify(pubkey_hex: &str, dig: &[u8; 32], sig_hex: &str) -> bool {
    let (Ok(pk), Ok(sig_bytes)) = (hex::decode(pubkey_hex), hex::decode(sig_hex)) else { return false };
    let (Ok(pk), Ok(sig), Ok(msg)) = (PublicKey::from_slice(&pk), Signature::from_der(&sig_bytes), Message::from_digest_slice(dig)) else {
        return false;
    };
    Secp256k1::verification_only().verify_ecdsa(&msg, &sig, &pk).is_ok()
}

/// A node's long-lived identity key.
pub struct Identity {
    sk: SecretKey,
    pub pubkey: String,
    pub node_id: String,
}

impl Identity {
    pub fn from_secret(secret: &[u8]) -> Option<Identity> {
        let sk = SecretKey::from_slice(secret).ok()?;
        let pubkey = hex::encode(PublicKey::from_secret_key(&Secp256k1::signing_only(), &sk).serialize());
        let node_id = node_id_of(&pubkey)?;
        Some(Identity { sk, pubkey, node_id })
    }

    pub fn secret_hex(&self) -> String {
        hex::encode(self.sk.secret_bytes())
    }

    /// DER signature (hex) of a 32-byte digest.
    pub fn sign(&self, dig: &[u8; 32]) -> String {
        let msg = Message::from_digest_slice(dig).expect("32 bytes");
        hex::encode(Secp256k1::signing_only().sign_ecdsa(&msg, &self.sk).serialize_der())
    }
}

impl std::fmt::Debug for Identity {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Identity({})", self.node_id)          // never print the secret
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sign_verify_and_bindings() {
        let a = Identity::from_secret(&[7u8; 32]).unwrap();
        let b = Identity::from_secret(&[9u8; 32]).unwrap();
        let (ni, nr) = ("11".repeat(16), "22".repeat(16));
        let d = |role: &str, chain: &str| digest(role, chain, "p", &ni, &nr, &a.pubkey, &b.pubkey).unwrap();
        let sig = b.sign(&d("resp", "c"));
        assert!(verify(&b.pubkey, &d("resp", "c"), &sig));
        assert!(!verify(&b.pubkey, &d("init", "c"), &sig) && !verify(&b.pubkey, &d("resp", "c2"), &sig) && !verify(&a.pubkey, &d("resp", "c"), &sig));
        assert!(!verify(&b.pubkey, &d("resp", "c"), "zz") && !verify("00", &d("resp", "c"), &sig));
        assert_eq!(a.node_id, node_id_of(&a.pubkey).unwrap());
        let abn = "ab".repeat(16);
        assert!(valid_pubkey(&a.pubkey) && !valid_pubkey(&format!("05{}", "11".repeat(32))) && !valid_pubkey(&format!("02{}", "ff".repeat(32))));
        assert!(valid_nonce(&ni) && valid_nonce(&abn) && !valid_nonce("AB") && !valid_nonce(&abn.to_uppercase()));
    }
}
