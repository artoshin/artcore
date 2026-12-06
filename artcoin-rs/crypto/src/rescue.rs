//! The rescue key: Rust twin of `artcoin/core/rescue.py` (docs/29-address-v1.md).
//!
//! Every seed-derived address commits to the SHA-256 of an LM-OTS public key (RFC 8554, `LMOTS_SHA256_N32_W4`). Consensus does
//! not accept rescue signatures yet; this module exists so that the later fork that enables them has the same reference in
//! both cores (pinned by `rescue_cases` in consensus_vectors.json).

use crate::hash::sha256;

pub const LMOTS_SHA256_N32_W4: u32 = 3;
const N: usize = 32;
const W: u32 = 4;
const P: usize = 67;
const LS: u32 = 4;
pub const PUBLIC_KEY_LEN: usize = 4 + 16 + 4 + N;
pub const SIGNATURE_LEN: usize = 4 + N + P * N;
const D_PBLC: [u8; 2] = [0x80, 0x80];
const D_MESG: [u8; 2] = [0x81, 0x81];
const D_PRG: u8 = 0xff;
const RESCUE_TAG: &[u8] = b"ARTCOIN-V2-RESCUE";

fn h(parts: &[&[u8]]) -> [u8; 32] {
    let mut v = Vec::new();
    for p in parts {
        v.extend_from_slice(p);
    }
    sha256(&v)
}

/// `master_secret(entropy, account)`; `None` for an entropy that is not 16 or 32 bytes.
pub fn master_secret(entropy: &[u8], account: u32) -> Option<[u8; 32]> {
    if entropy.len() != 16 && entropy.len() != 32 {
        return None;
    }
    Some(h(&[entropy, RESCUE_TAG, &account.to_be_bytes()]))
}

fn params(master: &[u8; 32]) -> ([u8; 16], [u8; 4], [u8; 32]) {
    let mut i = [0u8; 16];
    i.copy_from_slice(&h(&[master, b"I"])[..16]);
    (i, 0u32.to_be_bytes(), h(&[master, b"SEED"]))
}

fn chain(i_: &[u8; 16], q: &[u8; 4], i: usize, mut tmp: [u8; 32], start: u32, stop: u32) -> [u8; 32] {
    let iu = (i as u16).to_be_bytes();
    for j in start..stop {
        tmp = h(&[i_, q, &iu, &[j as u8], &tmp]);
    }
    tmp
}

fn coef(s: &[u8], i: usize) -> u32 {
    let w = W as usize;
    ((s[i * w / 8] >> (8 - (w * (i % (8 / w)) + w))) as u32) & ((1 << W) - 1)
}

fn with_checksum(q_hash: &[u8; 32]) -> Vec<u8> {
    let total: u32 = (0..N * 8 / W as usize).map(|i| (1 << W) - 1 - coef(q_hash, i)).sum();
    let mut v = q_hash.to_vec();
    v.extend_from_slice(&((total << LS) as u16).to_be_bytes());
    v
}

/// The 56-byte LM-OTS public key of a rescue master secret.
pub fn public_key(master: &[u8; 32]) -> Vec<u8> {
    let (i_, q, seed) = params(master);
    let mut pre = Vec::with_capacity(16 + 4 + 2 + P * N);
    pre.extend_from_slice(&i_);
    pre.extend_from_slice(&q);
    pre.extend_from_slice(&D_PBLC);
    for i in 0..P {
        let x = h(&[&i_, &q, &(i as u16).to_be_bytes(), &[D_PRG], &seed]);
        pre.extend_from_slice(&chain(&i_, &q, i, x, 0, (1 << W) - 1));
    }
    let mut out = LMOTS_SHA256_N32_W4.to_be_bytes().to_vec();
    out.extend_from_slice(&i_);
    out.extend_from_slice(&q);
    out.extend_from_slice(&sha256(&pre));
    out
}

/// The 32-byte commitment an address holds for the rescue key of `(entropy, account)`.
pub fn commitment(entropy: &[u8], account: u32) -> Option<[u8; 32]> {
    Some(sha256(&public_key(&master_secret(entropy, account)?)))
}

/// RFC 8554 section 4.6 for the one parameter set above.
pub fn verify(public_key: &[u8], message: &[u8], signature: &[u8]) -> bool {
    if public_key.len() != PUBLIC_KEY_LEN || signature.len() != SIGNATURE_LEN {
        return false;
    }
    let ty = LMOTS_SHA256_N32_W4.to_be_bytes();
    if public_key[..4] != ty || signature[..4] != ty {
        return false;
    }
    let mut i_ = [0u8; 16];
    i_.copy_from_slice(&public_key[4..20]);
    let mut q = [0u8; 4];
    q.copy_from_slice(&public_key[20..24]);
    let k = &public_key[24..];
    let c = &signature[4..4 + N];
    let v = with_checksum(&h(&[&i_, &q, &D_MESG, c, message]));
    let mut pre = Vec::with_capacity(16 + 4 + 2 + P * N);
    pre.extend_from_slice(&i_);
    pre.extend_from_slice(&q);
    pre.extend_from_slice(&D_PBLC);
    for i in 0..P {
        let mut y = [0u8; 32];
        y.copy_from_slice(&signature[4 + N + i * N..4 + N + (i + 1) * N]);
        pre.extend_from_slice(&chain(&i_, &q, i, y, coef(&v, i), (1 << W) - 1));
    }
    sha256(&pre)[..] == k[..]
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_bad_lengths_and_entropy() {
        assert!(master_secret(&[0u8; 15], 0).is_none());
        let m = master_secret(&[7u8; 16], 0).unwrap();
        let pk = public_key(&m);
        assert_eq!(pk.len(), PUBLIC_KEY_LEN);
        assert!(!verify(&pk, b"m", &[0u8; 10]));
        assert!(!verify(&pk[..55], b"m", &vec![0u8; SIGNATURE_LEN]));
    }
}
