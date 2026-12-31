#!/usr/bin/env bash
# Upgrade the code on the server without touching the chain.
#   sudo /opt/artcoin/deploy/update.sh /path/to/artcore.zip
# Takes a backup, stops the node, replaces the code (the chain data and the virtualenv
# are kept), updates the dependencies and starts the node again. Works for testnet and mainnet.
set -euo pipefail
ZIP="${1:?usage: update.sh <project zip>}"
APP=/opt/artcoin
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)" >&2; exit 1; }

# (M5) only SIGNED releases are installed. The release manager signs every zip with minisign (tools/sign_release.sh);
# the public key is deploy/release.pub (shipped with the first install, compare it with the published one ONCE, out of band).
# A zip without a valid signature next to it (<zip>.minisig) is refused. ARTCOIN_ALLOW_UNSIGNED=1 overrides (testnet / dev only).
PUB="${ARTCOIN_RELEASE_PUBKEY:-$APP/deploy/release.pub}"
if [ "${ARTCOIN_ALLOW_UNSIGNED:-0}" != "1" ]; then
    command -v minisign >/dev/null || { echo "minisign is required to verify the release (apt install minisign)" >&2; exit 1; }
    [ -f "$PUB" ] || { echo "no release public key at $PUB: refusing an unverified update" >&2; exit 1; }
    [ -f "$ZIP.minisig" ] || { echo "no signature $ZIP.minisig: refusing an unsigned release" >&2; exit 1; }
    minisign -Vm "$ZIP" -p "$PUB" -x "$ZIP.minisig" || { echo "BAD SIGNATURE on $ZIP: not installing" >&2; exit 1; }
else
    echo "WARNING: ARTCOIN_ALLOW_UNSIGNED=1 -- installing a release WITHOUT verifying its signature"
fi

SERVICE="${ARTCOIN_SERVICE:-}"
if [ -z "$SERVICE" ]; then
    for s in artcoin-mainnet artcoin-testnet; do
        systemctl is-enabled "$s" >/dev/null 2>&1 && SERVICE="$s" && break
    done
fi
[ -n "$SERVICE" ] || { echo "no artcoin-mainnet / artcoin-testnet service found" >&2; exit 1; }
PORT="$(grep -oP 'ARTCOIN_PORT=\K[0-9]+' "/etc/systemd/system/$SERVICE.service" || echo 5001)"
echo "updating service $SERVICE (REST on localhost:$PORT)"

"$APP/deploy/backup_chain_db.sh" || echo "WARNING: backup failed -- continuing"
systemctl stop "$SERVICE"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
unzip -q "$ZIP" -d "$TMP"
SRC="$TMP/project"; [ -d "$SRC" ] || SRC="$TMP"
# a release zip (artcore-<ver>.zip) holds one top-level folder: use its contents, not the folder itself
if [ "$SRC" = "$TMP" ] && [ "$(ls -A "$TMP" | wc -l)" = 1 ] && [ -d "$TMP/$(ls -A "$TMP")" ]; then SRC="$TMP/$(ls -A "$TMP")"; fi
[ -f "$SRC/cli.py" ] || { echo "no cli.py in $ZIP: not an ArtCore project zip" >&2; systemctl start "$SERVICE"; exit 1; }
EXCL=(--exclude /testnet_data --exclude /data --exclude /venv)
rsync -a "${EXCL[@]}" "$SRC"/ "$APP"/
# The CODE belongs to root, only the data belongs to artcoin. It used to be chowned to artcoin as a whole, and this script
# (as root) then ran backup_chain_db.sh and venv/bin/pip from that tree: whoever got the artcoin account could replace
# them (or deploy/release.pub) and be root at the next update. The services run as artcoin and write only to their
# ReadWritePaths (the data folders), so they need no write access to the code.
for f in "$APP"/* "$APP"/.[!.]*; do
    [ -e "$f" ] || continue
    case "$(basename "$f")" in testnet_data|data|wallets) ;; *) chown -R --no-dereference root:root "$f"; chmod -R go-w "$f" ;; esac
done
chown root:root "$APP"; chmod 755 "$APP"
for d in testnet_data data wallets; do
    [ -e "$APP/$d" ] && chown -R --no-dereference artcoin:artcoin "$APP/$d"
done
[ -d "$APP/wallets" ] && chmod 700 "$APP/wallets" && find "$APP/wallets" -type f -exec chmod 600 {} +
# (M5) exact, hash-checked versions (requirements.lock), never the open ranges of requirements.txt
"$APP/venv/bin/pip" install -q --require-hashes -r "$APP/requirements.lock"
cp "$APP/deploy/$SERVICE.service" "/etc/systemd/system/$SERVICE.service"
systemctl daemon-reload
# the unit's sandbox (ReadWritePaths) needs the data folder to exist, also after it was moved away for a fresh start
for d in $(grep -oP '^ReadWritePaths=\K.*' "/etc/systemd/system/$SERVICE.service" | tr ' ' '\n'); do
    case "$d" in "$APP"/*) mkdir -p "$d" && chown artcoin:artcoin "$d" ;; esac
done
systemctl start "$SERVICE"
sleep 3
systemctl --no-pager --lines=5 status "$SERVICE" || true
curl -s "localhost:$PORT/stats" | head -c 200; echo
