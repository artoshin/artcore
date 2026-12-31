//! The protocol engine against the real Python `P2PNetwork` (tools/gen_proto_vectors.py): after EVERY step the messages
//! sent and the whole observable state must be identical.

use artcoin_net::proto::*;
use artcoin_net::wire::Message;
use serde_json::{json, Value};
use std::collections::BTreeSet;

fn load() -> Value {
    let path = format!("{}/../vectors/proto_vectors.json", env!("CARGO_MANIFEST_DIR"));
    serde_json::from_str(&std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path}: {e}"))).unwrap()
}
fn val(text: &str) -> Value {
    serde_json::from_str(text).unwrap()
}

/// The scripted chain of the generator (verdicts by hash prefix).
struct Fake {
    blocks: Vec<(i64, String)>,
    side: BTreeSet<String>,
    pending: Vec<Value>,
    pool: Vec<Value>,
}
impl Fake {
    fn from(c: &Value) -> Fake {
        let n = c["n"].as_i64().unwrap();
        Fake {
            blocks: (0..n).map(|i| (i, format!("h{i}"))).collect(),
            side: c["side"].as_array().unwrap().iter().map(|v| v.as_str().unwrap().to_string()).collect(),
            pending: c["pending"].as_array().unwrap().clone(),
            pool: c["pool"].as_array().unwrap().clone(),
        }
    }
}
impl ChainPort for Fake {
    fn chain_id(&self) -> String {
        "testchain".into()
    }
    fn len(&self) -> usize {
        self.blocks.len()
    }
    fn hash_at(&self, i: usize) -> String {
        self.blocks[i].1.clone()
    }
    fn dict_at(&self, i: usize) -> Value {
        json!({ "index": self.blocks[i].0, "hash": self.blocks[i].1 })
    }
    fn is_side_block(&self, h: &str) -> bool {
        self.side.contains(h)
    }
    fn parse_block(&self, v: &Value) -> Option<(i64, String)> {
        let o = v.as_object()?;
        Some((o.get("index")?.as_i64()?, o.get("hash")?.as_str()?.to_string()))
    }
    fn submit_block(&mut self, raw: &Value) -> Option<(bool, String)> {
        let (index, hash) = self.parse_block(raw)?;
        if hash.starts_with("boom") {
            return None;
        }
        if hash.starts_with("ok") {
            if index == self.blocks.len() as i64 {
                self.blocks.push((index, hash));
            }
            return Some((true, "accepted".into()));
        }
        if hash.starts_with("orp") {
            return Some((false, "Orphan block".into()));
        }
        Some((false, "invalid block".into()))
    }
    fn pending_tx_by_hash(&self, h: &str) -> Option<Value> {
        self.pending.iter().find(|t| t["hash"] == h).cloned()
    }
    fn parse_tx(&self, v: &Value) -> bool {
        v.as_object().map_or(false, |o| o.get("hash").map_or(false, Value::is_string))
    }
    fn add_transaction(&mut self, raw: &Value) -> Option<(bool, String)> {
        let h = raw["hash"].as_str()?.to_string();
        if h.starts_with("boom") {
            return None;
        }
        if h.starts_with("ok") {
            self.pending.push(raw.clone());
            return Some((true, "ok".into()));
        }
        if h.starts_with("sig") {
            return Some((false, "Invalid Signature".into()));
        }
        if h.starts_with("pkf") {
            return Some((false, "Invalid public key format".into()));
        }
        Some((false, "rejected".into()))
    }
    fn add_attestation(&mut self, raw: &Value) -> Option<(bool, String)> {
        let h = raw["hash"].as_str()?;
        Some(if h.starts_with("boom") {
            return None;
        } else if h.starts_with("new") {
            (true, ATTEST_NEW.into())
        } else if h.starts_with("dup") {
            (true, "already known".into())
        } else if h.starts_with("sig") {
            (false, "bad signature".into())
        } else if h.starts_with("dnm") {
            (false, "key does not match".into())
        } else {
            (false, "rejected".into())
        })
    }
    fn attestation_pool(&self) -> Vec<Value> {
        self.pool.iter().take(300).cloned().collect()
    }
}

fn state_json(net: &Net, chain: &Fake) -> Value {
    let peers: Vec<Value> = net
        .listed()
        .map(|p| {
            json!({ "id": p.id, "connected": p.connected, "handshaked": p.handshaked, "version": p.version,
                    "score": p.score, "expected": p.expected_blocks, "sync_until": p.sync_until,
                    "listen": p.listen_addr, "node_id": p.node_id, "msg_count": p.msg_count })
        })
        .collect();
    json!({
        "peers": peers, "known": net.known_peers.iter().collect::<Vec<_>>(), "self": net.self_addrs.iter().collect::<Vec<_>>(),
        "banned": net.banned.iter().map(|(k, v)| (k.clone(), json!(v))).collect::<serde_json::Map<_, _>>(),
        "height": chain.blocks.len() as i64 - 1,
        "seeds": net.seeds.iter().collect::<Vec<_>>(),
    })
}

/// (peer, command, payload) of the sends; rejects keep only `cmd` (CPython's exception text is not reproduced)
fn sends(actions: &[Action]) -> Vec<(u64, String, Value)> {
    actions
        .iter()
        .filter_map(|a| match a {
            Action::Send { peer, command, payload } => Some((*peer, command.clone(), payload.clone())),
            _ => None,
        })
        .collect()
}
fn normalise(mut s: (u64, String, Value)) -> (u64, String, Value) {
    if s.1 == "reject" && s.2.get("cmd").is_some() {
        s.2 = json!({ "cmd": s.2["cmd"] });
    }
    if s.1 == "peers" {
        let mut l: Vec<String> = s.2["peers"].as_array().unwrap().iter().map(|v| v.as_str().unwrap().to_string()).collect();
        l.sort();
        s.2 = json!({ "peers": l });
    }
    s
}

#[test]
fn engine_matches_python_after_every_step() {
    let v = load();
    let (mut steps, mut rejects, mut bans, mut sent) = (0usize, 0usize, 0usize, 0usize);
    for scn in v["scenarios"].as_array().unwrap() {
        let name = scn["name"].as_str().unwrap();
        let mut chain = Fake::from(&scn["chain"]);
        let mut net = Net::new(scn["node_id"].as_str().unwrap(), true, scn["max_peers"].as_u64().unwrap() as usize, 7);
        net.require_auth = false; // the vectors script peers without keys (the Python oracle runs with REQUIRE_AUTH = False too)
        for k in scn["known"].as_array().unwrap() {
            net.known_peers.insert(k.as_str().unwrap().to_string());
        }
        for k in scn["seeds"].as_array().unwrap() {
            net.seeds.insert(k.as_str().unwrap().to_string());
        }
        let mut prev_known: BTreeSet<String> = net.known_peers.clone();
        for (n, (st, want)) in scn["steps"].as_array().unwrap().iter().zip(scn["steps_out"].as_array().unwrap()).enumerate() {
            let t = st["t"].as_f64().unwrap();
            let at = format!("{name} step {n} ({})", st);
            let mut got: Vec<(u64, String, Value)> = Vec::new();
            match st["op"].as_str().unwrap() {
                "add_peer" => {
                    let ok = net.add_peer(
                        st["id"].as_u64().unwrap(), st["ip"].as_str().unwrap(), st["port"].as_u64().unwrap() as u16,
                        st["outbound"].as_bool().unwrap(), st["listen"].as_str().map(str::to_string), t,
                    );
                    assert_eq!(ok, want["added"].as_bool().unwrap(), "{at}");
                }
                _ => {
                    let id = st["peer"].as_u64().unwrap();
                    if net.peer(id).is_none() {
                        assert_eq!(want["skipped"], json!(true), "{at}");
                    } else {
                        let m = Message { command: st["cmd"].as_str().unwrap().to_string(), payload: st["payload"].clone() };
                        got = sends(&net.on_message(id, t, m, &mut chain));
                    }
                }
            }
            // messages
            let want_out: Vec<(u64, String, Value)> = want["out"]
                .as_array()
                .unwrap()
                .iter()
                .map(|o| (o[0].as_u64().unwrap(), o[1].as_str().unwrap().to_string(), val(o[2].as_str().unwrap())))
                .collect();
            sent += want_out.len();
            rejects += want_out.iter().filter(|o| o.1 == "reject").count();
            let (g, w): (Vec<_>, Vec<_>) = (
                got.into_iter().map(normalise).collect(),
                want_out.into_iter().map(normalise).collect(),
            );
            // an answer to getpeers is a random choice of at most 100: only its size and membership can be compared
            let big = w.iter().any(|o| o.1 == "peers" && o.2["peers"].as_array().unwrap().len() >= 100);
            if big {
                assert_eq!(g.len(), w.len(), "{at}");
                for (a, b) in g.iter().zip(&w) {
                    assert_eq!((a.0, &a.1), (b.0, &b.1), "{at}");
                    if a.1 == "peers" {
                        let l = a.2["peers"].as_array().unwrap();
                        assert_eq!(l.len(), b.2["peers"].as_array().unwrap().len(), "{at}");
                        let set: BTreeSet<&str> = l.iter().map(|x| x.as_str().unwrap()).collect();
                        assert_eq!(set.len(), l.len(), "{at}: duplicates");
                        assert!(set.iter().all(|x| prev_known.contains(*x)), "{at}: unknown address");
                    } else {
                        assert_eq!(a, b, "{at}");
                    }
                }
            } else {
                assert_eq!(g, w, "{at}: messages");
            }
            // state
            let mine = state_json(&net, &chain);
            assert_eq!(mine, want["state"], "{at}: state");
            bans += mine["banned"].as_object().unwrap().len().min(1);
            prev_known = net.known_peers.clone();
            steps += 1;
        }
    }
    assert!(steps > 5000 && rejects > 100 && sent > 1500 && bans > 50, "vectors too thin: {steps} {rejects} {sent} {bans}");
}
