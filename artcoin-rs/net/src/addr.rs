//! Peer address parsing, identical to `artcoin.network.p2p.parse_addr` (strict ASCII ).

/// `"host:port"` -> `(host, port)`; `None` if it is not a plausible peer address.
///
/// Host: 1+ printable ASCII characters without spaces (`!`..=`~`), exactly one `:` in the whole string,
/// at most 100 characters, port: ASCII digits only, value 1..=65535 (leading zeros allowed, as in Python).
pub fn parse_addr(a: &str) -> Option<(String, u16)> {
    if !a.is_ascii() || a.len() > 100 || a.bytes().filter(|&b| b == b':').count() != 1 {
        return None;
    }
    let (host, port) = a.split_once(':')?;
    if host.is_empty() || !host.bytes().all(|b| (b'!'..=b'~').contains(&b)) {
        return None;
    }
    if port.is_empty() || !port.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    // Python's int() has no limit; anything with more than 5 significant digits is out of range anyway.
    let trimmed = port.trim_start_matches('0');
    if trimmed.len() > 5 {
        return None;
    }
    let n: u32 = if trimmed.is_empty() { 0 } else { trimmed.parse().ok()? };
    if n == 0 || n > 65535 {
        return None;
    }
    Some((host.to_string(), n as u16))
}
