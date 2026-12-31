//! `bytes.fromhex()` as CPython implements it.
//!
//! The Python reference calls `bytes.fromhex(...)` on public keys and
//! signatures. That function ACCEPTS ASCII whitespace between byte pairs
//! (`"ab cd"` is valid) and upper-case digits. A strict hex decoder would
//! reject such a transaction that Python nodes accept, which splits the chain.
//! So the Rust core reproduces the exact rule: whitespace is skipped before each
//! byte; every byte needs two adjacent hex digits.

fn is_py_space(b: u8) -> bool {
    matches!(b, b' ' | b'\t' | b'\n' | b'\r' | 0x0b | 0x0c)
}

fn val(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// `Some(bytes)` where Python returns bytes, `None` where it raises ValueError.
pub fn from_hex(s: &str) -> Option<Vec<u8>> {
    let b = s.as_bytes();
    let mut i = 0;
    let mut out = Vec::with_capacity(b.len() / 2);
    loop {
        while i < b.len() && is_py_space(b[i]) {
            i += 1;
        }
        if i >= b.len() {
            return Some(out);
        }
        let hi = val(b[i])?;
        i += 1;
        let lo = val(*b.get(i)?)?;
        i += 1;
        out.push(hi << 4 | lo);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_cpython_rules() {
        assert_eq!(from_hex(""), Some(vec![]));
        assert_eq!(from_hex("abCD"), Some(vec![0xab, 0xcd]));
        assert_eq!(from_hex("ab cd\n01"), Some(vec![0xab, 0xcd, 0x01]));
        assert_eq!(from_hex(" ab "), Some(vec![0xab]));
        assert_eq!(from_hex("a bcd"), None); // space inside a pair
        assert_eq!(from_hex("abc"), None); // odd length
        assert_eq!(from_hex("zz"), None);
        assert_eq!(from_hex("é1"), None);
    }
}
