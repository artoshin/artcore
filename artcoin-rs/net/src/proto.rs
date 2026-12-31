//! ArtCoin P2P, layer 2: the protocol engine (sans-I/O).
//!
//! `Net` is the behaviour of `artcoin.network.p2p.P2PNetwork` + the message handling of `PeerConnection._process_buf`
//! without sockets, threads or a clock: a driver feeds decoded messages (with the current time) and carries out the
//! returned [`Action`]s.  The chain is reached only through [`ChainPort`].  Differential vectors
//! (`tools/gen_proto_vectors.py`) run the real Python class against the same scripted chain and clock.
//!
//! Deliberate differences from CPython (not consensus): a payload field of the wrong type makes Python raise and answer
//! `reject {cmd, reason: <exception text>}`; here the reason is a fixed string. Floats in integer fields are an error.

use crate::addr::parse_addr;
use crate::wire::Message;
use artcoin_crypto::p2p as auth;
use artcoin_crypto::p2p::Identity;
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};

pub const PROTOCOL_VERSION: i64 = 3; // authenticated handshake (artcoin_crypto::p2p); v2 peers are refused
/// most inbound connections from one public host (Python `P2PNetwork.MAX_INBOUND_PER_IP`)
pub const MAX_INBOUND_PER_IP: usize = 3;

/// Loopback, RFC 1918, link-local and IPv6 unique-local addresses (Python `_is_local_ip`): not limited per host.
pub fn is_local_ip(ip: &str) -> bool {
    use std::net::IpAddr;
    match ip.parse::<IpAddr>() {
        Ok(IpAddr::V4(a)) => a.is_loopback() || a.is_link_local() || a.is_private(),
        Ok(IpAddr::V6(a)) => {
            if let Some(m) = a.to_ipv4_mapped() {
                return m.is_loopback() || m.is_link_local() || m.is_private();
            }
            let s = a.segments();
            a.is_loopback() || (s[0] & 0xfe00) == 0xfc00 || (s[0] & 0xffc0) == 0xfe80
        }
        Err(_) => false,
    }
}

/// A gossiped host that is local (Python `_is_local_host`): a private / loopback / link-local IP, an unspecified,
/// multicast or reserved one, or a localhost / .local name. Other host names are resolved when dialed.
pub fn is_local_host(host: &str) -> bool {
    use std::net::IpAddr;
    let h = host.trim_matches(|c| c == '[' || c == ']').to_ascii_lowercase();
    if h == "localhost" || h == "localhost.localdomain" || h.ends_with(".localhost") || h.ends_with(".local") {
        return true;
    }
    match h.parse::<IpAddr>() {
        Ok(IpAddr::V4(a)) => {
            is_local_ip(&h) || a.is_unspecified() || a.is_multicast() || a.is_broadcast() || a.octets()[0] >= 240
        }
        Ok(IpAddr::V6(a)) => is_local_ip(&h) || a.is_unspecified() || a.is_multicast(),
        Err(_) => false,
    }
}

/// One key per host (Python `_ip_key`): an IPv6 /48 is one customer, `::ffff:a.b.c.d` is the IPv4 address.
fn ip_key(ip: &str) -> String {
    use std::net::{IpAddr, Ipv6Addr};
    match ip.parse::<IpAddr>() {
        Ok(IpAddr::V6(a)) => match a.to_ipv4_mapped() {
            Some(m) => m.to_string(),
            None => {
                let s = a.segments();
                Ipv6Addr::new(s[0], s[1], s[2], 0, 0, 0, 0, 0).to_string()
            }
        },
        _ => ip.to_string(),
    }
}
pub const MAX_KNOWN_PEERS: usize = 1000;
pub const BAN_THRESHOLD: u32 = 100;
pub const BAN_DURATION: f64 = 24.0 * 3600.0;
pub const MSG_LIMIT: u32 = 1000;
pub const ATTEST_NEW: &str = "Attestation accepted";

pub type PeerId = u64;

/// What the engine asks the driver to do.
#[derive(Debug, Clone, PartialEq)]
pub enum Action {
    Send { peer: PeerId, command: String, payload: Value },
    /// close the socket of this peer
    Close { peer: PeerId },
}

/// The chain as the P2P layer sees it (`Blockchain` in Python).  `None` from a fallible call = the call crashed.
/// `p2p._forged_attestation` (`low` = the message in lower case): a bad signature or key, which no honest node relays. "Attestation
/// does not match the block at that height" only means the peer is on another branch: penalising it made a node ban its honest
/// peers for a day during an ordinary short fork (Python was corrected on 6 December, this engine only after release77).
fn forged(low: &str) -> bool {
    low.contains("signature") || low.starts_with("invalid public key") || low.starts_with("public key does not match")
}

pub trait ChainPort {
    /// the network we are on (genesis hash prefix + main/test): both ends of a link must agree
    fn chain_id(&self) -> String;
    /// hash of the consensus parameters; empty = not announced / not checked
    fn params_hash(&self) -> String {
        String::new()
    }
    fn len(&self) -> usize;
    fn hash_at(&self, i: usize) -> String;
    fn dict_at(&self, i: usize) -> Value;
    fn is_side_block(&self, hash: &str) -> bool;
    /// `Block.from_dict`: (index, hash), `None` if malformed
    fn parse_block(&self, v: &Value) -> Option<(i64, String)>;
    fn submit_block(&mut self, raw: &Value) -> Option<(bool, String)>;
    fn pending_tx_by_hash(&self, hash: &str) -> Option<Value>;
    fn parse_tx(&self, v: &Value) -> bool;
    fn add_transaction(&mut self, raw: &Value) -> Option<(bool, String)>;
    fn add_attestation(&mut self, raw: &Value) -> Option<(bool, String)>;
    /// at most the first 300 attestations
    fn attestation_pool(&self) -> Vec<Value>;
}

#[derive(Debug, Clone)]
pub struct Peer {
    pub id: PeerId,
    pub ip: String,
    pub port: u16,
    pub outbound: bool,
    pub listen_addr: Option<String>,
    pub node_id: Option<String>,
    pub version: i64,
    pub handshaked: bool,
    /// the peer proved it holds the key behind its node id (`auth`)
    pub authenticated: bool,
    pub pubkey: Option<String>,
    my_nonce: Option<String>,
    their_nonce: Option<String>,
    their_pub: Option<String>,
    pub connected: bool,
    /// in `Net::peers` (a banned / dropped peer is closed and unlisted but its object lives on, as in Python)
    pub listed: bool,
    pub score: u32,
    pub msg_count: u32,
    pub msg_window: f64,
    pub expected_blocks: i64,
    pub sync_until: Option<i64>,
    pub fork_req: f64,
    /// fork-search look-back, doubled per unconnectable orphan (30 -> 480), reset on an accepted block
    pub fork_back: i64,
}

/// `P2PNetwork.FORK_LOOKBACK` / `FORK_LOOKBACK_MAX`
pub const FORK_LOOKBACK: i64 = 30;
pub const FORK_LOOKBACK_MAX: i64 = 480;

pub struct Net {
    pub node_id: String,
    pub testnet: bool,
    pub max_peers: usize,
    pub peers: Vec<Peer>, // insertion order = Python dict order
    pub known_peers: BTreeSet<String>,
    pub seeds: BTreeSet<String>,
    pub self_addrs: BTreeSet<String>,
    /// Address we dialed -> the authenticated node that answered there (a seed's name and its IP address are one node).
    pub addr_node: BTreeMap<String, String>,
    pub banned: BTreeMap<String, f64>,
    /// Peer authentication. ALWAYS true in a node. The conformance vectors (replayed against the Python oracle) turn it off so that they
    /// keep exercising the message handling with scripted peers that have no keys; the authentication itself is tested separately.
    pub require_auth: bool,
    pub identity: Option<Identity>,
    nonce_fn: Box<dyn FnMut() -> [u8; 16] + Send>,
    rng: u64,
}

type Handler = Result<(), ()>;

fn truthy_str(v: &Value) -> Option<&str> {
    v.as_str().filter(|s| !s.is_empty())
}
/// A Python int (JSON integer or bool).
fn py_int(v: &Value) -> Result<i64, ()> {
    match v {
        Value::Bool(b) => Ok(*b as i64),
        Value::Number(n) => n.as_i64().ok_or(()),
        _ => Err(()),
    }
}
/// Python slice bounds for `seq[start:stop]` on a sequence of `len`.
fn slice_bounds(len: usize, start: i64, stop: i64) -> (usize, usize) {
    let n = len as i64;
    let norm = |i: i64| if i < 0 { (i + n).max(0) } else { i.min(n) };
    let (a, b) = (norm(start), norm(stop));
    if a >= b {
        (0, 0)
    } else {
        (a as usize, b as usize)
    }
}

impl Net {
    pub fn new(node_id: &str, testnet: bool, max_peers: usize, seed: u64) -> Net {
        let mut s = seed | 1;
        Net {
            node_id: node_id.to_string(),
            testnet,
            max_peers,
            peers: Vec::new(),
            known_peers: BTreeSet::new(),
            seeds: BTreeSet::new(),
            self_addrs: BTreeSet::new(),
            addr_node: BTreeMap::new(),
            banned: BTreeMap::new(),
            require_auth: true,
            identity: None,
            nonce_fn: Box::new(move || {
                // placeholder (xorshift from the seed): a node installs an OS-random source with `set_nonce_source`
                s = s.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                let mut n = [0u8; 16];
                n[..8].copy_from_slice(&s.to_le_bytes());
                n[8..].copy_from_slice(&s.rotate_left(29).to_le_bytes());
                n
            }),
            rng: seed | 1,
        }
    }

    /// The node's identity key: its node id becomes `node_id`.
    pub fn set_identity(&mut self, id: Identity) {
        self.node_id = id.node_id.clone();
        self.identity = Some(id);
    }

    /// Where handshake nonces come from (a node installs OS randomness).
    pub fn set_nonce_source(&mut self, f: Box<dyn FnMut() -> [u8; 16] + Send>) {
        self.nonce_fn = f;
    }

    /// An outbound link starts with `version`: returns the (nonce, pubkey) it must carry and remembers the nonce.
    pub fn begin_outbound(&mut self, id: PeerId) -> Option<(String, String)> {
        let i = self.idx(id)?;
        let nonce = hex::encode((self.nonce_fn)());
        self.peers[i].my_nonce = Some(nonce.clone());
        Some((nonce, self.identity.as_ref().map(|x| x.pubkey.clone()).unwrap_or_default()))
    }

    fn idx(&self, id: PeerId) -> Option<usize> {
        self.peers.iter().position(|p| p.id == id)
    }
    pub fn peer(&self, id: PeerId) -> Option<&Peer> {
        self.peers.iter().find(|p| p.id == id)
    }
    /// the peers `P2PNetwork.peers` holds
    pub fn listed(&self) -> impl Iterator<Item = &Peer> {
        self.peers.iter().filter(|p| p.listed)
    }

    pub fn is_banned(&mut self, ip: &str, now: f64) -> bool {
        match self.banned.get(ip) {
            None => false,
            Some(&until) if now >= until => {
                self.banned.remove(ip);
                false
            }
            Some(_) => true,
        }
    }

    /// `_add_peer`: `false` = refused (banned address, or the peer table is full) and the driver closes the socket.
    pub fn add_peer(&mut self, id: PeerId, ip: &str, port: u16, outbound: bool, listen: Option<String>, now: f64) -> bool {
        if self.is_banned(ip, now) || self.listed().count() >= self.max_peers {
            return false;
        }
        if !outbound {
            // eclipse resistance (Python `_add_peer`): inbound sockets never take the last outbound slots, and one public host
            // (an IPv6 /48 counts as one) holds at most MAX_INBOUND_PER_IP inbound connections
            let inbound: Vec<&Peer> = self.listed().filter(|p| !p.outbound).collect();
            let reserved = 8.min(self.max_peers / 4);
            if inbound.len() >= self.max_peers.saturating_sub(reserved) {
                return false;
            }
            if !is_local_ip(ip) {
                let key = ip_key(ip);
                if inbound.iter().filter(|p| ip_key(&p.ip) == key).count() >= MAX_INBOUND_PER_IP {
                    return false;
                }
            }
        }
        if let Some(l) = &listen {
            self.known_peers.insert(l.clone());
        }
        self.peers.push(Peer {
            id, ip: ip.to_string(), port, outbound, listen_addr: listen, node_id: None, version: 0,
            handshaked: false, authenticated: false, pubkey: None, my_nonce: None, their_nonce: None, their_pub: None, connected: true, listed: true, score: 0, msg_count: 0, msg_window: now,
            expected_blocks: 0, sync_until: None, fork_req: 0.0, fork_back: FORK_LOOKBACK,
        });
        true
    }

    /// The socket closed (`_on_disconnect`).
    pub fn disconnect(&mut self, id: PeerId) {
        if let Some(i) = self.idx(id) {
            self.peers[i].connected = false;
            self.peers[i].listed = false;
        }
    }
    /// The driver dropped its last reference: forget the object.
    pub fn forget(&mut self, id: PeerId) {
        self.peers.retain(|p| p.id != id);
    }

    fn send(&self, out: &mut Vec<Action>, i: usize, command: &str, payload: Value) {
        if self.peers[i].connected {
            out.push(Action::Send { peer: self.peers[i].id, command: command.to_string(), payload });
        }
    }
    fn broadcast_except(&self, out: &mut Vec<Action>, except: usize, command: &str, payload: &Value) {
        for i in 0..self.peers.len() {
            if self.peers[i].listed && self.peers[i].handshaked && i != except {
                self.send(out, i, command, payload.clone());
            }
        }
    }
    /// A message of our own (a block we mined, a transaction we created) to every handshaked peer.
    pub fn broadcast(&self, command: &str, payload: &Value) -> Vec<Action> {
        let mut out = Vec::new();
        for i in 0..self.peers.len() {
            if self.peers[i].listed && self.peers[i].handshaked {
                self.send(&mut out, i, command, payload.clone());
            }
        }
        out
    }

    fn drop_peer(&mut self, out: &mut Vec<Action>, i: usize) {
        if self.peers[i].connected {
            out.push(Action::Close { peer: self.peers[i].id });
        }
        self.peers[i].connected = false;
        self.peers[i].listed = false;
    }
    fn penalize(&mut self, out: &mut Vec<Action>, i: usize, points: u32, now: f64) {
        self.peers[i].score += points;
        if self.peers[i].score >= BAN_THRESHOLD {
            let ip = self.peers[i].ip.clone();
            self.banned.insert(ip, now + BAN_DURATION);
            self.drop_peer(out, i);
        }
    }

    /// One message from `from` (`PeerConnection._process_buf` + `_on_message`).
    pub fn on_message(&mut self, from: PeerId, now: f64, msg: Message, chain: &mut dyn ChainPort) -> Vec<Action> {
        let mut out = Vec::new();
        let Some(i) = self.idx(from) else { return out };
        // flood limit: solicited blocks are free, everything else counts 1000 / 60 s
        if msg.command == "block" && self.peers[i].expected_blocks > 0 {
            self.peers[i].expected_blocks -= 1;
        } else {
            let p = &mut self.peers[i];
            if now - p.msg_window > 60.0 {
                p.msg_count = 0;
                p.msg_window = now;
            }
            p.msg_count += 1;
            if p.msg_count > MSG_LIMIT {
                self.drop_peer(&mut out, i);
                return out;
            }
        }
        // nothing but version / verack / ping / reject is processed for a connection that has not identified itself
        // (Python `PRE_HANDSHAKE`): an anonymous socket cannot feed us blocks, transactions or inventory
        if !self.peers[i].handshaked && !matches!(msg.command.as_str(), "version" | "verack" | "auth" | "ping" | "reject") {
            self.penalize(&mut out, i, 5, now);
            return out;
        }
        let data = &msg.payload;
        let res = match msg.command.as_str() {
            "version" => self.on_version(&mut out, i, data, now, chain),
            "verack" => self.on_verack(&mut out, i, data, now, chain),
            "auth" => self.on_auth(&mut out, i, data, now, chain),
            "getblocks" => self.on_getblocks(&mut out, i, data, chain),
            "inv" => self.on_inv(&mut out, i, data, chain),
            "getdata" => self.on_getdata(&mut out, i, data, chain),
            "block" => self.on_block(&mut out, i, data, now, chain),
            "tx" => self.on_tx(&mut out, i, data, now, chain),
            "attest" => self.on_attest(&mut out, i, data, now, chain),
            "ping" => self.get(data).map(|d| {
                let nonce = d.get("nonce").cloned().unwrap_or(json!(0));
                self.send(&mut out, i, "pong", json!({ "nonce": nonce }));
            }),
            "getpeers" => {
                self.on_getpeers(&mut out, i);
                Ok(())
            }
            "peers" => {
                let src_local = is_local_ip(&self.peers[i].ip);
                self.on_peers(data, src_local)
            }
            _ => Ok(()), // pong and unknown commands are ignored
        };
        if res.is_err() {
            self.send(&mut out, i, "reject", json!({ "cmd": msg.command, "reason": "handler error" }));
        }
        out
    }

    /// `data.get(...)` needs an object
    fn get<'a>(&self, data: &'a Value) -> Result<&'a Map<String, Value>, ()> {
        data.as_object().ok_or(())
    }

    fn attestation_pool_to(&self, out: &mut Vec<Action>, i: usize, chain: &dyn ChainPort) {
        for tx in chain.attestation_pool() {
            self.send(out, i, "attest", json!({ "tx": tx }));
        }
    }

    fn on_version(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, now: f64, chain: &mut dyn ChainPort) -> Handler {
        let d = self.get(data)?;
        let their = match d.get("version") {
            None => 0,
            Some(v) => py_int(v)?,
        };
        if their < PROTOCOL_VERSION {
            self.send(out, i, "reject", json!({ "reason": "version too old" }));
            return Ok(());
        }
        if !self.same_chain(out, i, d, chain) {
            return Ok(());
        }
        if !self.require_auth {
            // conformance-vector mode (see `require_auth`)
            self.peers[i].version = their;
            self.peers[i].node_id = d.get("node_id").and_then(|v| v.as_str()).map(str::to_string);
            let adv = d.get("addr").cloned().unwrap_or(Value::Null);
            if !self.identify(out, i, &adv) || !self.dedupe(out, i) {
                return Ok(());
            }
            let ack = json!({
                "version": PROTOCOL_VERSION, "height": chain.len() as i64 - 1, "chain_id": chain.chain_id(), "params_hash": chain.params_hash(), "testnet": self.testnet,
                "user_agent": "ArtCoin/3.0", "node_id": self.node_id,
            });
            self.send(out, i, "verack", ack);
            self.attestation_pool_to(out, i, chain);
            self.peers[i].handshaked = true;
            return Ok(());
        }
        let nonce_i = d.get("nonce").and_then(Value::as_str).unwrap_or("");
        let pub_i = d.get("pubkey").and_then(Value::as_str).unwrap_or("");
        if !(auth::valid_nonce(nonce_i) && auth::valid_pubkey(pub_i) && d.get("node_id").and_then(Value::as_str) == auth::node_id_of(pub_i).as_deref()) {
            self.send(out, i, "reject", json!({ "reason": "bad identity" }));
            self.drop_peer(out, i);
            return Ok(());
        }
        if self.peers[i].their_nonce.is_some() {
            // a second `version` on one connection
            self.penalize(out, i, 20, now);
            return Ok(());
        }
        let Some(ident) = self.identity.as_ref() else {
            self.drop_peer(out, i); // a node without an identity cannot sign: it must not take part
            return Ok(());
        };
        let my_pub = ident.pubkey.clone();
        self.peers[i].version = their;
        self.peers[i].node_id = d.get("node_id").and_then(Value::as_str).map(str::to_string);
        self.peers[i].their_nonce = Some(nonce_i.to_string());
        self.peers[i].their_pub = Some(pub_i.to_string());
        let adv = d.get("addr").cloned().unwrap_or(Value::Null);
        if !self.identify(out, i, &adv) {
            return Ok(());
        }
        let nonce_r = hex::encode((self.nonce_fn)());
        self.peers[i].my_nonce = Some(nonce_r.clone());
        let (cid, ph) = (chain.chain_id(), chain.params_hash());
        let Some(dig) = auth::digest("resp", &cid, &ph, nonce_i, &nonce_r, pub_i, &my_pub) else {
            self.drop_peer(out, i);
            return Ok(());
        };
        let sig = self.identity.as_ref().map(|x| x.sign(&dig)).unwrap_or_default();
        let ack = json!({
            "version": PROTOCOL_VERSION, "height": chain.len() as i64 - 1, "chain_id": cid, "params_hash": ph, "testnet": self.testnet,
            "user_agent": "ArtCoin/3.0", "node_id": self.node_id, "nonce": nonce_r, "pubkey": my_pub, "sig": sig,
        });
        self.send(out, i, "verack", ack);
        // this side is `handshaked` only after the dialer proved its identity with `auth` (see on_auth)
        Ok(())
    }

    /// Responder side, last step: the initiator signs the same handshake (role "init").
    fn on_auth(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, now: f64, chain: &mut dyn ChainPort) -> Handler {
        let d = self.get(data)?;
        let ok_state = !self.peers[i].authenticated && !self.peers[i].outbound && self.peers[i].my_nonce.is_some() && self.peers[i].their_pub.is_some();
        if !self.require_auth || !ok_state {
            self.penalize(out, i, 20, now);
            return Ok(());
        }
        let Some(my_pub) = self.identity.as_ref().map(|x| x.pubkey.clone()) else {
            self.drop_peer(out, i);
            return Ok(());
        };
        let (their_pub, ni, nr) = (self.peers[i].their_pub.clone().unwrap(), self.peers[i].their_nonce.clone().unwrap_or_default(), self.peers[i].my_nonce.clone().unwrap());
        let good = auth::digest("init", &chain.chain_id(), &chain.params_hash(), &ni, &nr, &their_pub, &my_pub)
            .map_or(false, |dig| auth::verify(&their_pub, &dig, d.get("sig").and_then(Value::as_str).unwrap_or("")));
        if !good {
            self.send(out, i, "reject", json!({ "reason": "bad authentication" }));
            self.drop_peer(out, i);
            return Ok(());
        }
        self.peers[i].pubkey = Some(their_pub);
        self.peers[i].authenticated = true;
        if !self.dedupe(out, i) {
            return Ok(());
        }
        self.peers[i].handshaked = true;
        self.attestation_pool_to(out, i, chain);
        Ok(())
    }

    /// A peer on another chain (an older network's database, mainnet vs testnet, or software that sends no `chain_id`) is told
    /// so and dropped at the handshake.
    fn same_chain(&mut self, out: &mut Vec<Action>, i: usize, d: &Map<String, Value>, chain: &dyn ChainPort) -> bool {
        let mine = chain.params_hash();
        // a peer whose consensus parameters differ (LAUNCH_TIMESTAMP, activation heights, ...) would fork from us silently
        let same_params = mine.is_empty() || d.get("params_hash").and_then(Value::as_str) == Some(mine.as_str());
        if same_params && d.get("chain_id").and_then(Value::as_str) == Some(chain.chain_id().as_str()) {
            return true;
        }
        self.send(out, i, "reject", json!({ "reason": "wrong chain" }));
        self.drop_peer(out, i);
        false
    }

    fn on_verack(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, now: f64, chain: &mut dyn ChainPort) -> Handler {
        let d = self.get(data)?;
        if !self.same_chain(out, i, d, chain) {
            return Ok(());
        }
        if !self.require_auth {
            // conformance-vector mode (see `require_auth`)
            if let Some(nid) = d.get("node_id").and_then(truthy_str) {
                if self.peers[i].node_id.as_deref().map_or(true, str::is_empty) {
                    self.peers[i].node_id = Some(nid.to_string());
                    if !self.identify(out, i, &Value::Null) || !self.dedupe(out, i) {
                        return Ok(());
                    }
                }
            }
            self.peers[i].handshaked = true;
            return self.after_verack(out, i, d, chain);
        }
        if !self.peers[i].outbound || self.peers[i].my_nonce.is_none() || self.peers[i].authenticated {
            // only the side that sent `version` takes a verack
            self.penalize(out, i, 20, now);
            return Ok(());
        }
        let nonce_r = d.get("nonce").and_then(Value::as_str).unwrap_or("");
        let pub_r = d.get("pubkey").and_then(Value::as_str).unwrap_or("");
        if !(auth::valid_nonce(nonce_r) && auth::valid_pubkey(pub_r) && d.get("node_id").and_then(Value::as_str) == auth::node_id_of(pub_r).as_deref()) {
            self.send(out, i, "reject", json!({ "reason": "bad identity" }));
            self.drop_peer(out, i);
            return Ok(());
        }
        let Some(my_pub) = self.identity.as_ref().map(|x| x.pubkey.clone()) else {
            self.drop_peer(out, i);
            return Ok(());
        };
        let (cid, ph) = (chain.chain_id(), chain.params_hash());
        let my_nonce = self.peers[i].my_nonce.clone().unwrap();
        let good = auth::digest("resp", &cid, &ph, &my_nonce, nonce_r, &my_pub, pub_r)
            .map_or(false, |dig| auth::verify(pub_r, &dig, d.get("sig").and_then(Value::as_str).unwrap_or("")));
        if !good {
            self.send(out, i, "reject", json!({ "reason": "bad authentication" }));
            self.drop_peer(out, i);
            return Ok(());
        }
        self.peers[i].node_id = d.get("node_id").and_then(Value::as_str).map(str::to_string);
        self.peers[i].pubkey = Some(pub_r.to_string());
        self.peers[i].authenticated = true;
        if !self.identify(out, i, &Value::Null) {
            return Ok(());
        }
        let sig = match auth::digest("init", &cid, &ph, &my_nonce, nonce_r, &my_pub, pub_r) {
            Some(dig) => self.identity.as_ref().map(|x| x.sign(&dig)).unwrap_or_default(),
            None => String::new(),
        };
        self.send(out, i, "auth", json!({ "sig": sig }));
        if !self.dedupe(out, i) {
            return Ok(());
        }
        self.peers[i].handshaked = true;
        self.after_verack(out, i, d, chain)
    }

    fn after_verack(&mut self, out: &mut Vec<Action>, i: usize, d: &Map<String, Value>, chain: &mut dyn ChainPort) -> Handler {
        let their = match d.get("height") {
            None => 0,
            Some(v) => py_int(v)?,
        };
        let ours = chain.len() as i64 - 1;
        if their > ours {
            self.send(out, i, "getblocks", json!({ "from_height": ours, "limit": 500 }));
        }
        self.send(out, i, "getpeers", json!({}));
        self.attestation_pool_to(out, i, chain);
        Ok(())
    }

    /// The addresses that need no dial now: those of our links, and the other addresses of the same nodes (Python
    /// `_connected_listen_addrs`).
    pub fn linked_addrs(&self) -> BTreeSet<String> {
        let ids: BTreeSet<&str> = self
            .peers
            .iter()
            .filter(|p| p.listed && p.connected && (p.authenticated || !self.require_auth))
            .filter_map(|p| p.node_id.as_deref())
            .collect();
        let own = self.peers.iter().filter(|p| p.listed && p.connected).filter_map(|p| p.listen_addr.clone());
        own.chain(self.addr_node.iter().filter(|(_, n)| ids.contains(n.as_str())).map(|(a, _)| a.clone())).collect()
    }

    /// `_identify`: false = the connection was dropped (ourselves, or a second link to the same node).
    fn identify(&mut self, out: &mut Vec<Action>, i: usize, advertised: &Value) -> bool {
        let nid = self.peers[i].node_id.clone().filter(|s| !s.is_empty());
        if nid.as_deref() == Some(self.node_id.as_str()) && nid.is_some() {
            let pa = advertised.as_str().and_then(parse_addr);
            let mut keys: BTreeSet<String> = BTreeSet::new();
            if let Some(l) = &self.peers[i].listen_addr {
                keys.insert(l.clone());
            }
            if let Some((_, port)) = pa {
                keys.insert(format!("{}:{}", self.peers[i].ip, port));
            }
            for k in &keys {
                self.self_addrs.insert(k.clone());
                self.known_peers.remove(k);
                self.seeds.remove(k);
            }
            let twins: Vec<usize> = (0..self.peers.len())
                .filter(|&j| self.peers[j].listed && self.peers[j].listen_addr.as_ref().map_or(false, |l| keys.contains(l)))
                .collect();
            for j in twins {
                self.drop_peer(out, j);
            }
            self.drop_peer(out, i);
            return false;
        }
        if !self.peers[i].outbound {
            if let Some(adv) = advertised.as_str().filter(|s| !s.is_empty()) {
                if let Some((_, port)) = parse_addr(adv) {
                    let la = format!("{}:{}", self.peers[i].ip, port);
                    self.peers[i].listen_addr = Some(la.clone());
                    if self.known_peers.len() < MAX_KNOWN_PEERS {
                        self.known_peers.insert(la);
                    }
                }
            }
        }
        true
    }

    /// Two links to the same (authenticated) node: both ends keep the link initiated by the node with the smaller id. Only AUTHENTICATED
    /// peers count (a peer that merely claims a node id cannot knock out the real one); in conformance-vector mode every peer counts.
    /// False = `i` was the loser and has been dropped.
    fn dedupe(&mut self, out: &mut Vec<Action>, i: usize) -> bool {
        let Some(nid) = self.peers[i].node_id.clone().filter(|s| !s.is_empty()) else { return true };
        if self.peers[i].outbound {
            if let Some(a) = self.peers[i].listen_addr.clone() {
                let (known, seeds) = (&self.known_peers, &self.seeds);
                self.addr_node.retain(|k, _| known.contains(k) || seeds.contains(k)); // bounded by the address table
                self.addr_node.insert(a, nid.clone());
            }
        }
        let twin = (0..self.peers.len()).find(|&j| {
            j != i && self.peers[j].listed && self.peers[j].connected && (self.peers[j].authenticated || !self.require_auth) && self.peers[j].node_id.as_deref() == Some(nid.as_str())
        });
        if let Some(t) = twin {
            // both ends keep the link initiated by the node with the smaller id
            let initiator = |p: &Peer, me: &str| if p.outbound { me.to_string() } else { nid.clone() };
            let loser = if initiator(&self.peers[i], &self.node_id) > initiator(&self.peers[t], &self.node_id) { i } else { t };
            self.drop_peer(out, loser);
            return loser != i;
        }
        true
    }

    fn on_getblocks(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, chain: &mut dyn ChainPort) -> Handler {
        let d = self.get(data)?;
        let from = match d.get("from_height") {
            None => 0,
            Some(v) => py_int(v)?,
        };
        let limit = match d.get("limit") {
            None => 500,
            Some(v) => py_int(v)?.min(500),
        };
        let (a, b) = slice_bounds(chain.len(), from, from.checked_add(limit).ok_or(())?);
        let items: Vec<Value> =
            (a..b).map(|k| json!({ "type": "block", "hash": chain.hash_at(k), "height": k as i64 })).collect();
        self.send(out, i, "inv", json!({ "items": items }));
        Ok(())
    }

    fn on_inv(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, chain: &mut dyn ChainPort) -> Handler {
        let d = self.get(data)?;
        let items: Vec<Value> = match d.get("items") {
            None => vec![],
            Some(Value::Array(a)) => a.clone(),
            // (Python iterates whatever it is given: the characters of a string / the keys of an object are not entries, so nothing is
            // requested; a number or null is not iterable = handler error)
            Some(Value::String(_)) | Some(Value::Object(_)) => vec![],
            Some(_) => return Err(()),
        };
        let n = chain.len() as i64;
        let mut needed: Vec<Value> = Vec::new();
        for item in &items {
            // Python `_on_inv`: anything that is not a {"type": "block", "height": <int>} entry is skipped, and so is a height that
            // is negative or more than 600 blocks beyond our tip (a lying peer cannot make us expect blocks from the far future)
            let it = match item.as_object() {
                Some(o) => o,
                None => continue,
            };
            if it.get("type").and_then(Value::as_str) != Some("block") {
                continue;
            }
            let h: i64 = match it.get("height") {
                Some(Value::Number(x)) if x.is_i64() => x.as_i64().unwrap(),
                Some(Value::Bool(b)) => *b as i64, // (a Python bool is an int)
                _ => continue,                      // floats, strings, missing, or beyond i64 (= beyond tip + 600 anyway)
            };
            if h < 0 || h > n + 600 {
                continue;
            }
            {
                if h >= n {
                    needed.push(item.clone());
                    continue;
                }
                // chain.chain[h] with Python's negative indexing; IndexError below -len
                let pos = if h < 0 { h + n } else { h };
                if pos < 0 {
                    return Err(());
                }
                if let Some(hv) = it.get("hash") {
                    let falsy = matches!(hv, Value::Null | Value::Bool(false)) || hv.as_str() == Some("");
                    if !falsy {
                        let hs = hv.as_str().ok_or(())?;
                        if chain.hash_at(pos as usize) != hs && !chain.is_side_block(hs) {
                            needed.push(item.clone());
                        }
                    }
                }
            }
        }
        if !needed.is_empty() {
            needed.truncate(500);
            let heights: Vec<i64> = needed.iter().map(|v| py_int(&v["height"]).unwrap_or(0)).collect();
            let p = &mut self.peers[i];
            p.expected_blocks = (p.expected_blocks + needed.len() as i64).min(1000);
            p.sync_until = heights.into_iter().max();
            for chunk in needed.chunks(50) {
                self.send(out, i, "getdata", json!({ "items": chunk }));
            }
        }
        Ok(())
    }

    fn on_getdata(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, chain: &mut dyn ChainPort) -> Handler {
        let d = self.get(data)?;
        let items: Vec<Value> = match d.get("items") {
            None => vec![],
            Some(Value::Array(a)) => a.iter().take(50).cloned().collect(),
            Some(Value::String(s)) if s.is_empty() => vec![],
            Some(_) => return Err(()),
        };
        for item in &items {
            let it = item.as_object().ok_or(())?;
            match it.get("type").ok_or(())?.as_str() {
                Some("block") => {
                    let h = match it.get("height") {
                        None => -1,
                        Some(v) => py_int(v)?,
                    };
                    if 0 <= h && (h as usize) < chain.len() {
                        self.send(out, i, "block", json!({ "block": chain.dict_at(h as usize) }));
                    }
                }
                Some("tx") => {
                    let hv = it.get("hash").cloned().unwrap_or(json!(""));
                    if let Some(h) = hv.as_str() {
                        if let Some(tx) = chain.pending_tx_by_hash(h) {
                            self.send(out, i, "tx", json!({ "tx": tx }));
                        }
                    }
                }
                _ => {}
            }
        }
        Ok(())
    }

    fn on_block(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, now: f64, chain: &mut dyn ChainPort) -> Handler {
        let parsed = data.as_object().and_then(|d| d.get("block")).and_then(|b| chain.parse_block(b));
        let Some((index, hash)) = parsed else {
            self.penalize(out, i, 20, now);
            return Ok(());
        };
        let n = chain.len() as i64;
        if 0 <= index && index < n && chain.hash_at(index as usize) == hash {
            return Ok(()); // already have this exact block
        }
        let solicited = self.peers[i].sync_until.is_some();
        let Some((ok, msg)) = chain.submit_block(&data["block"]) else {
            self.penalize(out, i, 20, now);
            return Ok(());
        };
        let height = chain.len() as i64 - 1;
        if ok {
            self.peers[i].fork_back = FORK_LOOKBACK;
            if !solicited {
                self.broadcast_except(out, i, "block", data);
            }
            if solicited && height >= self.peers[i].sync_until.unwrap_or(i64::MAX) {
                self.peers[i].sync_until = None;
                self.send(out, i, "getblocks", json!({ "from_height": height, "limit": 500 }));
            }
        } else if msg == "Orphan block" {
            if solicited && index >= self.peers[i].sync_until.unwrap_or(i64::MAX) {
                self.peers[i].sync_until = None;
            }
            if self.peers[i].sync_until.is_none() && now - self.peers[i].fork_req > 5.0 {
                self.peers[i].fork_req = now;
                let back = self.peers[i].fork_back;
                self.peers[i].fork_back = (back * 2).min(FORK_LOOKBACK_MAX);
                self.send(out, i, "getblocks", json!({ "from_height": (height - back).max(0), "limit": 500 }));
            }
        } else {
            self.penalize(out, i, 10, now);
        }
        Ok(())
    }

    fn on_tx(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, now: f64, chain: &mut dyn ChainPort) -> Handler {
        let raw = data.as_object().and_then(|d| d.get("tx")).filter(|t| chain.parse_tx(t));
        let Some(raw) = raw else {
            self.penalize(out, i, 10, now);
            return Ok(());
        };
        let Some((ok, msg)) = chain.add_transaction(raw) else {
            self.penalize(out, i, 10, now);
            return Ok(());
        };
        let low = msg.to_lowercase();
        if ok {
            self.broadcast_except(out, i, "tx", data);
        } else if forged(&low) {
            self.penalize(out, i, 15, now);
        }
        Ok(())
    }

    fn on_attest(&mut self, out: &mut Vec<Action>, i: usize, data: &Value, now: f64, chain: &mut dyn ChainPort) -> Handler {
        let raw = data.as_object().and_then(|d| d.get("tx")).filter(|t| chain.parse_tx(t));
        let Some(raw) = raw else {
            self.penalize(out, i, 10, now);
            return Ok(());
        };
        let Some((ok, msg)) = chain.add_attestation(raw) else {
            self.penalize(out, i, 10, now);
            return Ok(());
        };
        let low = msg.to_lowercase();
        if ok && msg == ATTEST_NEW {
            self.broadcast_except(out, i, "attest", data);
        } else if !ok && forged(&low) {
            self.penalize(out, i, 15, now);
        }
        Ok(())
    }

    fn next_rand(&mut self) -> u64 {
        // xorshift64*: only used to pick which addresses to share
        let mut x = self.rng;
        x ^= x >> 12;
        x ^= x << 25;
        x ^= x >> 27;
        self.rng = x;
        x.wrapping_mul(0x2545F4914F6CDD1D)
    }

    fn on_getpeers(&mut self, out: &mut Vec<Action>, i: usize) {
        let mine = self.peers[i].listen_addr.clone();
        let mut known: Vec<String> = self
            .known_peers
            .iter()
            .filter(|a| Some(*a) != mine.as_ref() && !self.self_addrs.contains(*a))
            .cloned()
            .collect();
        for k in (1..known.len()).rev() {
            let j = (self.next_rand() % (k as u64 + 1)) as usize;
            known.swap(k, j);
        }
        known.truncate(100);
        self.send(out, i, "peers", json!({ "peers": known }));
    }

    /// A public peer may not hand us private / loopback addresses (Python `_on_peers`, release66): they are never its
    /// neighbours and each counted as its own netgroup, so a table full of fake 10.x addresses could be planted and dialed.
    fn on_peers(&mut self, data: &Value, src_local: bool) -> Handler {
        let d = self.get(data)?;
        let list: Vec<Value> = match d.get("peers") {
            None | Some(Value::Null) | Some(Value::Bool(false)) => vec![],
            Some(Value::Array(a)) => a.iter().take(100).cloned().collect(),
            Some(Value::String(_)) => vec![], // iterating characters: none is an address
            Some(Value::Object(o)) if o.is_empty() => vec![],
            Some(Value::Number(n)) if n.as_i64() == Some(0) => vec![],
            Some(_) => return Err(()),
        };
        for a in list {
            if let Some(s) = a.as_str() {
                let host = parse_addr(s).map(|(h, _)| h.to_string());
                if host.is_some()
                    && (src_local || !is_local_host(host.as_deref().unwrap_or("")))
                    && !self.self_addrs.contains(s)
                    && self.known_peers.len() < MAX_KNOWN_PEERS
                {
                    self.known_peers.insert(s.to_string());
                }
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod gossip_filter_tests {
    use super::is_local_host;

    #[test]
    fn local_hosts_match_python_is_local_host() {
        for h in ["10.0.0.5", "192.168.1.9", "172.16.3.1", "127.0.0.1", "::1", "[::1]", "fd00::1", "fe80::1",
                  "169.254.1.1", "0.0.0.0", "224.0.0.1", "250.1.2.3", "255.255.255.255", "localhost", "box.local",
                  "::ffff:10.0.0.1"] {
            assert!(is_local_host(h), "{h} must be local");
        }
        for h in ["198.51.100.4", "8.8.8.8", "2001:db8::1", "seed1.artcoin.network", "149.28.21.138"] {
            assert!(!is_local_host(h), "{h} must not be local");
        }
    }
}
