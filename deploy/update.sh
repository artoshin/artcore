#!/usr/bin/env bash
# Upgrade the code on the server without touching the chain.
#   sudo /opt/artcoin/deploy/update.sh /path/to/artcoin_project_full.zip [--with-explorer]
# Takes a backup, stops the node, replaces the code (the chain data, the virtualenv
# and -- unless --with-explorer -- YOUR explorer page are kept), updates the
# dependencies and starts the node again. Works for testnet and mainnet.
#
# The explorer page (artcoin/explorer/templates/index.html) is skipped on purpose:
# if you run your own customised explorer, an update must not replace it with the
# one shipped in the zip.
set -euo pipefail
ZIP="${1:?usage: update.sh <project zip> [--with-explorer]}"
WITH_EXPLORER="${2:-}"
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
EXCL=(--exclude /testnet_data --exclude /data --exclude /venv)
[ "$WITH_EXPLORER" = "--with-explorer" ] || EXCL+=(--exclude /artcoin/explorer/templates/index.html)
rsync -a "${EXCL[@]}" "$SRC"/ "$APP"/
chown -R artcoin:artcoin "$APP" --no-dereference
# (M5) exact, hash-checked versions (requirements.lock), never the open ranges of requirements.txt
"$APP/venv/bin/pip" install -q --require-hashes -r "$APP/requirements.lock"
cp "$APP/deploy/$SERVICE.service" "/etc/systemd/system/$SERVICE.service"
systemctl daemon-reload
systemctl start "$SERVICE"
sleep 3
systemctl --no-pager --lines=5 status "$SERVICE" || true
curl -s "localhost:$PORT/stats" | head -c 200; echo
