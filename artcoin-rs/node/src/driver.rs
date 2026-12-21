//! TCP driver: sockets and threads around `artcoin_net::proto::Net`.
//! One reader thread per connection feeds a `FrameBuffer`; every decoded message goes through the engine under one lock
//! and the returned `Action`s are executed (write a frame / close the socket).
use crate::adapter::RustChain;
use artcoin_net::proto::{Action, Net, PeerId};
use artcoin_net::wire::{encode_message, FrameBuffer};
use serde_json::json;
use std::collections::{BTreeSet, HashMap};
use std::io::{Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream, ToSocketAddrs};
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub struct Core {
    pub net: Net,
    pub chain: RustChain,
    conns: HashMap<PeerId, TcpStream>,
    next_id: PeerId,
    pub testnet: bool,
    /// address we tell peers to dial back (`host:port`), empty if we do not listen
    pub advertise: String,
}

#[derive(Clone)]
pub struct Node {
    pub core: Arc<Mutex<Core>>,
    /// blocks this node mined and had accepted
    pub mined: Arc<std::sync::atomic::AtomicU64>,
}

fn now() -> f64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}

impl Core {
    fn exec(&mut self, actions: Vec<Action>) {
        for a in actions {
            match a {
                Action::Send { peer, command, payload } => {
                    let frame = encode_message(&command, &payload);
                    let failed = match self.conns.get_mut(&peer) {
                        Some(s) => s.write_all(&frame).is_err(),
                        None => false,
                    };
                    if failed {
                        self.close(peer);
                    }
                }
                Action::Close { peer } => self.close(peer),
            }
        }
    }
    fn close(&mut self, peer: PeerId) {
        if let Some(s) = self.conns.remove(&peer) {
            let _ = s.shutdown(Shutdown::Both);
        }
        self.net.disconnect(peer);
    }
}

impl Node {
    pub fn new(net: Net, chain: RustChain, testnet: bool, advertise: &str) -> Node {
        Node { core: Arc::new(Mutex::new(Core { net, chain, conns: HashMap::new(), next_id: 1, testnet, advertise: advertise.to_string() })), mined: Arc::new(std::sync::atomic::AtomicU64::new(0)) }
    }

    /// (height, tip hash, state hash, handshaked peers)
    pub fn status(&self) -> (u64, String, String, usize) {
        let c = self.core.lock().unwrap();
        let f = c.chain.pc.fork();
        (f.height(), f.tip_hash().to_string(), f.state_hash(), c.net.listed().filter(|p| p.handshaked).count())
    }

    /// Accept inbound connections on `addr` in a background thread; returns the bound address.
    pub fn listen(&self, addr: &str) -> std::io::Result<String> {
        let l = TcpListener::bind(addr)?;
        let bound = l.local_addr()?.to_string();
        let me = self.clone();
        std::thread::spawn(move || {
            for s in l.incoming().flatten() {
                let peer_addr = match s.peer_addr() {
                    Ok(a) => a,
                    Err(_) => continue,
                };
                me.attach(s, &peer_addr.ip().to_string(), peer_addr.port(), false, None);
            }
        });
        Ok(bound)
    }

    /// Dial `host:port` and start the handshake (`version`), like `P2PNetwork._try_connect`.
    pub fn connect(&self, hostport: &str) -> std::io::Result<()> {
        let sa = hostport.to_socket_addrs()?.next().ok_or_else(|| std::io::Error::new(std::io::ErrorKind::Other, "no address"))?;
        let s = TcpStream::connect_timeout(&sa, Duration::from_secs(5))?;
        let (host, port) = hostport.rsplit_once(':').map(|(h, p)| (h.to_string(), p.parse::<u16>().unwrap_or(0))).unwrap_or((hostport.to_string(), 0));
        if let Some(id) = self.attach(s, &host, port, true, Some(hostport.to_string())) {
            let mut c = self.core.lock().unwrap();
            let (nonce, pubkey) = c.net.begin_outbound(id).unwrap_or_default();   // protocol v3: the dialer introduces its identity key
            let hello = json!({
                "nonce": nonce, "pubkey": pubkey,
                "version": artcoin_net::proto::PROTOCOL_VERSION, "height": c.chain_height(), "chain_id": c.chain.pc.fork().chain().chain_id(), "params_hash": c.chain.pc.fork().chain().params_hash(), "addr": c.advertise,
                "testnet": c.testnet, "services": ["full_node"], "node_id": c.net.node_id,
            });
            c.exec(vec![Action::Send { peer: id, command: "version".into(), payload: hello }]);
        }
        Ok(())
    }

    fn attach(&self, stream: TcpStream, ip: &str, port: u16, outbound: bool, listen: Option<String>) -> Option<PeerId> {
        let reader = stream.try_clone().ok()?;
        let id = {
            let mut c = self.core.lock().unwrap();
            let id = c.next_id;
            c.next_id += 1;
            if !c.net.add_peer(id, ip, port, outbound, listen, now()) {
                let _ = stream.shutdown(Shutdown::Both);
                return None;
            }
            c.conns.insert(id, stream);
            id
        };
        let me = self.clone();
        std::thread::spawn(move || me.read_loop(id, reader));
        Some(id)
    }

    fn read_loop(&self, id: PeerId, mut sock: TcpStream) {
        let mut fb = FrameBuffer::new();
        let mut buf = vec![0u8; 64 * 1024];
        'outer: loop {
            let n = match sock.read(&mut buf) {
                Ok(0) | Err(_) => break,
                Ok(n) => n,
            };
            let msgs = match fb.feed(&buf[..n]) {
                Ok(m) => m,
                Err(_) => break, // more than 2 x MAX_MSG_SIZE buffered
            };
            for m in msgs {
                let mut c = self.core.lock().unwrap();
                if c.net.peer(id).map_or(true, |p| !p.connected) {
                    break 'outer;
                }
                let t = now();
                let core = &mut *c;
                let actions = core.net.on_message(id, t, m, &mut core.chain);
                core.exec(actions);
            }
        }
        let mut c = self.core.lock().unwrap();
        c.close(id);
        c.net.forget(id);
    }

    /// Keep idle links alive (the Python node drops silent peers): a ping to every handshaked peer, forever.
    pub fn start_keepalive(&self, every: Duration) {
        let me = self.clone();
        std::thread::spawn(move || loop {
            std::thread::sleep(every);
            let mut c = me.core.lock().unwrap();
            let ids: Vec<PeerId> = c.net.listed().filter(|p| p.handshaked).map(|p| p.id).collect();
            let acts = ids.into_iter().map(|peer| Action::Send { peer, command: "ping".into(), payload: json!({ "nonce": 0 }) }).collect();
            c.exec(acts);
        });
    }
}

/// Outbound connection upkeep (`P2PNetwork._maintain`): keep `target_outbound` links, learn addresses from `peers`,
/// redial seeds and known peers with exponential back-off, remember peers and bans in `peers_file`.
pub struct Maintain {
    pub seeds: Vec<String>,
    pub target_outbound: usize,
    pub period: Duration,
    pub peers_file: Option<String>,
}

impl Node {
    pub fn start_maintenance(&self, m: Maintain) {
        {
            let mut c = self.core.lock().unwrap();
            for s in &m.seeds {
                c.net.seeds.insert(s.clone());
            }
            if let Some(f) = &m.peers_file {
                crate::persist::load(f, &mut c.net, now());
            }
        }
        let me = self.clone();
        std::thread::spawn(move || {
            // address -> (next attempt, consecutive failures)
            let mut backoff: HashMap<String, (f64, u32)> = HashMap::new();
            loop {
                std::thread::sleep(m.period);
                let t = now();
                let to_dial: Vec<String> = {
                    let mut c = me.core.lock().unwrap();
                    let out_n = c.net.listed().filter(|p| p.outbound).count();
                    let linked: BTreeSet<String> = c.net.listed().filter_map(|p| p.listen_addr.clone()).collect();
                    let mut cands: Vec<String> = c.net.seeds.iter().chain(c.net.known_peers.iter()).cloned().collect::<BTreeSet<_>>().into_iter().collect();
                    cands.retain(|a| !linked.contains(a) && !c.net.self_addrs.contains(a) && backoff.get(a).map_or(true, |(next, _)| t >= *next));
                    cands.retain(|a| a.rsplit_once(':').map_or(false, |(ip, _)| !c.net.is_banned(ip, t)));
                    // seeds first: they are the way back into the network
                    cands.sort_by_key(|a| !c.net.seeds.contains(a));
                    if let Some(f) = &m.peers_file {
                        let _ = crate::persist::save(f, &c.net, t);
                    }
                    cands.into_iter().take(m.target_outbound.saturating_sub(out_n)).collect()
                };
                let (seeds, local_setup) = {
                    let c = me.core.lock().unwrap();
                    let seeds = c.net.seeds.clone();
                    let local = !seeds.is_empty()
                        && seeds.iter().all(|s| s.rsplit_once(':').map_or(false, |(h, _)| artcoin_net::proto::is_local_host(h)));
                    (seeds, local)
                };
                for a in to_dial {
                    // a learned address may not lead into a local network once resolved ("127.1", a name pointing at
                    // 192.168.x): Python `_dial` refuses the same. Seeds are the operator's choice.
                    if !seeds.contains(&a) && !local_setup && resolves_local(&a) {
                        me.core.lock().unwrap().net.known_peers.remove(&a);
                        continue;
                    }
                    let ok = me.connect(&a).is_ok();
                    let e = backoff.entry(a).or_insert((0.0, 0));
                    if ok {
                        *e = (t + m.period.as_secs_f64(), 0); // linked: do not dial again before it can show in `listen_addr`
                    } else {
                        e.1 = (e.1 + 1).min(6);
                        *e = (t + (m.period.as_secs_f64() * f64::from(1u32 << e.1)).min(300.0), e.1);
                    }
                }
            }
        });
    }

    /// Mine on a background thread: build a template from the pool, search nonces outside the lock (a short slice, then a
    /// fresh template so a new tip or timestamp is picked up), submit through the normal block path and broadcast.
    /// `only_with_tx`: test mode, mine only while the pool holds something.
    pub fn start_miner(&self, miner: String, threads: usize, only_with_tx: bool, max_blocks: Option<u64>) {
        let me = self.clone();
        std::thread::spawn(move || loop {
            if max_blocks.map_or(false, |m| me.mined.load(std::sync::atomic::Ordering::SeqCst) >= m) {
                return; // quota mined: stop (local tests)
            }
            let mut blk = {
                let mut c = me.core.lock().unwrap();
                let core = &mut *c;
                if only_with_tx && core.chain.pool.pending.is_empty() {
                    drop(c);
                    std::thread::sleep(Duration::from_millis(50));
                    continue;
                }
                let t = now() as i128;
                core.chain.pc.fork().chain().build_template(&mut core.chain.pool, &miner, t)
            };
            if !artcoin_consensus::mining::mine(&mut blk, 200_000, threads.max(1)) {
                std::thread::sleep(Duration::from_millis(5));
                continue;
            }
            let mut c = me.core.lock().unwrap();
            if c.chain.pc.fork().tip_hash() != blk.previous_hash {
                continue; // somebody else's block arrived first
            }
            let text = artcoin_consensus::codec::block_to_json(&blk);
            match c.chain.apply_block(&blk, text.len()) {
                Ok(artcoin_consensus::fork::Outcome::Extended) => {
                    me.mined.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                    let payload = json!({ "block": serde_json::from_str::<serde_json::Value>(&text).unwrap_or_default() });
                    let acts = c.net.broadcast("block", &payload);
                    c.exec(acts);
                }
                other => eprintln!("mined block not accepted: {other:?}"),
            }
        });
    }
}

impl Core {
    fn chain_height(&self) -> i64 {
        self.chain.pc.fork().height() as i64
    }
}

/// Does `host:port` resolve to a local address (loopback, private, link-local, ...)?
fn resolves_local(hostport: &str) -> bool {
    match hostport.to_socket_addrs() {
        Ok(it) => it.into_iter().any(|sa| artcoin_net::proto::is_local_host(&sa.ip().to_string())),
        Err(_) => false,
    }
}


#[cfg(test)]
mod dial_filter_tests {
    #[test]
    fn legacy_spellings_and_local_names_resolve_local() {
        for a in ["127.1:6001", "2130706433:6001", "localhost:6001", "10.0.0.1:6001"] {
            assert!(super::resolves_local(a), "{a}");
        }
        assert!(!super::resolves_local("8.8.8.8:6001"));
    }
}
