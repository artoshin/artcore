#!/usr/bin/env bash
# The PRIVATE server (Ubuntu 24.04): your own node, the miner and your validators. Nothing on it is open to the internet but ssh.
#
#   curl -fsSLO https://github.com/artoshin/artcore/releases/download/v1.01/artcore-v1.01.zip      (and SHA256SUMS: check it)
#   unzip -q artcore-v1.01.zip && bash artcore-v1.01/deploy/server_private.sh mainnet          (or: testnet, for a rehearsal)
#
# Options (environment):  WORKERS=1  CPU cores for the miner      PEER / PUBLIC_NODE  the public node (default: ours of that network)
#
# Afterwards everything is done with one command:  artcoin-admin help
# Services:  artcoin-node (REST 127.0.0.1 only, no mining)   artcoin-miner (its own process, follows /etc/artcoin/mining_plan.<network>)
#            artcoin-validator@NAME, one for every wallet
# Wallets:   /var/lib/artcoin-validators/<network>/NAME.json, encrypted. The passphrase is never written to the disk: after a
#            reboot the node and the miner start by themselves, the validators wait for `artcoin-admin unlock`.
# One network at a time. Mainnet and testnet have their own chain folder, plan and wallets; a wallet never serves both.
# UPDATE: run the script of the new release the same way, then `artcoin-admin unlock`.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
. "$SRC/deploy/lib_server.sh"
need_root_and_source
APP=/opt/artcoin
case "${1:-}" in
    mainnet) PORT=5000; TESTNET=0; DATA="$APP/data"; PEER="${PEER:-node1.artcoin.network:5000}"; PUB="${PUBLIC_NODE:-https://node1.artcoin.network}" ;;
    testnet) PORT=5001; TESTNET=1; DATA="$APP/testnet_data"; PEER="${PEER:-seed1.artcoin.network:5001}"; PUB="${PUBLIC_NODE:-https://seed1.artcoin.network}" ;;
    *) die "say which network: bash $0 mainnet   (or testnet)" ;;
esac
NET="$1"; WORKERS="${WORKERS:-1}"
[[ "$WORKERS" =~ ^[1-9][0-9]*$ ]] || die "WORKERS must be a number"

say "1/5 packages"
install_packages

say "2/5 code"
system_user artcoin; system_user artcoin-val
systemctl stop 'artcoin-validator@*' artcoin-miner artcoin-node 2>/dev/null || true
install_code "$APP"
data_dir "$DATA" artcoin
install -d -m 755 /etc/artcoin
install -d -o artcoin -g artcoin -m 750 /var/lib/artcoin-miner /var/backups/artcoin
install -d -o artcoin-val -g artcoin-val -m 700 /var/lib/artcoin-validators /var/lib/artcoin-validators/mainnet /var/lib/artcoin-validators/testnet
cat > /etc/artcoin/server.env <<ENV
NETWORK=$NET
PORT=$PORT
PUBLIC_NODE=$PUB
WORKERS=$WORKERS
ENV
PLAN="/etc/artcoin/mining_plan.$NET"
[ -e "$PLAN" ] || cat > "$PLAN" <<'TXT'
# The miner works through these steps from top to bottom (addresses only, no keys). Change it with: artcoin-admin plan
#
#   ART1…  until-block 1000      mine to this address until the chain has block 1000
#   ART1…  artnfts 22            … until this address owns 22 ArtNFTs (a validator needs 20 of its own)
#   ART1…  forever               the last step
TXT

say "3/5 firewall: ssh only"
ufw --force reset >/dev/null
ufw default deny incoming >/dev/null; ufw default allow outgoing >/dev/null
ufw allow 22/tcp >/dev/null; ufw --force enable >/dev/null

say "4/5 services"
# only this server's own miner and validators can reach this node: no limits per IP for them
node_unit artcoin-node "ArtCoin $NET node (private)" "$APP" "$PORT" "$TESTNET" "$DATA" "Environment=ARTCOIN_PEERS=$PEER
Environment=ARTCOIN_PRIVATE_NODE=1
Environment=\"ARTCOIN_TX_RATE=100000 per minute\" \"ARTCOIN_READ_RATE=100000 per minute\"
CPUWeight=300
OOMScoreAdjust=-500"
cat > /etc/systemd/system/artcoin-miner.service <<UNIT
[Unit]
Description=ArtCoin $NET miner (follows the mining plan)
After=artcoin-node.service
Wants=artcoin-node.service
ConditionPathExists=$PLAN

[Service]
User=artcoin
Group=artcoin
WorkingDirectory=$APP
ExecStart=$APP/venv/bin/python -u $APP/deploy/mine_plan.py --plan $PLAN --state /var/lib/artcoin-miner/$NET.done --node http://127.0.0.1:$PORT,$PUB --workers $WORKERS
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=always
RestartSec=10
RestartPreventExitStatus=2
KillMode=mixed
TimeoutStopSec=30
Nice=10
CPUWeight=50
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/artcoin-miner
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/artcoin-validator@.service <<UNIT
[Unit]
Description=ArtCoin $NET validator %i
After=artcoin-node.service
Wants=artcoin-node.service

[Service]
User=artcoin-val
Group=artcoin-val
WorkingDirectory=$APP
# from memory (/run), put there by artcoin-admin unlock
LoadCredential=pass:/run/artcoin-validators/pass
ExecStart=/bin/sh -c 'ARTCOIN_PASSPHRASE="\$\$(cat "\$\$CREDENTIALS_DIRECTORY/pass")" exec $APP/venv/bin/python -u -m artcoin.validator.standalone attest --wallet "/var/lib/artcoin-validators/$NET/\$\$1.json" --node http://127.0.0.1:$PORT --extra-node $PUB' sh %i
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=always
RestartSec=10
CPUWeight=200
LimitCORE=0
MemorySwapMax=0
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/artcoin-validators/$NET
ProtectHome=true
PrivateTmp=true
UNIT
install -m 755 "$APP/deploy/artcoin-admin" /usr/local/bin/artcoin-admin
touch /var/log/artcoin-backup.log && chown artcoin:artcoin /var/log/artcoin-backup.log
echo "10,40 * * * * artcoin ARTCOIN_DATA_DIR=$DATA ARTCOIN_BACKUP_DIR=/var/backups/artcoin ARTCOIN_BACKUP_KEEP=12 $APP/deploy/backup_chain_db.sh >> /var/log/artcoin-backup.log 2>&1" > /etc/cron.d/artcoin-backup
chmod 644 /etc/cron.d/artcoin-backup
systemctl daemon-reload
systemctl enable artcoin-node artcoin-miner >/dev/null 2>&1
systemctl restart artcoin-node

say "5/5 checks"
wait_for_node "$PORT" || true
if "$APP/venv/bin/python" "$APP/deploy/mine_plan.py" --check --plan "$PLAN" --state x --node x >/dev/null 2>&1; then
    systemctl restart artcoin-miner; echo "  the miner runs"
else
    echo "  the miner waits for its plan: artcoin-admin plan"
fi
echo "  search: $("$APP/venv/bin/python" -c 'import artcoin_core' 2>/dev/null && echo compiled || echo Python), SHA instructions: $(grep -q -m1 -w sha_ni /proc/cpuinfo && echo yes || echo no), cores: $(nproc)"
echo; echo "Next: artcoin-admin help"
