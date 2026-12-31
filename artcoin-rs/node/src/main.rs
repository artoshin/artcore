//! artcoin-rs-node: the Rust chain on a real TCP socket (testnet tool; no mempool, no mining yet).
//!
//!   artcoin-rs-node --db chain.db --params params.json [--listen 127.0.0.1:6001] [--peer host:port]...
//!                   [--mainnet] [--node-id ID] [--exit-at-height N] [--timeout SECS]
//!                   [--mine ADDRESS [--mine-threads N] [--mine-only-with-tx] [--mine-max N]]
//!                   [--seed ADDR]... [--target-outbound N] [--peers-file F] [--maintain-secs S]
//!                   [--status-file F]   (JSON {height, tip, state_hash, peers, chain_id}, rewritten when the chain moves)
//!
//! Prints `LISTENING <addr>` once it accepts connections and, on exit, one JSON line with height / tip / state_hash.
use artcoin_consensus::params::Params;
use artcoin_net::proto::Net;
use artcoin_node::adapter::RustChain;
use artcoin_node::driver::Node;
use artcoin_store::PersistentChain;
use std::collections::HashMap;
use std::time::{Duration, Instant};

/// The official logo (gold, 24-bit ANSI) and the role of this binary. Printed to STDERR: stdout carries the machine-readable
/// `LISTENING` / status lines that tests and scripts parse.
fn print_banner() {
    const LOGO: &str = include_str!("../logo_ascii.txt");
    let colour = std::env::var_os("NO_COLOR").is_none();
    for line in LOGO.lines() {
        if colour {
            eprintln!("    \x1b[38;2;245;169;0m{line}\x1b[0m");
        } else {
            eprintln!("    {line}");
        }
    }
    eprintln!("\n    \u{20b3}  ArtCoin Node (Rust)\n    Work becomes art, art becomes value\n    \u{20b3} = ART  \u{b7}  \u{3b1} = artoshi (1 \u{20b3} = 100,000,000 \u{3b1})\n");
}

/// The node's identity key from `path` (created with mode 0600 on first use). Same file format as the Python node's `node_key.json`.
fn load_identity(path: &str) -> artcoin_crypto::p2p::Identity {
    use artcoin_crypto::p2p::Identity;
    if let Ok(text) = std::fs::read_to_string(path) {
        if let Some(id) = serde_json::from_str::<serde_json::Value>(&text)
            .ok()
            .and_then(|v| v.get("secret").and_then(|s| s.as_str()).and_then(|s| hex::decode(s).ok()))
            .and_then(|b| Identity::from_secret(&b))
        {
            return id;
        }
        eprintln!("{path}: not a valid identity file, refusing to overwrite it");
        std::process::exit(2);
    }
    let id = loop {
        let mut b = [0u8; 32];
        getrandom::getrandom(&mut b).expect("OS randomness");
        if let Some(id) = Identity::from_secret(&b) {
            break id;
        }
    };
    let body = serde_json::json!({ "secret": id.secret_hex(), "pubkey": id.pubkey, "node_id": id.node_id }).to_string();
    let tmp = format!("{path}.tmp");
    {
        use std::io::Write;
        #[cfg(unix)]
        use std::os::unix::fs::OpenOptionsExt;
        let mut o = std::fs::OpenOptions::new();
        o.write(true).create(true).truncate(true);
        #[cfg(unix)]
        o.mode(0o600);
        o.open(&tmp).and_then(|mut f| f.write_all(body.as_bytes())).expect("write identity file");
    }
    std::fs::rename(&tmp, path).expect("store identity file");
    id
}

fn main() {
    print_banner();
    let mut args = std::env::args().skip(1);
    let mut db = String::new();
    let (mut params, mut listen, mut node_id, mut identity) = (String::new(), String::new(), String::new(), String::new());
    let (mut peers, mut exit_at, mut timeout, mut testnet) = (Vec::new(), None::<u64>, None::<f64>, true);
    let (mut mine, mut mine_threads, mut mine_only_tx) = (String::new(), 1usize, false);
    let (mut seeds, mut target_out, mut peers_file, mut maintain_secs) = (Vec::<String>::new(), 8usize, String::new(), 10.0f64);
    let mut status_file = String::new();
    let mut mine_max: Option<u64> = None;
    while let Some(flag) = args.next() {
        let mut val = |name: &str| {
            args.next().unwrap_or_else(|| {
                eprintln!("missing value for {name}");
                std::process::exit(2)
            })
        };
        match flag.as_str() {
            "--db" => db = val("--db"),
            "--params" => params = val("--params"),
            "--listen" => listen = val("--listen"),
            "--peer" => peers.push(val("--peer")),
            "--node-id" => node_id = val("--node-id"),
            "--identity" => identity = val("--identity"),
            "--exit-at-height" => exit_at = val("--exit-at-height").parse().ok(),
            "--timeout" => timeout = val("--timeout").parse().ok(),
            "--status-file" => status_file = val("--status-file"),
            "--mine-max" => mine_max = val("--mine-max").parse().ok(),
            "--seed" => seeds.push(val("--seed")),
            "--target-outbound" => target_out = val("--target-outbound").parse().unwrap_or(8),
            "--peers-file" => peers_file = val("--peers-file"),
            "--maintain-secs" => maintain_secs = val("--maintain-secs").parse().unwrap_or(10.0),
            "--mine" => mine = val("--mine"),
            "--mine-threads" => mine_threads = val("--mine-threads").parse().unwrap_or(1),
            "--mine-only-with-tx" => mine_only_tx = true,
            "--mainnet" => testnet = false,
            "--testnet" => testnet = true,
            other => {
                eprintln!("unknown argument {other}");
                std::process::exit(2)
            }
        }
    }
    if db.is_empty() || params.is_empty() {
        eprintln!("usage: artcoin-rs-node --db FILE --params params.json [--listen ADDR] [--peer ADDR]... [--exit-at-height N] [--timeout S]");
        std::process::exit(2);
    }
    let raw: HashMap<String, serde_json::Value> = serde_json::from_str(&std::fs::read_to_string(&params).expect("params file")).expect("params json");
    // integers; the ones that do not fit 64 bits (MAX_TOKEN_SUPPLY) are written as decimal strings by the exporter
    let digits: std::collections::BTreeMap<String, String> = raw
        .iter()
        .filter_map(|(k, v)| match v {
            serde_json::Value::Number(n) if n.is_i64() => Some((k.clone(), n.to_string())),
            serde_json::Value::String(t) if !t.is_empty() && t.trim_start_matches('-').bytes().all(|b| b.is_ascii_digit()) => Some((k.clone(), t.clone())),
            _ => None,
        })
        .collect();
    let ints: HashMap<String, i128> = digits.iter().filter_map(|(k, v)| v.parse::<i128>().ok().map(|n| (k.clone(), n))).collect();
    if let Some(v) = ints.get("RULES_VERSION") {
        if *v != artcoin_consensus::params::RULES_VERSION {
            eprintln!("parameter file is for consensus rules version {v}, this binary implements {}: use a matching release", artcoin_consensus::params::RULES_VERSION);
            std::process::exit(2);
        }
    } else {
        eprintln!("parameter file has no RULES_VERSION: regenerate it with tools/export_params.py");
        std::process::exit(2);
    }
    if ints.get("ADDRESS_VERSION").copied() != Some(artcoin_consensus::params::ADDRESS_VERSION) {
        eprintln!("parameter file is for another address format (ADDRESS_VERSION {:?}, this binary implements {}): use a matching release",
                  ints.get("ADDRESS_VERSION"), artcoin_consensus::params::ADDRESS_VERSION);
        std::process::exit(2);
    }
    let mut p = Params::from_lookup(&|k| ints.get(k).copied()).expect("params");
    p.params_hash = Params::consensus_hash(&digits);
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_secs() as i128;
    let pc = PersistentChain::open(&db, p, testnet, 1000, now).expect("open chain");
    let seed = now as u64 ^ (std::process::id() as u64) << 32;
    let mut net = Net::new("", testnet, 50, seed);
    // Peer authentication (protocol v3): the node id is the hash of the identity key, which persists in `--identity FILE`
    // (default: `<db>.nodekey`, the same JSON format as the Python node's node_key.json). `--node-id` is no longer used.
    if !node_id.is_empty() {
        eprintln!("--node-id is ignored: the node id is derived from the identity key");
    }
    let id_path = if identity.is_empty() { format!("{db}.nodekey") } else { identity.clone() };
    net.set_identity(load_identity(&id_path));
    net.set_nonce_source(Box::new(|| {
        let mut n = [0u8; 16];
        getrandom::getrandom(&mut n).expect("OS randomness");
        n
    }));
    eprintln!("node id {}", net.node_id);
    let advertise = if listen.is_empty() { String::new() } else { listen.clone() };
    let node = Node::new(net, RustChain::new(pc), testnet, &advertise);
    if !listen.is_empty() {
        let bound = node.listen(&listen).expect("bind");
        println!("LISTENING {bound}");
    }
    node.start_keepalive(Duration::from_secs(10));
    if !mine.is_empty() {
        node.start_miner(mine.clone(), mine_threads, mine_only_tx, mine_max);
    }
    if !seeds.is_empty() || !peers_file.is_empty() {
        node.start_maintenance(artcoin_node::driver::Maintain {
            seeds: seeds.clone(),
            target_outbound: target_out,
            period: Duration::from_secs_f64(maintain_secs.max(0.2)),
            peers_file: if peers_file.is_empty() { None } else { Some(peers_file.clone()) },
        });
    }
    for p in &peers {
        if let Err(e) = node.connect(p) {
            eprintln!("cannot connect to {p}: {e}");
        }
    }
    if !status_file.is_empty() {
        let n = node.clone();
        let f = status_file.clone();
        std::thread::spawn(move || {
            let mut last = (u64::MAX, usize::MAX);
            loop {
                let (h, tip, sh, peers_n) = n.status();
                if (h, peers_n) != last {
                    last = (h, peers_n);
                    let body = serde_json::json!({ "height": h, "tip": tip, "state_hash": sh, "peers": peers_n });
                    let tmp = format!("{f}.tmp");
                    if std::fs::write(&tmp, body.to_string()).is_ok() {
                        let _ = std::fs::rename(&tmp, &f);
                    }
                }
                std::thread::sleep(Duration::from_millis(500));
            }
        });
    }
    let start = Instant::now();
    loop {
        std::thread::sleep(Duration::from_millis(100));
        let (h, _, _, _) = node.status();
        if exit_at.map_or(false, |t| h >= t) || timeout.map_or(false, |t| start.elapsed().as_secs_f64() > t) {
            break;
        }
    }
    let (h, tip, sh, peers_n) = node.status();
    println!("{}", serde_json::json!({ "height": h, "tip": tip, "state_hash": sh, "peers": peers_n }));
    std::process::exit(if exit_at.map_or(true, |t| h >= t) { 0 } else { 1 });
}
