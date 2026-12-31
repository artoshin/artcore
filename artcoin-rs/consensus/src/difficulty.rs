//! Difficulty: compact targets, ASERT and the stall rule (artcoin/core/difficulty.py).
//!
//! All arithmetic is on arbitrary-precision integers (targets are up to 2^255 and are
//! shifted left by up to 260 bits mid-calculation), exactly as Python does it.

use crate::params::Params;
use num_bigint::{BigInt, BigUint, Sign};
use num_traits::{One, ToPrimitive, Zero};

/// Largest compact exponent we accept (Python would build an absurdly large integer for
/// bigger values; such headers are rejected by the "difficulty must equal required" rule
/// long before they are used, so this guard never changes a valid chain's outcome).
pub const MAX_COMPACT_SIZE: u32 = 0xFF;

pub fn bit_length(x: &BigUint) -> u64 {
    x.bits()
}

/// Bitcoin-style compact encoding of a positive target. 0 for target <= 0.
pub fn target_to_compact(target: &BigUint) -> u64 {
    if target.is_zero() {
        return 0;
    }
    let mut size = (bit_length(target) + 7) / 8;
    let mut mantissa: BigUint = if size <= 3 {
        target << (8 * (3 - size))
    } else {
        target >> (8 * (size - 3))
    };
    // 0x00800000 is a sign bit in Bitcoin's encoding: never set it
    if (&mantissa & BigUint::from(0x0080_0000u32)) != BigUint::zero() {
        mantissa >>= 8;
        size += 1;
    }
    let compact: BigUint = (BigUint::from(size) << 24usize) | mantissa;
    compact.to_u64().expect("compact fits in u64")
}

/// Inverse of [`target_to_compact`]; invalid / negative encodings give 0.
pub fn compact_to_target(compact: u64) -> BigUint {
    if compact == 0 {
        return BigUint::zero();
    }
    let size = (compact >> 24) as u32;
    let mantissa = BigUint::from(compact & 0x007F_FFFF);
    if compact & 0x0080_0000 != 0 {
        return BigUint::zero();
    }
    if size > MAX_COMPACT_SIZE {
        return BigUint::zero();
    }
    if size <= 3 {
        mantissa >> (8 * (3 - size))
    } else {
        mantissa << (8 * (size - 3))
    }
}

/// Easiest allowed target: `1 << (256 - max(1, MIN_DIFFICULTY_BITS))`.
pub fn max_target(p: &Params) -> BigUint {
    BigUint::one() << (256 - p.min_difficulty_bits.max(1))
}

/// `target * 2^(exponent_q16 / 65536)` clamped to `[1, max_target]` (BCH aserti3-2d cubic).
pub fn scale_target(target: &BigUint, exponent_q16: i128, max_target: &BigUint) -> BigUint {
    let shifts: i128 = exponent_q16 >> 16; // floor
    let frac: u128 = (exponent_q16 & 0xFFFF) as u128;
    let factor: u128 = 65536
        + ((195_766_423_245_049u128 * frac
            + 971_821_376u128 * frac * frac
            + 5127u128 * frac * frac * frac
            + (1u128 << 47))
            >> 48);
    if shifts > 260 {
        return max_target.clone();
    }
    if shifts < -300 {
        return BigUint::one();
    }
    let mut value = target * BigUint::from(factor);
    value = if shifts >= 0 {
        value << (shifts as usize)
    } else {
        value >> ((-shifts) as usize)
    };
    value >>= 16;
    if value < BigUint::one() {
        return BigUint::one();
    }
    if &value > max_target {
        return max_target.clone();
    }
    value
}

/// Target that needs `bits` whole leading zero bits (config convenience).
pub fn bits_to_target(bits: u32, p: &Params) -> BigUint {
    if bits == 0 {
        return BigUint::zero();
    }
    let q16: i128 = -((bits as i128) * 65536);
    let one_shl_256 = BigUint::one() << 256usize;
    let cap = BigUint::one() << 255usize;
    let _ = p;
    scale_target(&one_shl_256, q16, &cap)
}

pub fn initial_target(p: &Params) -> BigUint {
    if p.initial_difficulty_bits > 0 {
        bits_to_target(p.initial_difficulty_bits, p)
    } else {
        BigUint::zero()
    }
}

/// Target of the block that follows block `prev_height` (block 1 is the anchor).
pub fn asert_target(
    p: &Params,
    anchor_target: &BigUint,
    anchor_time: i128,
    prev_height: i128,
    prev_time: i128,
) -> BigUint {
    let ahead: i128 =
        (prev_time - anchor_time) - (p.block_time as i128) * (prev_height - 1);
    let exponent_q16 = (ahead * 65536).div_euclid(p.asert_halflife as i128);
    scale_target(anchor_target, exponent_q16, &max_target(p))
}

/// Ease `base_target` if the candidate comes `gap_seconds` after its parent.
pub fn stall_eased_target(p: &Params, base_target: &BigUint, gap_seconds: i128) -> BigUint {
    let over = gap_seconds - p.stall_threshold as i128;
    if over <= 0 {
        return base_target.clone();
    }
    let exponent_q16 = (over * 65536).div_euclid(p.stall_step as i128);
    scale_target(base_target, exponent_q16, &max_target(p))
}

/// Expected hashes behind a block: `2^256 // (target + 1)`; 1 if PoW is disabled.
pub fn block_work(compact: u64) -> BigUint {
    let t = compact_to_target(compact);
    if t.is_zero() {
        BigUint::one()
    } else {
        (BigUint::one() << 256usize) / (t + BigUint::one())
    }
}

/// Parse a canonical 64-digit hex hash. `None` for anything else.
pub fn hash_to_int(hash: &str) -> Option<BigUint> {
    if hash.len() != 64 || !hash.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')) {
        return None;
    }
    BigUint::parse_bytes(hash.as_bytes(), 16)
}

/// Proof-of-work check: `difficulty <= 0` disables PoW, else `int(hash) <= target`.
pub fn meets_difficulty(block_hash: &str, difficulty: i128) -> bool {
    if difficulty <= 0 {
        return true;
    }
    if difficulty > u64::MAX as i128 {
        return false;
    }
    match hash_to_int(block_hash) {
        Some(h) => h <= compact_to_target(difficulty as u64),
        None => false,
    }
}

/// Cumulative work of a list of compact targets.
pub fn work_sum(compacts: &[u64]) -> BigUint {
    compacts.iter().fold(BigUint::zero(), |acc, c| acc + block_work(*c))
}

#[allow(dead_code)]
fn _sign_helper(_: Sign, _: BigInt) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compact_roundtrip_for_bits() {
        let p = Params::mainnet();
        for bits in 1..=60u32 {
            let t = bits_to_target(bits, &p);
            let c = target_to_compact(&t);
            let back = compact_to_target(c);
            assert!(back <= t);
            assert_eq!(target_to_compact(&back), c);
        }
    }

    #[test]
    fn on_schedule_keeps_the_anchor() {
        let p = Params::mainnet();
        let anchor = bits_to_target(26, &p);
        // block 5 exactly on schedule: prev_time = anchor_time + 600*(5-1)
        let t = asert_target(&p, &anchor, 1_000, 5, 1_000 + 600 * 4);
        assert_eq!(t, anchor);
    }

    #[test]
    fn late_blocks_make_it_easier_early_harder() {
        let p = Params::mainnet();
        let anchor = bits_to_target(26, &p);
        let easier = asert_target(&p, &anchor, 0, 10, 600 * 9 + 43_200);
        let harder = asert_target(&p, &anchor, 0, 10, 600 * 9 - 43_200);
        assert!(easier > anchor && harder < anchor);
    }

    #[test]
    fn stall_rule_only_after_threshold() {
        let p = Params::mainnet();
        let base = bits_to_target(20, &p);
        assert_eq!(stall_eased_target(&p, &base, 7_200), base);
        assert!(stall_eased_target(&p, &base, 7_200 + 1_800) > base);
    }

    #[test]
    fn work_and_pow() {
        assert_eq!(block_work(0), BigUint::one());
        let p = Params::mainnet();
        let c = target_to_compact(&bits_to_target(8, &p));
        let easy = format!("{:064x}", compact_to_target(c));
        assert!(meets_difficulty(&easy, c as i128));
        let hard = "f".repeat(64);
        assert!(!meets_difficulty(&hard, c as i128));
        assert!(meets_difficulty(&hard, 0));
        assert!(!meets_difficulty("zz", c as i128));
    }
}
