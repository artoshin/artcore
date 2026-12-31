# Deployment

- `server_public.sh` — a public server: a mainnet node and a testnet node side by side, HTTPS, firewall, backups. No keys on it.
- `server_private.sh` — your own server: a private node, the miner in its own process, and validators with encrypted wallets.
  Everything after that is done with `artcoin-admin` (`artcoin-admin help`).
- `mine_plan.py` — runs the miner through a list of addresses ("until block 1000", "until it owns 22 ArtNFTs", "forever").
- `vps_setup.sh` — prepares an Ubuntu server (user, firewall, Python, service).
- `artcoin-*.service` — systemd units for mainnet / testnet nodes and seeds, and the Rust testnet node.
- `Caddyfile`, `Caddyfile.testnet` — reverse proxy with automatic HTTPS in front of the REST API; `/node/*` is blocked.
- `update.sh` — installs a new signed release (checks the minisign signature and `requirements.lock`).
- `backup_chain_db.sh`, `backup_offsite.sh` — consistent and off-site backups of `chain.db`.
- `seeds.txt.example` — seed list format.

For a public node also `pip install geoip2fast` (country-level `/network/map`) and set `ARTCOIN_TRUST_PROXY=1` behind a proxy.
