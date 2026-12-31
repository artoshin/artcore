//! Python-compatible JSON string/number text.
//!
//! The transaction hash is `sha256(json.dumps([...], separators=(",", ":"),
//! ensure_ascii=False))` and the block hash is `sha256(json.dumps({...},
//! sort_keys=True, separators=(",", ":")))` (default `ensure_ascii=True`). To
//! get byte-identical output without depending on serde_json's formatting we
//! write the (tiny) subset by hand and test it against Python-made vectors.

use core::fmt::Write;
use std::collections::BTreeMap;

fn push_escaped(out: &mut String, s: &str, ensure_ascii: bool) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c if ensure_ascii && !(' '..='~').contains(&c) => {
                let mut buf = [0u16; 2];
                for unit in c.encode_utf16(&mut buf) {
                    let _ = write!(out, "\\u{:04x}", unit);
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// `json.dumps(s, ensure_ascii=False)`.
pub fn string(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    push_escaped(&mut o, s, false);
    o
}

/// `json.dumps(s)` (default `ensure_ascii=True`).
pub fn string_ascii(s: &str) -> String {
    let mut o = String::with_capacity(s.len() + 2);
    push_escaped(&mut o, s, true);
    o
}

/// A JSON value with a CANONICAL text form: object keys sorted (BTreeMap = UTF-8 byte order =
/// code-point order, exactly Python's `sort_keys`), compact separators, `ensure_ascii=True`.
/// Integers only -- there is deliberately no float variant.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Json {
    Null,
    Bool(bool),
    Int(i128),
    Str(String),
    Arr(Vec<Json>),
    Obj(BTreeMap<String, Json>),
}

impl Json {
    pub fn obj<const N: usize>(items: [(&str, Json); N]) -> Json {
        Json::Obj(items.into_iter().map(|(k, v)| (k.to_string(), v)).collect())
    }
    pub fn str(s: &str) -> Json {
        Json::Str(s.to_string())
    }

    /// `json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`.
    pub fn canonical(&self) -> String {
        let mut o = String::new();
        self.write(&mut o);
        o
    }

    fn write(&self, o: &mut String) {
        match self {
            Json::Null => o.push_str("null"),
            Json::Bool(b) => o.push_str(if *b { "true" } else { "false" }),
            Json::Int(n) => {
                let _ = write!(o, "{}", n);
            }
            Json::Str(s) => push_escaped(o, s, true),
            Json::Arr(a) => {
                o.push('[');
                for (i, v) in a.iter().enumerate() {
                    if i > 0 {
                        o.push(',');
                    }
                    v.write(o);
                }
                o.push(']');
            }
            Json::Obj(m) => {
                o.push('{');
                for (i, (k, v)) in m.iter().enumerate() {
                    if i > 0 {
                        o.push(',');
                    }
                    push_escaped(o, k, true);
                    o.push(':');
                    v.write(o);
                }
                o.push('}');
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn canonical_matches_python_sort_keys() {
        let v = Json::obj([
            ("b", Json::Int(-5)),
            ("a", Json::Arr(vec![Json::Null, Json::Bool(true), Json::str("é")])),
            ("10", Json::Int(1)),
            ("9", Json::Int(2)),
        ]);
        // json.dumps({"b":-5,"a":[None,True,"é"],"10":1,"9":2}, sort_keys=True, separators=(",",":"))
        assert_eq!(v.canonical(), "{\"10\":1,\"9\":2,\"a\":[null,true,\"\\u00e9\"],\"b\":-5}");
    }

    #[test]
    fn plain_and_specials() {
        assert_eq!(string("abc"), "\"abc\"");
        assert_eq!(string("a\"b\\c"), "\"a\\\"b\\\\c\"");
        assert_eq!(string("\n\r\t\u{8}\u{c}\u{1}\u{1f}"), "\"\\n\\r\\t\\b\\f\\u0001\\u001f\"");
    }

    #[test]
    fn ensure_ascii_false_keeps_unicode_and_del() {
        assert_eq!(string("é\u{7f}\u{2028}😀"), "\"é\u{7f}\u{2028}😀\"");
    }

    #[test]
    fn ensure_ascii_true_escapes_like_python() {
        // json.dumps("é\x7f😀") == '"\\u00e9\\u007f\\ud83d\\ude00"'
        assert_eq!(string_ascii("é\u{7f}😀"), "\"\\u00e9\\u007f\\ud83d\\ude00\"");
        assert_eq!(string_ascii("plain ~"), "\"plain ~\"");
    }
}
