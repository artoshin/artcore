//! Proof-of-work nonce search (the Rust counterpart of artcoin/miner/fastpow.py).
//!
//! A block hash is `sha256(header_json)` and only the nonce changes while mining, so the header JSON is split around the
//! nonce ONCE and the SHA-256 state after the prefix is reused for every nonce.

use crate::difficulty::compact_to_target;
use crate::models::Block;
use num_bigint::BigUint;
use sha2::{Digest, Sha256};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;

/// Nonces per work item of the parallel search (also the granularity of "stop, someone found one").
pub const CHUNK: u64 = 20_000;

/// The header JSON split around the nonce digits: `prefix + nonce + suffix` hashes to the block hash.
pub fn header_parts(b: &Block) -> (Vec<u8>, Vec<u8>) {
    let mut probe = b.clone();
    probe.nonce = 0;
    let raw = probe.header_json();
    // a JSON-escaped string cannot contain a bare `"nonce":0`, so the first occurrence is the real key
    let i = raw.find("\"nonce\":0").expect("header has a nonce");
    (raw[..i + 8].as_bytes().to_vec(), raw[i + 9..].as_bytes().to_vec())
}

/// 256-bit big-endian target of a compact difficulty. `None` = proof of work disabled (every hash is valid).
pub fn target_bytes(difficulty: i128) -> Option<[u8; 32]> {
    if difficulty <= 0 {
        return None;
    }
    if difficulty > u64::MAX as i128 {
        return Some([0u8; 32]); // nothing can meet it (Python: int(hash) <= 0 only for hash 0)
    }
    let t: BigUint = compact_to_target(difficulty as u64);
    let bytes = t.to_bytes_be();
    if bytes.len() > 32 {
        return Some([0xff; 32]); // wider than a hash: everything qualifies
    }
    let mut out = [0u8; 32];
    out[32 - bytes.len()..].copy_from_slice(&bytes);
    Some(out)
}

#[inline]
fn meets(digest: &[u8; 32], target: &Option<[u8; 32]>) -> bool {
    match target {
        None => true,
        Some(t) => digest.as_slice() <= t.as_slice(), // same width, big-endian: byte order == numeric order
    }
}

/// First `(nonce, hash_hex)` in `start, start+step, ... < stop` that meets the target.
pub fn search_range(prefix: &[u8], suffix: &[u8], target: &Option<[u8; 32]>, start: u64, stop: u64, step: u64) -> Option<(u64, String)> {
    let base = {
        let mut h = Sha256::new();
        h.update(prefix);
        h
    };
    let mut buf: Vec<u8> = Vec::with_capacity(24 + suffix.len());
    let mut nonce = start;
    while nonce < stop {
        buf.clear();
        buf.extend_from_slice(nonce.to_string().as_bytes());
        buf.extend_from_slice(suffix);
        let mut h = base.clone();
        h.update(&buf);
        let digest: [u8; 32] = h.finalize().into();
        if meets(&digest, target) {
            return Some((nonce, hex::encode(digest)));
        }
        match nonce.checked_add(step) {
            Some(n) => nonce = n,
            None => break,
        }
    }
    None
}

/// The LOWEST nonce in `[start, stop)` that meets the target, found by `threads` workers. Deterministic: the result
/// equals `search_range(.., start, stop, 1)`.
pub fn search_parallel(prefix: &[u8], suffix: &[u8], target: &Option<[u8; 32]>, start: u64, stop: u64, threads: usize) -> Option<(u64, String)> {
    let threads = threads.max(1);
    if threads == 1 || stop.saturating_sub(start) <= CHUNK {
        return search_range(prefix, suffix, target, start, stop, 1);
    }
    let next = AtomicU64::new(0);
    let best: Mutex<Option<(u64, u64, String)>> = Mutex::new(None); // (chunk index, nonce, hash)
    let chunks = (stop - start + CHUNK - 1) / CHUNK;
    std::thread::scope(|s| {
        for _ in 0..threads {
            s.spawn(|| loop {
                let idx = next.fetch_add(1, Ordering::SeqCst);
                if idx >= chunks {
                    return;
                }
                if let Some((bi, _, _)) = best.lock().unwrap().as_ref() {
                    if *bi < idx {
                        return; // an earlier chunk already has a hit: nothing later can be lower
                    }
                }
                let a = start + idx * CHUNK;
                let b = (a + CHUNK).min(stop);
                if let Some((n, h)) = search_range(prefix, suffix, target, a, b, 1) {
                    let mut g = best.lock().unwrap();
                    if g.as_ref().map_or(true, |(bi, _, _)| idx < *bi) {
                        *g = Some((idx, n, h));
                    }
                }
            });
        }
    });
    best.into_inner().unwrap().map(|(_, n, h)| (n, h))
}

/// Mine `block` in place (sets `nonce` and `hash`). `false` if no nonce below `max_nonce` works.
pub fn mine(block: &mut Block, max_nonce: u64, threads: usize) -> bool {
    let (prefix, suffix) = header_parts(block);
    let target = target_bytes(block.difficulty);
    match search_parallel(&prefix, &suffix, &target, 0, max_nonce, threads) {
        Some((n, h)) => {
            block.nonce = n as i128;
            block.hash = h;
            true
        }
        None => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn block(difficulty: i128) -> Block {
        Block { index: 5, previous_hash: "ab".repeat(32), merkle_root: "cd".repeat(32), timestamp: 1_700_000_000, miner: "ART1xyz".into(), difficulty, ..Default::default() }
    }

    #[test]
    fn parts_hash_like_the_block() {
        let mut b = block(0);
        let (p, s) = header_parts(&b);
        for nonce in [0u64, 7, 123_456_789] {
            b.nonce = nonce as i128;
            let mut h = Sha256::new();
            h.update(&p);
            h.update(nonce.to_string().as_bytes());
            h.update(&s);
            assert_eq!(hex::encode(h.finalize()), b.compute_hash());
        }
    }

    #[test]
    fn easy_target_is_found_and_valid() {
        use crate::difficulty::{bits_to_target, target_to_compact};
        use crate::params::Params;
        let compact = target_to_compact(&bits_to_target(10, &Params::mainnet())) as i128;
        let mut b = block(compact);
        assert!(mine(&mut b, 1_000_000, 1));
        assert_eq!(b.hash, b.compute_hash());
        assert!(crate::difficulty::meets_difficulty(&b.hash, compact));
    }

    #[test]
    fn parallel_equals_serial() {
        use crate::difficulty::{bits_to_target, target_to_compact};
        use crate::params::Params;
        let compact = target_to_compact(&bits_to_target(13, &Params::mainnet())) as i128;
        let b = block(compact);
        let (p, s) = header_parts(&b);
        let t = target_bytes(compact);
        let serial = search_range(&p, &s, &t, 0, 400_000, 1);
        for th in [2usize, 3, 8] {
            assert_eq!(search_parallel(&p, &s, &t, 0, 400_000, th), serial, "threads {th}");
        }
        assert!(serial.is_some());
        // pow disabled: nonce 0 qualifies
        assert_eq!(search_range(&p, &s, &None, 0, 10, 1).unwrap().0, 0);
        // an impossible target
        assert!(search_range(&p, &s, &Some([0u8; 32]), 0, 5_000, 1).is_none());
    }

    #[test]
    fn target_edge_cases() {
        // difficulty 0 (or negative) = PoW disabled
        assert_eq!(target_bytes(0), None);
        assert_eq!(target_bytes(-5), None);
        // compact targets: 32 bytes wide stays as is, 33 bytes is wider than a hash and accepts everything
        let mut t32 = [0u8; 32];
        t32[0] = 0xff;
        t32[1] = 0xff;
        assert_eq!(target_bytes(0x2100_ffff), Some(t32));
        assert_eq!(target_bytes(0x2200_ffff), Some([0xff; 32]));
        // narrower targets are padded on the left, not truncated
        let t = target_bytes(0x2000_ffff).unwrap();
        assert_eq!(&t[..3], &[0x00, 0xff, 0xff]);
        // a digest EQUAL to the target qualifies (int(hash) <= target)
        let mut d = [0u8; 32];
        d[2] = 7;
        assert!(meets(&d, &Some(d)));
        d[2] = 8;
        let mut lower = [0u8; 32];
        lower[2] = 7;
        assert!(!meets(&d, &Some(lower)));
        assert!(meets(&d, &None));
    }

    #[test]
    fn a_hit_in_the_last_partial_chunk_and_strided_searches() {
        use crate::difficulty::{bits_to_target, target_to_compact};
        use crate::params::Params;
        let compact = target_to_compact(&bits_to_target(14, &Params::mainnet())) as i128;
        // a header whose first hit lies beyond two full chunks
        let mut found = None;
        for ts in 1_700_000_000..1_700_000_200 {
            let mut b = block(compact);
            b.timestamp = ts;
            let (p, s) = header_parts(&b);
            let t = target_bytes(compact);
            if let Some((n, h)) = search_range(&p, &s, &t, 0, 2_000_000, 1) {
                if n > 2 * CHUNK + 5 && n < 8 * CHUNK {
                    found = Some((p, s, t, n, h));
                    break;
                }
            }
        }
        let (p, s, t, n, h) = found.expect("a suitable header");
        // the range ends right after the hit: the last chunk is partial
        for th in [1usize, 2, 4] {
            assert_eq!(search_parallel(&p, &s, &t, 0, n + 1, th), Some((n, h.clone())), "threads {th}");
        }
        assert_eq!(search_parallel(&p, &s, &t, 0, n, 3), None); // one short: nothing
        // stride: only nonces start, start+step, ... are tried
        let hits: Vec<u64> = (0..60_000u64).filter(|k| search_range(&p, &s, &t, *k, *k + 1, 1).is_some()).collect();
        assert!(hits.len() >= 3);
        for (start, step) in [(0u64, 3u64), (1, 7), (2, 5)] {
            let want = hits.iter().copied().find(|k| *k >= start && (*k - start) % step == 0);
            assert_eq!(search_range(&p, &s, &t, start, 60_000, step).map(|x| x.0), want, "start {start} step {step}");
        }
    }
}
