//! Linkable ring signature (LSAG) verifier over secp256k1: the Rust twin of `artcoin/core/ringsig.py`.
//!
//! Every byte that is hashed and every accept / reject decision is identical to the Python reference (see its module
//! docstring for the construction). Only verification exists here: signing is a wallet matter and lives in Python.
//!
//!   Hp(P)   = first valid point 02||sha256("artcoin-ring-hp-v1" || P33 || ctr_u32_be), ctr = 0, 1, ...
//!   ctx     = sha256("artcoin-ring-ctx-v1" || n_u32_be || P_0 || .. || P_{n-1} || I || msg32)
//!   c_{i+1} = sha256("artcoin-ring-c-v1" || ctx || L_i || R_i) mod n_curve
//!   L_i, R_i = s_i*G + c_i*P_i , s_i*Hp(P_i) + c_i*I
//! valid iff the ring closes (c_n == c_0). c_0 and every s_i must be in 1..n-1; any point at infinity = invalid.

use crate::hash::sha256;
use secp256k1::{PublicKey, Scalar, Secp256k1, VerifyOnly};
use std::collections::HashSet;
use std::sync::OnceLock;

/// order of secp256k1, big-endian
const N: [u8; 32] = [
    0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFE, 0xBA, 0xAE, 0xDC,
    0xE6, 0xAF, 0x48, 0xA0, 0x3B, 0xBF, 0xD2, 0x5E, 0x8C, 0xD0, 0x36, 0x41, 0x41,
];
const DOM_HP: &[u8] = b"artcoin-ring-hp-v1";
const DOM_CTX: &[u8] = b"artcoin-ring-ctx-v1";
const DOM_C: &[u8] = b"artcoin-ring-c-v1";

fn ctx() -> &'static Secp256k1<VerifyOnly> {
    static CTX: OnceLock<Secp256k1<VerifyOnly>> = OnceLock::new();
    CTX.get_or_init(Secp256k1::verification_only)
}

fn sha(parts: &[&[u8]]) -> [u8; 32] {
    let mut buf = Vec::new();
    for p in parts {
        buf.extend_from_slice(p);
    }
    sha256(&buf)
}

/// 33-byte compressed point (prefix 02 / 03) that lies on the curve.
pub fn parse_point(b: &[u8]) -> Option<PublicKey> {
    if b.len() != 33 || (b[0] != 2 && b[0] != 3) {
        return None;
    }
    PublicKey::from_slice(b).ok()
}

/// 1 <= v < n
fn scalar(v: &[u8; 32]) -> Option<Scalar> {
    if v.iter().all(|b| *b == 0) {
        return None;
    }
    Scalar::from_be_bytes(*v).ok()
}

/// h mod n for a 256-bit h: since 2^256 < 2n a single conditional subtraction is exact.
fn reduce(h: [u8; 32]) -> [u8; 32] {
    if h < N {
        return h;
    }
    let mut out = [0u8; 32];
    let mut borrow = 0i16;
    for i in (0..32).rev() {
        let mut d = h[i] as i16 - N[i] as i16 - borrow;
        if d < 0 {
            d += 256;
            borrow = 1;
        } else {
            borrow = 0;
        }
        out[i] = d as u8;
    }
    out
}

pub fn hash_to_point(p33: &[u8]) -> PublicKey {
    let mut ctr: u32 = 0;
    loop {
        let h = sha(&[DOM_HP, p33, &ctr.to_be_bytes()]);
        let mut cand = [0u8; 33];
        cand[0] = 2;
        cand[1..].copy_from_slice(&h);
        if let Ok(p) = PublicKey::from_slice(&cand) {
            return p;
        }
        ctr += 1;
    }
}

/// True iff (c0, s, image) is a valid LSAG signature of `msg` (32 bytes) by a member of `ring` (33-byte points).
pub fn verify(ring: &[Vec<u8>], msg: &[u8], image: &[u8], c0: &[u8; 32], s: &[[u8; 32]]) -> bool {
    let n = ring.len();
    if n < 1 || s.len() != n || msg.len() != 32 {
        return false;
    }
    let distinct: HashSet<&Vec<u8>> = ring.iter().collect();
    if distinct.len() != n {
        return false;
    }
    let pts: Option<Vec<PublicKey>> = ring.iter().map(|p| parse_point(p)).collect();
    let (pts, img) = match (pts, parse_point(image)) {
        (Some(p), Some(i)) => (p, i),
        _ => return false,
    };
    if scalar(c0).is_none() {
        return false;
    }
    let secp = ctx();
    let nb = (n as u32).to_be_bytes();
    let mut parts: Vec<&[u8]> = vec![DOM_CTX, &nb];
    for p in ring {
        parts.push(p);
    }
    parts.push(image);
    parts.push(msg);
    let cx = sha(&parts);
    let mut c = *c0;
    for i in 0..n {
        let (cs, ss) = match (scalar(&c), scalar(&s[i])) {
            (Some(a), Some(b)) => (a, b),
            _ => return false,
        };
        let l = match pts[i].mul_tweak(secp, &cs).and_then(|p| p.add_exp_tweak(secp, &ss)) {
            Ok(p) => p,
            Err(_) => return false,
        };
        let hp = hash_to_point(&ring[i]);
        let r = match (hp.mul_tweak(secp, &ss), img.mul_tweak(secp, &cs)) {
            (Ok(a), Ok(b)) => match a.combine(&b) {
                Ok(p) => p,
                Err(_) => return false,
            },
            _ => return false,
        };
        c = reduce(sha(&[DOM_C, &cx, &l.serialize(), &r.serialize()]));
        if scalar(&c).is_none() {
            return false;
        }
    }
    c == *c0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reduce_matches_modular_arithmetic() {
        assert_eq!(reduce([0; 32]), [0; 32]);
        assert_eq!(reduce(N), [0; 32]);
        let mut n1 = N;
        n1[31] += 1;
        let mut one = [0u8; 32];
        one[31] = 1;
        assert_eq!(reduce(n1), one);
        let expect: [u8; 32] = [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x45, 0x51, 0x23, 0x19, 0x50, 0xB7, 0x5F, 0xC4, 0x40, 0x2D, 0xA1, 0x73, 0x2F, 0xC9, 0xBE, 0xBE];
        assert_eq!(reduce([0xFF; 32]), expect);   // 2^256 - 1 - n
    }

    #[test]
    fn rejects_garbage() {
        let g = vec![vec![2u8; 33], vec![3u8; 33]];
        assert!(!verify(&g, &[0; 32], &[2; 33], &[1; 32], &[[1; 32], [1; 32]]));
        assert!(!verify(&g[..1], &[0; 32], &[2; 33], &[1; 32], &[[1; 32]]));
    }
}
