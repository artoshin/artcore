//! Proof of Aesthetic Work: block hash -> 16x16 grid -> integer scores.
//! Exact port of artcoin/core/poaw.py. Reference vectors: docs/poaw_vectors.json.

use artcoin_crypto::sha256_hex;
use artcoin_primitives::{round_div, SCORE_SCALE};

pub const GRID_SIZE: usize = 16;
const CELLS: u128 = (GRID_SIZE * GRID_SIZE) as u128; // 256
const NEIGHBOUR_PAIRS: u128 = (2 * GRID_SIZE * (GRID_SIZE - 1)) as u128; // 480

pub type Grid = [[u8; GRID_SIZE]; GRID_SIZE];

/// (score threshold in ten-thousandths, rarity, boost %), highest first.
pub const RARITY_TABLE_Q: [(u64, &str, u64); 6] = [
    (6625, "Mythic", 50),
    (6574, "Legendary", 40),
    (6523, "Epic", 35),
    (6476, "Rare", 25),
    (6420, "Uncommon", 15),
    (0, "Common", 5),
];
pub const ERA_BOOST_Q: u64 = 5;

/// Deterministic extension of the hash text to `length` hex characters.
fn extend_hash(block_hash: &str, length: usize) -> String {
    let mut ext = String::from(block_hash);
    while ext.len() < length {
        let more = sha256_hex(ext.as_bytes());
        ext.push_str(&more);
    }
    ext.truncate(length);
    ext
}

/// `hash_to_grid`: `block_hash.ljust(64, "0")` extended to 256 hex digits, each digit = a cell (0-15).
/// Returns `None` if a character is not a hex digit (Python's `int(c, 16)` would raise).
/// The hex a block's art is drawn from (`poaw.art_seed`): from `art_seed_height` (rules v14) the SHA-256 of the block
/// hash's 32 bytes, before it the block hash itself.
pub fn art_seed(block_hash: &str, height: u64, art_seed_height: u64) -> String {
    if height >= art_seed_height {
        if let Some(b) = hex_bytes(block_hash) {
            return artcoin_crypto::sha256_hex(&b);
        }
    }
    block_hash.to_string()
}

fn hex_bytes(s: &str) -> Option<Vec<u8>> {
    if s.len() % 2 != 0 {
        return None;
    }
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(s.get(i..i + 2)?, 16).ok()).collect()
}

pub fn hash_to_grid(block_hash: &str) -> Option<Grid> {
    let mut padded = String::from(block_hash);
    while padded.chars().count() < 64 {
        padded.push('0');
    }
    let h = extend_hash(&padded, GRID_SIZE * GRID_SIZE);
    let bytes = h.as_bytes();
    let mut g = [[0u8; GRID_SIZE]; GRID_SIZE];
    for (r, row) in g.iter_mut().enumerate() {
        for (c, cell) in row.iter_mut().enumerate() {
            *cell = match bytes[r * GRID_SIZE + c] {
                b @ b'0'..=b'9' => b - b'0',
                b @ b'a'..=b'f' => b - b'a' + 10,
                b @ b'A'..=b'F' => b - b'A' + 10,
                _ => return None,
            };
        }
    }
    Some(g)
}

pub fn symmetry_q(g: &Grid) -> u64 {
    let n = GRID_SIZE;
    let mut hit: u128 = 0;
    for row in g.iter() {
        for c in 0..n / 2 {
            if row[c] == row[n - 1 - c] {
                hit += 1;
            }
        }
    }
    for c in 0..n {
        for r in 0..n / 2 {
            if g[r][c] == g[n - 1 - r][c] {
                hit += 1;
            }
        }
    }
    round_div(hit * SCORE_SCALE as u128, CELLS) as u64
}

pub fn entropy_q(g: &Grid) -> u64 {
    let mut seen = [false; 16];
    for row in g.iter() {
        for &v in row.iter() {
            seen[v as usize] = true;
        }
    }
    let distinct = seen.iter().filter(|&&s| s).count() as u64;
    distinct * SCORE_SCALE / 16
}

pub fn balance_q(g: &Grid) -> u64 {
    let total: i128 = g.iter().flat_map(|r| r.iter()).map(|&v| v as i128).sum();
    let den: i128 = 15 * CELLS as i128;
    let num = (den - (2 * total - den).abs()) as u128;
    round_div(num * SCORE_SCALE as u128, den as u128) as u64
}

pub fn harmony_q(g: &Grid) -> u64 {
    let n = GRID_SIZE;
    let mut diffs: i128 = 0;
    for r in 0..n {
        for c in 0..n {
            if c + 1 < n {
                diffs += (g[r][c] as i128 - g[r][c + 1] as i128).abs();
            }
            if r + 1 < n {
                diffs += (g[r][c] as i128 - g[r + 1][c] as i128).abs();
            }
        }
    }
    let den: i128 = 15 * NEIGHBOUR_PAIRS as i128;
    round_div(((den - diffs) as u128) * SCORE_SCALE as u128, den as u128) as u64
}

/// `(3*s + 3*e + 2*b + 2*h) / 10`, rounded half-up.
pub fn total_q(sym: u64, ent: u64, bal: u64, har: u64) -> u64 {
    round_div(
        3 * sym as u128 + 3 * ent as u128 + 2 * bal as u128 + 2 * har as u128,
        10,
    ) as u64
}

/// `(symmetry, entropy, balance, harmony, total)` in ten-thousandths.
pub fn aesthetic_score_q(block_hash: &str) -> Option<(u64, u64, u64, u64, u64)> {
    let g = hash_to_grid(block_hash)?;
    let (s, e, b, h) = (symmetry_q(&g), entropy_q(&g), balance_q(&g), harmony_q(&g));
    Some((s, e, b, h, total_q(s, e, b, h)))
}

/// Consensus rarity from the integer total score and the era.
pub fn nft_rarity_q(total: u64, era: u64) -> (&'static str, u64) {
    let adjusted = total.saturating_add(era.saturating_mul(ERA_BOOST_Q));
    for (threshold, rarity, boost) in RARITY_TABLE_Q.iter() {
        if adjusted >= *threshold {
            return (rarity, *boost);
        }
    }
    ("Common", 5)
}

#[cfg(test)]
mod art_seed_tests {
    use super::*;

    /// rules v14: the same values as Python's poaw.art_seed / aesthetic_score_q (test_art_seed.py)
    #[test]
    fn art_seed_matches_python() {
        let h = "000001a8159fac9667197ec32d8529ff7b9bb555d688dbb9920bffbc4258af73";
        let s = art_seed(h, 47_000, 47_000);
        assert_eq!(s, "8b9e6ae0aea5e05d798e5132d0e3d24b6eb8fc0c49d12f894edea15287c4ee93");
        assert_eq!(aesthetic_score_q(&s), Some((664, 10000, 9870, 6503, 6474)));
        assert_eq!(art_seed(h, 46_999, 47_000), h);
        assert_eq!(art_seed(h, 5, u64::MAX), h);
        assert_eq!(art_seed("xyz", 5, 0), "xyz");
    }
}
