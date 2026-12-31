//! Conformance with the Python node's wire code (vectors written by tools/gen_wire_vectors.py).

use artcoin_net::addr::parse_addr;
use artcoin_net::wire::*;
use serde_json::Value;

fn load() -> Value {
    let path = format!("{}/../vectors/wire_vectors.json", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}"))).unwrap()
}
fn unhex(s: &str) -> Vec<u8> {
    assert!(s.len() % 2 == 0);
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap()).collect()
}
fn val(text: &str) -> Value {
    serde_json::from_str(text).unwrap()
}

#[test]
fn constants_match_python() {
    let v = load();
    assert_eq!(unhex(v["magic"].as_str().unwrap()), MAGIC);
    assert_eq!(v["max_msg_size"].as_u64().unwrap() as usize, MAX_MSG_SIZE);
}

#[test]
fn encode_is_byte_identical() {
    let v = load();
    for e in v["encode"].as_array().unwrap() {
        let cmd = e["command"].as_str().unwrap();
        let body = e["body"].as_str().unwrap();
        let frame = unhex(e["frame"].as_str().unwrap());
        assert_eq!(encode_frame(cmd, body.as_bytes()), frame, "{cmd} {body}");
        // and it reads back as what Python meant
        let m = decode_message(&frame).unwrap_or_else(|| panic!("own frame not decodable: {cmd} {body}"));
        assert_eq!(m.payload, val(body));
        // re-serialising the Value (key order and escapes may differ) still yields a frame Python would accept
        let again = decode_message(&encode_message(cmd, &m.payload)).unwrap();
        assert_eq!(again, m);
    }
}

#[test]
fn decode_agrees_with_python() {
    let v = load();
    let (mut some, mut none) = (0, 0);
    for d in v["decode"].as_array().unwrap() {
        let data = unhex(d["data"].as_str().unwrap());
        let got = decode_message(&data);
        match &d["result"] {
            Value::Null => {
                none += 1;
                assert!(got.is_none(), "Python refuses, Rust accepted {:?}", got);
            }
            r => {
                some += 1;
                let m = got.unwrap_or_else(|| panic!("Python accepts, Rust refused: {}", d["data"]));
                assert_eq!(m.command, r[0].as_str().unwrap());
                assert_eq!(m.payload, val(r[1].as_str().unwrap()));
            }
        }
    }
    assert!(some > 100 && none > 100, "vectors must cover both outcomes ({some}/{none})");
}

fn chunk_bytes(c: &Value) -> Vec<u8> {
    match c {
        Value::String(s) => unhex(s),
        o => vec![o["fill"].as_u64().unwrap() as u8; o["count"].as_u64().unwrap() as usize],
    }
}

#[test]
fn streams_agree_with_python() {
    let v = load();
    let mut closed_seen = 0;
    for (n, s) in v["streams"].as_array().unwrap().iter().enumerate() {
        let mut fb = FrameBuffer::new();
        let mut got = Vec::new();
        let mut closed = false;
        for c in s["chunks"].as_array().unwrap() {
            match fb.feed(&chunk_bytes(c)) {
                Ok(msgs) => got.extend(msgs),
                Err(Overflow) => {
                    closed = true;
                    break;
                }
            }
        }
        let want: Vec<(String, Value)> = s["messages"]
            .as_array()
            .unwrap()
            .iter()
            .map(|m| (m[0].as_str().unwrap().to_string(), val(m[1].as_str().unwrap())))
            .collect();
        let have: Vec<(String, Value)> = got.into_iter().map(|m| (m.command, m.payload)).collect();
        assert_eq!(have, want, "stream {n}");
        assert_eq!(closed, s["closed"].as_bool().unwrap(), "stream {n}: disconnect");
        closed_seen += closed as usize;
    }
    assert!(closed_seen >= 1, "an overflow stream must be present");
}

#[test]
fn parse_addr_agrees_with_python() {
    let v = load();
    let (mut ok, mut bad) = (0, 0);
    for a in v["parse_addr"].as_array().unwrap() {
        let input = a["addr"].as_str().unwrap();
        let got = parse_addr(input);
        match &a["result"] {
            Value::Null => {
                bad += 1;
                assert_eq!(got, None, "{input:?}");
            }
            r => {
                ok += 1;
                assert_eq!(got, Some((r[0].as_str().unwrap().to_string(), r[1].as_u64().unwrap() as u16)), "{input:?}");
            }
        }
    }
    assert!(ok >= 8 && bad >= 20);
}

// ---- properties that do not need Python ----

#[test]
fn junk_is_linear_time() {
    // Python needed ~25 minutes for this before the .
    let mut fb = FrameBuffer::new();
    let t = std::time::Instant::now();
    assert_eq!(fb.feed(&vec![b'a'; 8 * 1024 * 1024]).unwrap(), vec![]);
    assert!(t.elapsed().as_secs() < 2, "resync must be linear");
    assert!(fb.pending() < HEADER_LEN);
}

#[test]
fn partial_magic_survives_a_chunk_boundary() {
    let frame = encode_message("ping", &serde_json::json!({"nonce": 7}));
    let mut fb = FrameBuffer::new();
    let mut junk = vec![b'x'; 100];
    junk.extend_from_slice(&frame[..2]); // half of the magic arrives first
    assert!(fb.feed(&junk).unwrap().is_empty());
    let msgs = fb.feed(&frame[2..]).unwrap();
    assert_eq!(msgs.len(), 1);
    assert_eq!(msgs[0].command, "ping");
}

#[test]
fn every_split_point_gives_the_same_messages() {
    let mut all = Vec::new();
    for i in 0..4 {
        all.extend(encode_message("inv", &serde_json::json!({"items": [{"type": "block", "height": i}]})));
        all.extend_from_slice(b"noise");
    }
    let mut whole = FrameBuffer::new();
    let want = whole.feed(&all).unwrap();
    assert_eq!(want.len(), 4);
    for cut in 0..=all.len() {
        let mut fb = FrameBuffer::new();
        let mut got = fb.feed(&all[..cut]).unwrap();
        got.extend(fb.feed(&all[cut..]).unwrap());
        assert_eq!(got, want, "cut at {cut}");
    }
}

#[test]
fn size_limit_boundary_agrees_with_python() {
    let v = load();
    for b in v["decode_boundary"].as_array().unwrap() {
        let n = b["body_len"].as_u64().unwrap() as usize;
        let mut body = b"{}".to_vec();
        body.resize(n, b' ');
        // build the header by hand: encode_frame is the same code path, but this keeps the length explicit
        let got = decode_message(&encode_frame("ping", &body));
        match &b["result"] {
            Value::Null => assert!(got.is_none(), "len {n}"),
            r => assert_eq!(got.unwrap().payload, val(r[1].as_str().unwrap()), "len {n}"),
        }
    }
}
