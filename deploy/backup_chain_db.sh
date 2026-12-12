#!/usr/bin/env bash
# ArtCoin — consistent backup of the node's chain.db (safe while the node runs).
#
# Uses SQLite's online-backup API, so the copy is a valid database even if a
# block is being written at that moment (a plain `cp` of a live chain.db can
# be torn). Keeps the newest $ARTCOIN_BACKUP_KEEP copies; optionally uploads the
# newest one with rclone (S3, Backblaze, Storj ... -- run `rclone config` once).
#
#   ARTCOIN_DATA_DIR       default: auto-detect /opt/artcoin/data or /opt/artcoin/testnet_data
#   ARTCOIN_BACKUP_DIR     default /var/backups/artcoin
#   ARTCOIN_BACKUP_KEEP    default 48 (two days of half-hourly copies)
#   ARTCOIN_BACKUP_REMOTE  optional rclone target, e.g. storj:artcoin-backups
#
# Cron (installed by deploy/vps_setup.sh):  */30 * * * *  deploy/backup_chain_db.sh
#
# RESTORE (testnet shown; mainnet: artcoin-mainnet and /opt/artcoin/data):
#          sudo systemctl stop artcoin-testnet
#          gunzip -c /var/backups/artcoin/chain-<time>.db.gz | sudo -u artcoin tee /opt/artcoin/testnet_data/chain.db >/dev/null
#          sudo rm -f /opt/artcoin/testnet_data/chain.db-wal /opt/artcoin/testnet_data/chain.db-shm
#          sudo systemctl start artcoin-testnet
set -euo pipefail

DATA_DIR="${ARTCOIN_DATA_DIR:-}"
if [ -z "$DATA_DIR" ]; then                       # auto-detect: mainnet data/ or testnet_data/
    for d in /opt/artcoin/data /opt/artcoin/testnet_data; do
        [ -f "$d/chain.db" ] && DATA_DIR="$d" && break
    done
fi
DATA_DIR="${DATA_DIR:-/opt/artcoin/testnet_data}"
DEST="${ARTCOIN_BACKUP_DIR:-/var/backups/artcoin}"
KEEP="${ARTCOIN_BACKUP_KEEP:-48}"
REMOTE="${ARTCOIN_BACKUP_REMOTE:-}"
SRC="$DATA_DIR/chain.db"
TS="$(date -u +%Y%m%dT%H%M%SZ)"

[ -f "$SRC" ] || { echo "[$TS] $SRC not found -- nothing to back up" >&2; exit 1; }
mkdir -p "$DEST"
TMP="$DEST/.chain-$TS.db"
trap 'rm -f "$TMP"' EXIT

python3 - "$SRC" "$TMP" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)          # online backup: consistent snapshot
dst.close(); src.close()
PY

OUT="$DEST/chain-$TS.db.gz"
gzip -c "$TMP" > "$OUT"
echo "[$TS] backup written: $OUT ($(du -h "$OUT" | cut -f1))"

# keep only the newest $KEEP backups
ls -1t "$DEST"/chain-*.db.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm -f

if [ -n "$REMOTE" ]; then
    rclone copyto "$OUT" "$REMOTE/chain-latest.db.gz"
    rclone copyto "$OUT" "$REMOTE/snapshots/chain-$TS.db.gz"
    rclone delete --min-age 30d "$REMOTE/snapshots/" || true
    echo "[$TS] uploaded to $REMOTE"
fi
