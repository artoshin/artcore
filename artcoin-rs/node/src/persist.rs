//! Known peers and bans survive a restart: one small JSON file, written atomically (temp file + rename).
use artcoin_net::proto::{Net, MAX_KNOWN_PEERS};
use serde_json::{json, Value};

/// Write `{known: [...], banned: {ip: until}}`; expired bans are not written.
pub fn save(path: &str, net: &Net, now: f64) -> std::io::Result<()> {
    let banned: serde_json::Map<String, Value> = net.banned.iter().filter(|(_, &u)| u > now).map(|(k, &u)| (k.clone(), json!(u))).collect();
    let body = json!({ "known": net.known_peers.iter().collect::<Vec<_>>(), "banned": banned });
    let tmp = format!("{path}.tmp");
    std::fs::write(&tmp, serde_json::to_vec(&body).unwrap())?;
    std::fs::rename(tmp, path)
}

/// Load what `save` wrote; a missing or damaged file is not an error (the node just starts without it).
/// Only well-formed `host:port` strings are taken and the table keeps its size cap.
pub fn load(path: &str, net: &mut Net, now: f64) {
    let Ok(text) = std::fs::read_to_string(path) else { return };
    let Ok(v) = serde_json::from_str::<Value>(&text) else { return };
    if let Some(list) = v["known"].as_array() {
        for a in list.iter().filter_map(Value::as_str) {
            if artcoin_net::addr::parse_addr(a).is_some() && net.known_peers.len() < MAX_KNOWN_PEERS {
                net.known_peers.insert(a.to_string());
            }
        }
    }
    if let Some(m) = v["banned"].as_object() {
        for (ip, until) in m {
            if let Some(u) = until.as_f64().filter(|&u| u > now) {
                net.banned.insert(ip.clone(), u);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_keeps_live_bans_and_valid_addresses_only() {
        let dir = std::env::temp_dir().join(format!("artcoin_persist_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("peers.json").to_string_lossy().to_string();
        let mut a = Net::new("n", true, 8, 1);
        a.known_peers.insert("1.2.3.4:6001".into());
        a.known_peers.insert("seed.example:6001".into());
        a.banned.insert("6.6.6.6".into(), 2_000.0);
        a.banned.insert("7.7.7.7".into(), 500.0); // already over at `now`
        save(&path, &a, 1_000.0).unwrap();
        // damaged entries in the file are ignored
        let mut text: Value = serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        text["known"].as_array_mut().unwrap().push(json!("not an address"));
        std::fs::write(&path, text.to_string()).unwrap();
        let mut b = Net::new("n", true, 8, 1);
        load(&path, &mut b, 1_000.0);
        assert_eq!(b.known_peers, a.known_peers);
        assert_eq!(b.banned.len(), 1);
        assert_eq!(b.banned["6.6.6.6"], 2_000.0);
        // a ban that expired by the time of loading is dropped
        let mut c = Net::new("n", true, 8, 1);
        load(&path, &mut c, 3_000.0);
        assert!(c.banned.is_empty());
        // missing / garbage files are fine
        load("/nonexistent/peers.json", &mut c, 0.0);
        std::fs::write(&path, b"{not json").unwrap();
        load(&path, &mut c, 0.0);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
