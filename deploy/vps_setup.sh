#!/usr/bin/env bash
# ArtCoin — one-shot setup of the central TESTNET server (fresh Ubuntu 24.04).
#
#   sudo bash vps_setup.sh /path/to/artcoin_project_full.zip [your.domain.com]        # testnet
#   sudo NETWORK=mainnet bash vps_setup.sh /path/to/artcoin_project_full.zip my.domain  # mainnet (domain required)
#
# What it does (read it first -- it is short):
#   1. installs python, ufw, sqlite3, Caddy; adds a 2 GB swap file if there is none
#   2. creates the unprivileged user `artcoin`, unpacks the code into /opt/artcoin,
#      builds the virtualenv, installs the dependencies
#   3. firewall: ssh (22), http (80), https (443) and the P2P port (6001 testnet / 6000 mainnet) that other nodes
#      sync from. The REST port (5001 / 5000) stays closed -- Caddy is the only way to the API.
#   4. installs + starts the systemd service (artcoin-testnet / artcoin-mainnet; restarts on crash/reboot)
#   5. installs Caddy's config (HTTPS when you pass a domain, plain HTTP otherwise)
#   6. cron: a consistent chain.db backup every 30 minutes
#
# Copy an existing chain first if you have one (see docs/01-vps-deploy.md, step 6),
# or just run it: the node then starts a brand-new chain from block 0.
set -euo pipefail

ZIP="${1:?usage: sudo [NETWORK=mainnet] bash vps_setup.sh <project zip> [domain]}"
DOMAIN="${2:-}"
APP=/opt/artcoin
NETWORK="${NETWORK:-testnet}"
case "$NETWORK" in
    testnet) SERVICE=artcoin-testnet; PORT=5001; DATA_SUBDIR=testnet_data ;;
    mainnet) SERVICE=artcoin-mainnet; PORT=5000; DATA_SUBDIR=data
             [ -n "$DOMAIN" ] || { echo "mainnet requires a domain (HTTPS): pass it as the 2nd argument" >&2; exit 1; } ;;
    *) echo "NETWORK must be testnet or mainnet" >&2; exit 1 ;;
esac
echo "Network: $NETWORK  service: $SERVICE  REST port (localhost only): $PORT  data: $APP/$DATA_SUBDIR"
[ "$(id -u)" = 0 ] || { echo "run as root: sudo bash $0 ..." >&2; exit 1; }
[ -f "$ZIP" ] || { echo "zip not found: $ZIP" >&2; exit 1; }

echo "== 1/6 packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv python3-pip unzip rsync ufw sqlite3 curl gnupg minisign \
                   debian-keyring debian-archive-keyring apt-transport-https build-essential
if ! command -v caddy >/dev/null; then
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
        | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
        > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -y
    apt-get install -y caddy
fi
if [ "$(swapon --show --noheadings | wc -l)" = 0 ]; then
    fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
    grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# (M5) the FIRST install verifies the release too (it used not to: only update.sh did). The public key comes from the
# project, out of band: download release.pub from the website AND from GitHub, check that both are the same, and pass
# its path. ARTCOIN_ALLOW_UNSIGNED=1 skips the check (testnet / dev only).
PUB="${ARTCOIN_RELEASE_PUBKEY:-}"
if [ "${ARTCOIN_ALLOW_UNSIGNED:-0}" != "1" ]; then
    [ -n "$PUB" ] && [ -f "$PUB" ] || { echo "set ARTCOIN_RELEASE_PUBKEY=/path/to/release.pub (from the website and GitHub, compared), or ARTCOIN_ALLOW_UNSIGNED=1 for a test install" >&2; exit 1; }
    [ -f "$ZIP.minisig" ] || { echo "no signature $ZIP.minisig next to the zip: refusing an unsigned release" >&2; exit 1; }
    minisign -Vm "$ZIP" -p "$PUB" -x "$ZIP.minisig" || { echo "BAD SIGNATURE on $ZIP: not installing" >&2; exit 1; }
else
    echo "WARNING: ARTCOIN_ALLOW_UNSIGNED=1 -- installing a release WITHOUT verifying its signature"
fi

echo "== 2/6 user + code"
id artcoin >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin artcoin
mkdir -p "$APP"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
unzip -q "$ZIP" -d "$TMP"
SRC="$TMP/project"; [ -d "$SRC" ] || SRC="$TMP"
# a release / GitHub zip holds one top folder (artcore-1.01/): use it
if [ ! -f "$SRC/cli.py" ]; then
    one="$(find "$TMP" -mindepth 1 -maxdepth 1 -type d)"
    [ "$(printf '%s\n' "$one" | wc -l)" = 1 ] && [ -f "$one/cli.py" ] && SRC="$one"
fi
[ -f "$SRC/cli.py" ] || { echo "no cli.py in $ZIP: not an ArtCoin source zip" >&2; exit 1; }
rsync -a --exclude /testnet_data --exclude /data "$SRC"/ "$APP"/
# the verified key becomes the one update.sh checks every later release against
[ -n "$PUB" ] && [ -f "$PUB" ] && mkdir -p "$APP/deploy" && cp "$PUB" "$APP/deploy/release.pub"
mkdir -p "$APP/$DATA_SUBDIR" /var/backups/artcoin
python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install -q --upgrade pip
"$APP/venv/bin/pip" install -q --require-hashes -r "$APP/requirements.lock"   # hashed, pinned (requirements.lock)
# code: root (read-only for the services); data and backups: artcoin (see deploy/update.sh)
chown -R --no-dereference root:root "$APP"; chmod -R go-w "$APP"
chown -R artcoin:artcoin "$APP/$DATA_SUBDIR" /var/backups/artcoin

echo "== 3/6 firewall (ssh, http, https and the P2P port)"
ufw --force reset >/dev/null
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp comment 'ssh'
ufw allow 80/tcp comment 'http (caddy)'
ufw allow 443/tcp comment 'https (caddy)'
ufw allow "$((PORT + 1000))"/tcp comment 'artcoin p2p (other nodes sync from this one)'
ufw --force enable
ufw status verbose

echo "== 4/6 systemd service"
cp "$APP/deploy/$SERVICE.service" "/etc/systemd/system/$SERVICE.service"
systemctl daemon-reload
systemctl enable --now "$SERVICE"

echo "== 5/6 Caddy"
if [ -n "$DOMAIN" ]; then
    sed -e "s/testnet.example.com/$DOMAIN/" -e "s/127.0.0.1:5001/127.0.0.1:$PORT/" "$APP/deploy/Caddyfile.testnet" \
        | awk '/^# ---- B\)/{exit} {print}' > /etc/caddy/Caddyfile
else
    # no domain: plain HTTP on :80 (block B, un-commented)
    awk '/^# ---- B\)/{f=1; next} f' "$APP/deploy/Caddyfile.testnet" \
        | sed -e '/^# (Remove/d' -e '/^# Everything on/d' -e '/^# not encrypted/d' \
              -e '/^#$/d' -e 's/^# \{0,1\}//' -e "s/127.0.0.1:5001/127.0.0.1:$PORT/" > /etc/caddy/Caddyfile
fi
caddy validate --config /etc/caddy/Caddyfile
systemctl reload caddy || systemctl restart caddy

echo "== 6/6 backups (every 30 min)"
cat > /etc/cron.d/artcoin-backup <<CRON
ARTCOIN_DATA_DIR=$APP/$DATA_SUBDIR
*/30 * * * * artcoin $APP/deploy/backup_chain_db.sh >> /var/log/artcoin-backup.log 2>&1
CRON
chmod 644 /etc/cron.d/artcoin-backup
touch /var/log/artcoin-backup.log && chown artcoin:artcoin /var/log/artcoin-backup.log

sleep 4
echo
echo "== done. Checks:"
systemctl is-active "$SERVICE"
curl -s "localhost:$PORT/stats" | head -c 200; echo
echo "From your own computer:   curl http://${DOMAIN:-<server-ip>}/stats"
