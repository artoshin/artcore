//! Validator display names -- explicit tables, no Unicode database (see registry.py).
//! Letters: ASCII A-Z a-z and the Cyrillic of Russian + Mongolian; digits ASCII; punctuation ` -_.&'`.

pub const NAME_MIN_LEN: usize = 3;
pub const NAME_MAX_LEN: usize = 32;
const PUNCT: [char; 6] = [' ', '-', '_', '.', '&', '\''];
const RESERVED: [&str; 11] = [
    "artcoin", "artcoinfoundation", "artcoinofficial", "official", "admin", "administrator", "genesis",
    "validator", "foundation", "team", "support",
];

/// CPython's `str.isspace()` for every code point (verified exhaustively by a test against Python).
pub fn is_py_space(c: char) -> bool {
    matches!(c as u32,
        0x09..=0x0D | 0x1C..=0x1F | 0x20 | 0x85 | 0xA0 | 0x1680 | 0x2000..=0x200A | 0x2028 | 0x2029 | 0x202F | 0x205F | 0x3000)
}

fn is_latin(c: char) -> bool {
    c.is_ascii_alphabetic()
}

fn is_cyrillic(c: char) -> bool {
    matches!(c as u32, 0x0410..=0x044F | 0x0401 | 0x0451 | 0x04E8 | 0x04E9 | 0x04AE | 0x04AF)
}

fn is_alnum(c: char) -> bool {
    is_latin(c) || is_cyrillic(c) || c.is_ascii_digit()
}

fn fold(c: char) -> char {
    let o = c as u32;
    match o {
        0x41..=0x5A | 0x0410..=0x042F => char::from_u32(o + 32).unwrap_or(c),
        0x0401 => '\u{0451}',
        0x04E8 => '\u{04E9}',
        0x04AE => '\u{04AF}',
        _ => c,
    }
}

/// `" ".join(raw.split())`
pub fn collapse_ws(raw: &str) -> String {
    raw.split(is_py_space).filter(|w| !w.is_empty()).collect::<Vec<_>>().join(" ")
}

/// Uniqueness skeleton: folded, separators removed.
pub fn name_key(clean: &str) -> String {
    clean.chars().map(fold).filter(|c| !PUNCT.contains(c)).collect()
}

/// `Ok(cleaned)` or `Err(message)`.
pub fn validate_name(raw: &str) -> Result<String, String> {
    let clean = collapse_ws(raw);
    let n = clean.chars().count();
    if !(NAME_MIN_LEN..=NAME_MAX_LEN).contains(&n) {
        return Err("Name length".into());
    }
    for c in clean.chars() {
        if !(is_alnum(c) || PUNCT.contains(&c)) {
            return Err(format!("Character {c:?} is not allowed"));
        }
    }
    let first = clean.chars().next().unwrap_or(' ');
    let last = clean.chars().last().unwrap_or(' ');
    if !(is_alnum(first) && is_alnum(last)) {
        return Err("Name must start and end with a letter or digit".into());
    }
    let folded: String = clean.chars().map(fold).collect();
    if folded.starts_with("art1") {
        return Err("Name must not look like an address".into());
    }
    if clean.chars().any(is_latin) && clean.chars().any(is_cyrillic) {
        return Err("Name must not mix Latin and Cyrillic letters".into());
    }
    if RESERVED.contains(&name_key(&clean).as_str()) {
        return Err("That name is reserved".into());
    }
    Ok(clean)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn examples() {
        assert_eq!(validate_name("  Acme   Corp  ").unwrap(), "Acme Corp");
        assert_eq!(validate_name("Монгол Банк").unwrap(), "Монгол Банк");
        assert!(validate_name("G\u{043e}\u{043e}gle").is_err());
        assert!(validate_name("ArtCoin").is_err());
        assert!(validate_name("art1fake").is_err());
        assert!(validate_name("ab").is_err());
        assert_eq!(name_key("Acme-Corp"), name_key("ACME_CORP"));
        assert_eq!(name_key("Өнөр"), name_key("өнөр"));
    }
}
