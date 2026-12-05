//! Peer authentication (protocol v3) of the Rust engine: two `Net`s complete the handshake by exchanging their `Action::Send`s, and every way of
//! cheating is refused. (The conformance vectors run with `require_auth = false`; this file and the Python<->Rust interop test cover the crypto.)

use artcoin_crypto::p2p::{self as auth, Identity};
use artcoin_net::proto::*;
use artcoin_net::wire::Message;
use serde_json::{json, Value};

struct Chain;
impl ChainPort for Chain {
    fn chain_id(&self) -> String { "testchain".into() }
    fn params_hash(&self) -> String { "params".into() }
    fn len(&self) -> usize { 1 }
    fn hash_at(&self, _: usize) -> String { "h0".into() }
    fn dict_at(&self, _: usize) -> Value { json!({ "index": 0, "hash": "h0" }) }
    fn is_side_block(&self, _: &str) -> bool { false }
    fn parse_block(&self, _: &Value) -> Option<(i64, String)> { None }
    fn submit_block(&mut self, _: &Value) -> Option<(bool, String)> { None }
    fn pending_tx_by_hash(&self, _: &str) -> Option<Value> { None }
    fn parse_tx(&self, _: &Value) -> bool { false }
    fn add_transaction(&mut self, _: &Value) -> Option<(bool, String)> { None }
    fn add_attestation(&mut self, _: &Value) -> Option<(bool, String)> { None }
    fn attestation_pool(&self) -> Vec<Value> { vec![] }
}

fn node(secret: u8, nonce: u8) -> Net {
    let mut n = Net::new("", true, 8, 1);
    n.set_identity(Identity::from_secret(&[secret; 32]).unwrap());
    n.set_nonce_source(Box::new(move || [nonce; 16]));
    n
}

fn sends(actions: Vec<Action>) -> Vec<(String, Value)> {
    actions.into_iter().filter_map(|a| match a { Action::Send { command, payload, .. } => Some((command, payload)), _ => None }).collect()
}
fn closed(actions: &[Action]) -> bool { actions.iter().any(|a| matches!(a, Action::Close { .. })) }
fn msg(c: &str, p: Value) -> Message { Message { command: c.into(), payload: p } }

/// the dialer `a` (peer 1 in b, peer 1 in a) introduces itself; returns b's verack
fn hello(a: &mut Net, b: &mut Net) -> Value {
    assert!(a.add_peer(1, "10.0.0.2", 6001, true, Some("10.0.0.2:6001".into()), 1.0));
    assert!(b.add_peer(1, "10.0.0.1", 7001, false, None, 1.0));
    let (nonce, pubkey) = a.begin_outbound(1).unwrap();
    let version = json!({ "version": PROTOCOL_VERSION, "height": 0, "chain_id": "testchain", "params_hash": "params", "addr": "10.0.0.1:6001",
                          "testnet": true, "services": ["full_node"], "node_id": a.node_id, "nonce": nonce, "pubkey": pubkey });
    let out = sends(b.on_message(1, 2.0, msg("version", version), &mut Chain));
    let verack = out.into_iter().find(|(c, _)| c == "verack").expect("verack").1;
    verack
}

#[test]
fn two_engines_authenticate_each_other() {
    let (mut a, mut b) = (node(7, 0x11), node(9, 0x22));
    let verack = hello(&mut a, &mut b);
    assert!(!b.peers[0].handshaked, "the responder waits for `auth`");
    let out = sends(a.on_message(1, 3.0, msg("verack", verack), &mut Chain));
    assert!(a.peers[0].handshaked && a.peers[0].authenticated);
    assert_eq!(a.peers[0].node_id.as_deref(), Some(b.node_id.as_str()));
    let auth_msg = out.into_iter().find(|(c, _)| c == "auth").expect("auth").1;
    b.on_message(1, 4.0, msg("auth", auth_msg), &mut Chain);
    assert!(b.peers[0].handshaked && b.peers[0].authenticated);
    assert_eq!(b.peers[0].pubkey.as_deref(), Some(a.identity.as_ref().unwrap().pubkey.as_str()));
    assert_eq!(a.node_id, auth::node_id_of(&a.identity.as_ref().unwrap().pubkey).unwrap());
}

#[test]
fn a_bad_auth_signature_is_refused() {
    for how in ["garbage", "other_key"] {
        let (mut a, mut b) = (node(7, 0x11), node(9, 0x22));
        let verack = hello(&mut a, &mut b);
        let sig = if how == "garbage" { "00".repeat(70) } else {
            let other = Identity::from_secret(&[5u8; 32]).unwrap();
            let me = a.identity.as_ref().unwrap();
            other.sign(&auth::digest("init", "testchain", "params", &"11".repeat(16), verack["nonce"].as_str().unwrap(), &me.pubkey, verack["pubkey"].as_str().unwrap()).unwrap())
        };
        let out = b.on_message(1, 4.0, msg("auth", json!({ "sig": sig })), &mut Chain);
        assert!(closed(&out), "{how}");
        assert!(!b.peers[0].handshaked);
    }
}

#[test]
fn a_responder_that_cannot_sign_is_refused_by_the_dialer() {
    let (mut a, mut b) = (node(7, 0x11), node(9, 0x22));
    let mut verack = hello(&mut a, &mut b);
    let other = Identity::from_secret(&[5u8; 32]).unwrap();
    verack["sig"] = json!(other.sign(&auth::digest("resp", "testchain", "params", &"11".repeat(16), verack["nonce"].as_str().unwrap(),
                                                    &a.identity.as_ref().unwrap().pubkey, verack["pubkey"].as_str().unwrap()).unwrap()));
    let out = a.on_message(1, 3.0, msg("verack", verack), &mut Chain);
    assert!(closed(&out) && !a.peers[0].handshaked);
}

#[test]
fn claiming_another_node_id_or_omitting_the_identity_is_refused() {
    let mut b = node(9, 0x22);
    let me = Identity::from_secret(&[7u8; 32]).unwrap();
    let victim = Identity::from_secret(&[3u8; 32]).unwrap();
    let base = |nid: &str, with_id: bool| {
        let mut v = json!({ "version": PROTOCOL_VERSION, "height": 0, "chain_id": "testchain", "params_hash": "params", "addr": "10.0.0.1:6001", "node_id": nid });
        if with_id { v["nonce"] = json!("11".repeat(16)); v["pubkey"] = json!(me.pubkey); }
        v
    };
    for (i, (nid, with_id)) in [(victim.node_id.clone(), true), (me.node_id.clone(), false)].into_iter().enumerate() {
        let id = i as u64 + 1;
        assert!(b.add_peer(id, "10.0.0.1", 7000 + id as u16, false, None, 1.0));
        let out = b.on_message(id, 2.0, msg("version", base(&nid, with_id)), &mut Chain);
        assert!(closed(&out));
    }
    // an old protocol version is refused before anything else
    assert!(b.add_peer(9, "10.0.0.5", 7009, false, None, 1.0));
    let out = sends(b.on_message(9, 2.0, msg("version", json!({ "version": 2, "chain_id": "testchain", "node_id": "x" })), &mut Chain));
    assert_eq!(out[0].1["reason"], "version too old");
}

#[test]
fn nothing_but_the_handshake_is_processed_before_auth() {
    let (mut a, mut b) = (node(7, 0x11), node(9, 0x22));
    hello(&mut a, &mut b);
    let out = sends(b.on_message(1, 4.0, msg("getpeers", json!({})), &mut Chain));
    assert!(out.is_empty() && !b.peers[0].handshaked && b.peers[0].score > 0);
}

#[test]
fn an_unsolicited_auth_or_verack_is_penalised() {
    let mut b = node(9, 0x22);
    assert!(b.add_peer(1, "10.0.0.1", 7001, false, None, 1.0));
    b.on_message(1, 2.0, msg("auth", json!({ "sig": "00" })), &mut Chain);
    assert!(b.peers[0].score > 0 && !b.peers[0].handshaked);
}
