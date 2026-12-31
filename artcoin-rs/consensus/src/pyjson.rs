//! A JSON parser that accepts EXACTLY what CPython's `json.loads` accepts (the C scanner, strict mode)
//! for the shapes consensus cares about -- action memos.
//!
//! Why not serde_json: it rejects `NaN` / `Infinity`, treats big ints as floats and has its own
//! recursion limit. Any difference means one implementation accepts a transaction the other
//! rejects, i.e. a chain split.
//!
//! Deliberate, documented differences (both are made consensus rules in the Python reference too,
//! see `actions._json`):
//!  * nesting deeper than [`MAX_DEPTH`] is rejected (CPython's own limit depends on the stack depth
//!    at the call site, so it cannot be a consensus rule);
//!  * a string that decodes to a lone UTF-16 surrogate is rejected (Rust strings cannot hold it).

use std::collections::BTreeMap;

pub const MAX_DEPTH: usize = 16;
const MAX_INT_DIGITS: usize = 4300; // CPython's default int<->str conversion limit

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PyJson {
    Null,
    Bool(bool),
    Int(i128),
    /// an integer too large for i128 (decimal text, with sign)
    BigInt(String),
    /// any float, including NaN / Infinity (the value is never needed: floats are never valid payload fields)
    Float,
    Str(String),
    Arr(Vec<PyJson>),
    /// duplicate keys: the LAST value wins, like a Python dict
    Obj(BTreeMap<String, PyJson>),
}

impl PyJson {
    pub fn as_obj(&self) -> Option<&BTreeMap<String, PyJson>> {
        if let PyJson::Obj(m) = self { Some(m) } else { None }
    }
    /// an integer that does not fit an i128, at any depth
    pub fn has_big_int(&self) -> bool {
        match self {
            PyJson::BigInt(_) => true,
            PyJson::Arr(a) => a.iter().any(|v| v.has_big_int()),
            PyJson::Obj(m) => m.values().any(|v| v.has_big_int()),
            _ => false,
        }
    }
    /// `isinstance(x, int) and not isinstance(x, bool)` as an i128 (BigInt -> None).
    pub fn as_int(&self) -> Option<i128> {
        if let PyJson::Int(n) = self { Some(*n) } else { None }
    }
    pub fn as_str(&self) -> Option<&str> {
        if let PyJson::Str(s) = self { Some(s) } else { None }
    }
}

/// `json.loads(text)`; `None` where Python raises (or where the documented differences apply).
pub fn loads(text: &str) -> Option<PyJson> {
    let mut p = Parser { b: text.as_bytes(), i: 0 };
    p.ws();
    let v = p.value(0)?;
    p.ws();
    if p.i != p.b.len() {
        return None; // "Extra data"
    }
    Some(v)
}

/// Shape signature used by the differential tests: sorted keys, ints in decimal, floats as `F`.
pub fn signature(v: &PyJson) -> String {
    use artcoin_primitives::json::string_ascii;
    match v {
        PyJson::Null => "null".into(),
        PyJson::Bool(b) => (if *b { "true" } else { "false" }).into(),
        PyJson::Int(n) => n.to_string(),
        PyJson::BigInt(s) => s.clone(),
        PyJson::Float => "F".into(),
        PyJson::Str(s) => string_ascii(s),
        PyJson::Arr(a) => format!("[{}]", a.iter().map(signature).collect::<Vec<_>>().join(",")),
        PyJson::Obj(m) => format!(
            "{{{}}}",
            m.iter().map(|(k, v)| format!("{}:{}", string_ascii(k), signature(v))).collect::<Vec<_>>().join(",")
        ),
    }
}

struct Parser<'a> {
    b: &'a [u8],
    i: usize,
}

impl<'a> Parser<'a> {
    fn ws(&mut self) {
        while self.i < self.b.len() && matches!(self.b[self.i], b' ' | b'\t' | b'\n' | b'\r') {
            self.i += 1;
        }
    }

    fn lit(&mut self, s: &str) -> bool {
        if self.b[self.i..].starts_with(s.as_bytes()) {
            self.i += s.len();
            true
        } else {
            false
        }
    }

    fn value(&mut self, depth: usize) -> Option<PyJson> {
        let c = *self.b.get(self.i)?;
        match c {
            b'"' => self.string().map(PyJson::Str),
            b'{' => self.object(depth + 1),
            b'[' => self.array(depth + 1),
            b'n' if self.lit("null") => Some(PyJson::Null),
            b't' if self.lit("true") => Some(PyJson::Bool(true)),
            b'f' if self.lit("false") => Some(PyJson::Bool(false)),
            b'N' if self.lit("NaN") => Some(PyJson::Float),
            b'I' if self.lit("Infinity") => Some(PyJson::Float),
            b'-' if self.b[self.i..].starts_with(b"-Infinity") => {
                self.i += 9;
                Some(PyJson::Float)
            }
            b'-' | b'0'..=b'9' => self.number(),
            _ => None,
        }
    }

    fn number(&mut self) -> Option<PyJson> {
        let start = self.i;
        if self.b[self.i] == b'-' {
            self.i += 1;
        }
        match self.b.get(self.i)? {
            b'0' => self.i += 1,
            b'1'..=b'9' => {
                while self.i < self.b.len() && self.b[self.i].is_ascii_digit() {
                    self.i += 1;
                }
            }
            _ => return None,
        }
        let int_end = self.i;
        let mut is_float = false;
        // fraction: only taken when a digit follows the '.'
        if self.b.get(self.i) == Some(&b'.') && self.b.get(self.i + 1).map_or(false, |c| c.is_ascii_digit()) {
            self.i += 1;
            while self.i < self.b.len() && self.b[self.i].is_ascii_digit() {
                self.i += 1;
            }
            is_float = true;
        }
        // exponent: only taken when well-formed
        if matches!(self.b.get(self.i), Some(b'e') | Some(b'E')) {
            let mut j = self.i + 1;
            if matches!(self.b.get(j), Some(b'+') | Some(b'-')) {
                j += 1;
            }
            if self.b.get(j).map_or(false, |c| c.is_ascii_digit()) {
                while j < self.b.len() && self.b[j].is_ascii_digit() {
                    j += 1;
                }
                self.i = j;
                is_float = true;
            }
        }
        if is_float {
            return Some(PyJson::Float);
        }
        let text = std::str::from_utf8(&self.b[start..int_end]).ok()?;
        let digits = text.trim_start_matches('-').len();
        if digits > MAX_INT_DIGITS {
            return None;
        }
        match text.parse::<i128>() {
            Ok(n) => Some(PyJson::Int(n)),
            Err(_) => Some(PyJson::BigInt(text.to_string())),
        }
    }

    fn hex4(&mut self) -> Option<u32> {
        let s = self.b.get(self.i..self.i + 4)?;
        let mut v = 0u32;
        for &c in s {
            v = v * 16 + (c as char).to_digit(16)?;
        }
        self.i += 4;
        Some(v)
    }

    fn string(&mut self) -> Option<String> {
        self.i += 1; // opening quote
        let mut out: Vec<u8> = Vec::new();
        loop {
            let c = *self.b.get(self.i)?;
            match c {
                b'"' => {
                    self.i += 1;
                    return String::from_utf8(out).ok();
                }
                b'\\' => {
                    self.i += 1;
                    let e = *self.b.get(self.i)?;
                    self.i += 1;
                    let ch = match e {
                        b'"' => '"',
                        b'\\' => '\\',
                        b'/' => '/',
                        b'b' => '\u{8}',
                        b'f' => '\u{c}',
                        b'n' => '\n',
                        b'r' => '\r',
                        b't' => '\t',
                        b'u' => {
                            let hi = self.hex4()?;
                            if (0xD800..0xDC00).contains(&hi) {
                                // a high surrogate must be followed by \uDC00..DFFF to form a scalar value
                                if self.b.get(self.i) == Some(&b'\\') && self.b.get(self.i + 1) == Some(&b'u') {
                                    self.i += 2;
                                    let lo = self.hex4()?;
                                    if !(0xDC00..0xE000).contains(&lo) {
                                        return None; // lone surrogate (documented difference)
                                    }
                                    char::from_u32(0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00))?
                                } else {
                                    return None; // lone surrogate
                                }
                            } else if (0xDC00..0xE000).contains(&hi) {
                                return None; // lone low surrogate
                            } else {
                                char::from_u32(hi)?
                            }
                        }
                        _ => return None,
                    };
                    let mut buf = [0u8; 4];
                    out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
                }
                c if c < 0x20 => return None, // strict mode: no raw control characters
                c => {
                    out.push(c);
                    self.i += 1;
                }
            }
        }
    }

    fn array(&mut self, depth: usize) -> Option<PyJson> {
        if depth > MAX_DEPTH {
            return None;
        }
        self.i += 1;
        let mut v = Vec::new();
        self.ws();
        if self.b.get(self.i) == Some(&b']') {
            self.i += 1;
            return Some(PyJson::Arr(v));
        }
        loop {
            self.ws();
            v.push(self.value(depth)?);
            self.ws();
            match self.b.get(self.i)? {
                b',' => self.i += 1,
                b']' => {
                    self.i += 1;
                    return Some(PyJson::Arr(v));
                }
                _ => return None,
            }
        }
    }

    fn object(&mut self, depth: usize) -> Option<PyJson> {
        if depth > MAX_DEPTH {
            return None;
        }
        self.i += 1;
        let mut m = BTreeMap::new();
        self.ws();
        if self.b.get(self.i) == Some(&b'}') {
            self.i += 1;
            return Some(PyJson::Obj(m));
        }
        loop {
            self.ws();
            if self.b.get(self.i) != Some(&b'"') {
                return None;
            }
            let k = self.string()?;
            self.ws();
            if self.b.get(self.i) != Some(&b':') {
                return None;
            }
            self.i += 1;
            self.ws();
            let v = self.value(depth)?;
            m.insert(k, v);
            self.ws();
            match self.b.get(self.i)? {
                b',' => self.i += 1,
                b'}' => {
                    self.i += 1;
                    return Some(PyJson::Obj(m));
                }
                _ => return None,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sig(s: &str) -> Option<String> {
        loads(s).map(|v| signature(&v))
    }

    #[test]
    fn python_accepts_what_serde_rejects() {
        assert_eq!(sig("NaN").as_deref(), Some("F"));
        assert_eq!(sig("[Infinity,-Infinity]").as_deref(), Some("[F,F]"));
        assert_eq!(sig(r#"{"a":1,"a":2}"#).as_deref(), Some(r#"{"a":2}"#));
        assert_eq!(sig("123456789012345678901234567890123456789012").as_deref(), Some("123456789012345678901234567890123456789012"));
        assert_eq!(sig("1E400").as_deref(), Some("F"));
        assert_eq!(sig(" \t\n\r[1 , 2 ]\n").as_deref(), Some("[1,2]"));
    }

    #[test]
    fn python_rejects() {
        for bad in ["", "01", "[01]", "1.", ".5", "+1", "[1,]", "{\"a\":1,}", "{a:1}", "'a'", "tru", "nul", "NaN1",
                    "\"a\nb\"", "\"\\x\"", "\"\\u12\"", "[1]x", "--1", "- 1", "[", "{\"a\"}", "\u{a0}1", "1_0"] {
            assert_eq!(sig(bad), None, "{bad:?}");
        }
    }

    #[test]
    fn strings_and_escapes() {
        assert_eq!(sig(r#""\u00e9\ud83d\ude00\/""#).as_deref(), Some(r#""\u00e9\ud83d\ude00/""#));
        assert_eq!(sig(r#""\ud800""#), None); // lone surrogate: documented difference
        assert_eq!(sig(r#""\udc00x""#), None);
    }

    #[test]
    fn depth_limit() {
        assert!(loads(&format!("{}1{}", "[".repeat(16), "]".repeat(16))).is_some());
        assert!(loads(&format!("{}1{}", "[".repeat(17), "]".repeat(17))).is_none());
    }
}
