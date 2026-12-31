#!/usr/bin/env bash
# The PUBLIC server (Ubuntu 24.04): a mainnet node and a testnet node that others connect to, side by side. No keys on it.
#
#   curl -fsSLO https://github.com/artoshin/artcore/releases/download/v1.01/artcore-v1.01.zip      (and SHA256SUMS: check it)
#   unzip -q artcore-v1.01.zip && bash artcore-v1.01/deploy/server_public.sh
#
# Options (environment):
#   MAINNET_DOMAIN  default node1.artcoin.network      TESTNET_DOMAIN  default seed1.artcoin.network   (A records: this server)
#   TESTNET_MINER=ART1…   also mine the testnet to this address, at most 40 % of one CPU (only the address: no key here)
#   WIPE=testnet    first remove an earlier testnet installation with its chain and backups. Refused when a mainnet chain is here.
#
# Two folders, two services:  /opt/artcoin          artcoin-mainnet   REST 127.0.0.1:5000  P2P 6000
#                             /opt/artcoin-testnet  artcoin-testnet   REST 127.0.0.1:5001  P2P 6001
# Caddy gives both HTTPS. Backups every 30 minutes in /var/backups/artcoin/{mainnet,testnet}.
# UPDATE: run the script of the new release the same way (without WIPE). The chains are kept.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
. "$SRC/deploy/lib_server.sh"
need_root_and_source
MD="${MAINNET_DOMAIN:-node1.artcoin.network}"; TD="${TESTNET_DOMAIN:-seed1.artcoin.network}"
M=/opt/artcoin; T=/opt/artcoin-testnet; TM="${TESTNET_MINER:-}"
if [ -n "$TM" ]; then case "$TM" in ART1*) ;; *) die "TESTNET_MINER is not an ART1 address" ;; esac; fi

if [ -n "${WIPE:-}" ]; then
    [ "$WIPE" = testnet ] || die "WIPE can only be 'testnet'"
    [ ! -e "$M/data/chain.db" ] || die "there is a mainnet chain in $M/data: not wiping anything on this server"
    say "removing the old testnet (chain, wallets, backups)"
    for s in artcoin-testnet-validator artcoin-testnet-miner artcoin-testnet; do systemctl disable --now "$s" 2>/dev/null || true; done
    rm -f /etc/systemd/system/artcoin-testnet*.service /etc/cron.d/artcoin-backup
    rm -rf "$M" "$T" /var/backups/artcoin /root/artcore-new /root/upd /root/testnet_data.old-*
    rm -rf /var/lib/artcoin-analytics/analytics.db* /var/lib/artcoin-analytics/out
    systemctl daemon-reload
elif [ -e "$M/testnet_data/chain.db" ]; then
    die "an earlier testnet installation is in $M. Start with WIPE=testnet to remove it (its chain and wallets are deleted)"
fi

say "1/6 packages"
install_packages gnupg debian-keyring debian-archive-keyring apt-transport-https
if ! command -v caddy >/dev/null; then
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -qq && apt-get install -y -qq caddy >/dev/null
fi

say "2/6 code"
system_user artcoin
systemctl stop artcoin-testnet-miner artcoin-testnet artcoin-mainnet 2>/dev/null || true
install_code "$M"; install_code "$T"
data_dir "$M/data" artcoin; data_dir "$T/testnet_data" artcoin
install -d -o artcoin -g artcoin -m 750 /var/backups/artcoin /var/backups/artcoin/mainnet /var/backups/artcoin/testnet

say "3/6 firewall: ssh, http, https, P2P 6000 and 6001"
ufw --force reset >/dev/null
ufw default deny incoming >/dev/null; ufw default allow outgoing >/dev/null
for p in 22 80 443 6000 6001; do ufw allow "$p/tcp" >/dev/null; done
ufw --force enable >/dev/null

say "4/6 services"
# the country map stays private until enough people are on it (network/geo.py); this key shows it to you
install -d -m 755 /etc/artcoin
[ -s /etc/artcoin/map_key ] || (umask 077; head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' > /etc/artcoin/map_key)
MAPKEY="$(cat /etc/artcoin/map_key)"
# behind Caddy only: trust its X-Forwarded-For for the limits per IP. The mainnet goes first when memory or CPU is short.
node_unit artcoin-mainnet "ArtCoin MAINNET public node" "$M" 5000 0 "$M/data" "Environment=ARTCOIN_TRUST_PROXY=1 ARTCOIN_MAP_KEY=$MAPKEY
CPUWeight=300
OOMScoreAdjust=-500"
node_unit artcoin-testnet "ArtCoin testnet public node" "$T" 5001 1 "$T/testnet_data" "Environment=ARTCOIN_TRUST_PROXY=1 ARTCOIN_MAP_KEY=$MAPKEY
CPUWeight=50
MemoryMax=700M
OOMScoreAdjust=500"
if [ -n "$TM" ]; then
    cat > /etc/systemd/system/artcoin-testnet-miner.service <<UNIT
[Unit]
Description=ArtCoin testnet miner (mines to an address, no key)
After=artcoin-testnet.service
Requires=artcoin-testnet.service

[Service]
User=artcoin
Group=artcoin
WorkingDirectory=$T
ExecStart=$T/venv/bin/python -u $T/artcoin/miner/standalone.py --address $TM --node http://127.0.0.1:5001 --workers 1
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=always
RestartSec=10
Nice=15
CPUQuota=40%
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
fi
chmod 600 /etc/systemd/system/artcoin-mainnet.service /etc/systemd/system/artcoin-testnet.service
systemctl daemon-reload
systemctl enable --now artcoin-mainnet artcoin-testnet
[ ! -e /etc/systemd/system/artcoin-testnet-miner.service ] || systemctl enable --now artcoin-testnet-miner

say "5/6 HTTPS"
mkdir -p /var/lib/artcoin-analytics/out /var/lib/artcoin-analytics-mainnet/out
chown -R artcoin:artcoin /var/lib/artcoin-analytics /var/lib/artcoin-analytics-mainnet
site() {                 # $1 domain  $2 port  $3 analytics folder
    cat <<CADDY
$1 {
	# the node's admin routes are for the server's own shell only (the node refuses them too)
	@admin path /node/*
	handle @admin {
		respond "forbidden" 403
	}
	handle_path /analytics/* {
		root * $3/out
		header Cache-Control "public, max-age=60"
		file_server
	}
	handle {
		request_body {
			max_size 3MB
		}
		reverse_proxy 127.0.0.1:$2 {
			request_buffers 3MB
			header_up X-Real-IP {remote_host}
			header_up X-Forwarded-For {remote_host}
			header_up X-Forwarded-Proto {scheme}
		}
	}
	encode gzip
}

CADDY
}
{ printf '{\n\tservers {\n\t\ttimeouts {\n\t\t\tread_header 10s\n\t\t\tread_body 30s\n\t\t}\n\t}\n}\n\n'      # a request that stops half-way is dropped
  site "$MD" 5000 /var/lib/artcoin-analytics-mainnet; site "$TD" 5001 /var/lib/artcoin-analytics; } > /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1 || die "the Caddy configuration is not valid: caddy validate --config /etc/caddy/Caddyfile"
systemctl enable caddy >/dev/null 2>&1; systemctl reload-or-restart caddy

say "6/6 backups and statistics"
touch /var/log/artcoin-backup.log && chown artcoin:artcoin /var/log/artcoin-backup.log
cat > /etc/cron.d/artcoin-backup <<CRON
*/30 * * * * artcoin ARTCOIN_DATA_DIR=$M/data ARTCOIN_BACKUP_DIR=/var/backups/artcoin/mainnet $M/deploy/backup_chain_db.sh >> /var/log/artcoin-backup.log 2>&1
15 */6 * * * artcoin ARTCOIN_DATA_DIR=$T/testnet_data ARTCOIN_BACKUP_DIR=/var/backups/artcoin/testnet ARTCOIN_BACKUP_KEEP=4 $T/deploy/backup_chain_db.sh >> /var/log/artcoin-backup.log 2>&1
CRON
chmod 644 /etc/cron.d/artcoin-backup
if [ -f /opt/artcoin-analytics/indexer.py ]; then            # the explorer's statistics, when its indexer is on this server
    touch /var/log/artcoin-analytics.log && chown artcoin:artcoin /var/log/artcoin-analytics.log
    ix() { echo "$1 * * * * artcoin nice -n 15 ionice -c3 /usr/bin/python3 /opt/artcoin-analytics/indexer.py --chain $2 --db $3/analytics.db --out $3/out --node http://127.0.0.1:$4 >> /var/log/artcoin-analytics.log 2>&1"; }
    { ix '*/5' "$M/data/chain.db" /var/lib/artcoin-analytics-mainnet 5000; ix '2-59/5' "$T/testnet_data/chain.db" /var/lib/artcoin-analytics 5001; } > /etc/cron.d/artcoin-analytics
    chmod 644 /etc/cron.d/artcoin-analytics
fi

say "checks"
wait_for_node 5000 || true
wait_for_node 5001 || true
for s in artcoin-mainnet artcoin-testnet caddy; do printf '  %-18s %s\n' "$s" "$(systemctl is-active "$s" || true)"; done
free -m | sed -n 2p | awk '{print "  memory: " $2 " MB, available " $7 " MB"}'
IP="$(hostname -I | tr ' ' '\n' | grep -m1 -E '^[0-9]+\.' || true)"
for d in "$MD" "$TD"; do
    A="$(getent ahostsv4 "$d" | awk 'NR==1{print $1}' || true)"
    if [ -n "$IP" ] && [ "$A" = "$IP" ]; then echo "  $d -> $A  ok"; else echo "  $d -> ${A:-no A record}  (this server is ${IP:-unknown}): fix the DNS record; Caddy then gets the certificate by itself"; fi
done
echo; echo "Logs: journalctl -u artcoin-mainnet -f      journalctl -u artcoin-testnet -f"
echo "Your private country map (keep the link to yourself):  /network?view=analytics&geokey=$MAPKEY   on the explorer"
