#!/usr/bin/env bash
# testnet_fresh_seed.sh -- wipe the testnet on this seed server and start it again from block 0, with the genesis
# miner and its validator running here (for when no home computer can mine around the clock).
#
#   sudo CONFIRM=WIPE bash testnet_fresh_seed.sh <artcore source zip> <miner wallet .json>
#
# Removes:  the services artcoin-testnet(-miner,-validator), /opt/artcoin (code, chain, wallets), /var/backups/artcoin,
#           the analytics DATA (/var/lib/artcoin-analytics: it describes the old chain), /root/upd*, /root/testnet_data.old-*
# Keeps:    the Caddy config (/etc/caddy/Caddyfile, restored after the setup), the analytics code and its cron job,
#           ssh keys, everything else on the server.
# Then:     deploy/vps_setup.sh from the zip (node on 127.0.0.1:5001, Caddy, firewall incl. P2P 6001, backups), the
#           wallet in /opt/artcoin/wallets/genesis_miner.json (owner artcoin, mode 600), and two more services:
#             artcoin-testnet-miner      the standalone miner, nice 15, at most 60 % of one CPU
#             artcoin-testnet-validator  attests with the same wallet once it is registered as a validator
set -euo pipefail
ZIP="${1:?usage: sudo CONFIRM=WIPE bash testnet_fresh_seed.sh <artcore zip> <miner wallet .json>}"
WALLET="${2:?second argument: the miner wallet .json (it receives the rewards and validates)}"
APP=/opt/artcoin
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ "${CONFIRM:-}" = WIPE ] || { echo "this DELETES the testnet chain on this server. Run it as: sudo CONFIRM=WIPE bash $0 $*" >&2; exit 1; }
[ -f "$ZIP" ] || { echo "zip not found: $ZIP" >&2; exit 1; }
python3 - "$WALLET" <<'PY' || { echo "the wallet file is not a usable ArtCoin wallet: $WALLET" >&2; exit 1; }
import json, sys
w = json.load(open(sys.argv[1]))
assert w["address"].startswith("ART1") and (w.get("private_key") or w.get("private_key_hex"))
print("wallet ok:", w["address"])
PY
WTMP="$(mktemp)"; cp "$WALLET" "$WTMP"      # the wallet and the zip may live inside what is wiped below
ZTMP="$(mktemp --suffix=.zip)"; cp "$ZIP" "$ZTMP"; ZIP="$ZTMP"

echo "== 1/6 stop and remove the old testnet"
for s in artcoin-testnet-validator artcoin-testnet-miner artcoin-testnet; do
    systemctl disable --now "$s" 2>/dev/null || true
done
rm -f /etc/systemd/system/artcoin-testnet-miner.service /etc/systemd/system/artcoin-testnet-validator.service
[ -f /etc/caddy/Caddyfile ] && cp -p /etc/caddy/Caddyfile /root/Caddyfile.keep
rm -rf "$APP" /var/backups/artcoin /root/upd /root/upd* /root/testnet_data.old-*
rm -rf /var/lib/artcoin-analytics/analytics.db* /var/lib/artcoin-analytics/out
systemctl daemon-reload

echo "== 2/6 fresh install (deploy/vps_setup.sh from the zip)"
SETUP="$(mktemp -d)"
unzip -q "$ZIP" -d "$SETUP"
VS="$(find "$SETUP" -path '*/deploy/vps_setup.sh' | head -n 1)"
[ -n "$VS" ] || { echo "deploy/vps_setup.sh is not in $ZIP" >&2; exit 1; }
bash "$VS" "$ZIP"
rm -rf "$SETUP"

echo "== 3/6 Caddy config back"
if [ -f /root/Caddyfile.keep ]; then
    cp -p /root/Caddyfile.keep /etc/caddy/Caddyfile
    caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy
fi
mkdir -p /var/lib/artcoin-analytics && chown artcoin:artcoin /var/lib/artcoin-analytics

echo "== 4/6 genesis miner wallet"
install -d -o artcoin -g artcoin -m 700 "$APP/wallets"
install -o artcoin -g artcoin -m 600 "$WTMP" "$APP/wallets/genesis_miner.json"
rm -f "$WTMP" "$ZTMP"

echo "== 5/6 miner + validator services"
cat > /etc/systemd/system/artcoin-testnet-miner.service <<UNIT
[Unit]
Description=ArtCoin testnet genesis miner (on the seed)
After=artcoin-testnet.service
Requires=artcoin-testnet.service

[Service]
User=artcoin
Group=artcoin
WorkingDirectory=$APP
ExecStart=$APP/venv/bin/python -u $APP/artcoin/miner/standalone.py --wallet $APP/wallets/genesis_miner.json --node http://127.0.0.1:5001 --workers 1
Restart=always
RestartSec=10
Nice=15
CPUQuota=60%
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$APP/wallets
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/artcoin-testnet-validator.service <<UNIT
[Unit]
Description=ArtCoin testnet validator (attests with the genesis miner wallet)
After=artcoin-testnet.service
Requires=artcoin-testnet.service

[Service]
User=artcoin
Group=artcoin
WorkingDirectory=$APP
ExecStart=$APP/venv/bin/python -u -m artcoin.validator.standalone attest --wallet $APP/wallets/genesis_miner.json --node http://127.0.0.1:5001
Restart=always
RestartSec=10
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$APP/wallets
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now artcoin-testnet-miner artcoin-testnet-validator

echo "== 6/6 checks"
sleep 20
for s in artcoin-testnet artcoin-testnet-miner artcoin-testnet-validator; do printf '%-28s %s\n' "$s" "$(systemctl is-active $s)"; done
curl -s localhost:5001/stats | python3 -c 'import json,sys;d=json.load(sys.stdin);print("height", d["height"], "rules ok")'
ufw status | grep -E '6001|80|443' || true
echo
echo "Logs:  journalctl -u artcoin-testnet-miner -f   |   journalctl -u artcoin-testnet-validator -f"
echo "At block 1000 register the validator once (answer y):"
echo "  sudo -u artcoin $APP/venv/bin/python -m artcoin.validator.standalone register --wallet $APP/wallets/genesis_miner.json --node http://127.0.0.1:5001 --name genesis"
