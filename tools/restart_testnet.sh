#!/usr/bin/env bash
# Archive a testnet data directory and start a fresh one (docs/19-testnet-restart.md). Never deletes anything.
#   tools/restart_testnet.sh testnet_data
set -euo pipefail
DIR=${1:?data directory, e.g. testnet_data}
[ -d "$DIR" ] || { echo "no such directory: $DIR"; exit 1; }
STAMP=$(date -u +%Y%m%d-%H%M%S)
OLD="${DIR%/}.old-$STAMP"
mv "$DIR" "$OLD" && mkdir -p "$DIR"
echo "archived -> $OLD ; fresh empty $DIR"
cd "$(dirname "$0")/.."
ARTCOIN_NO_RUST=1 python3 - <<'P'
import sys; sys.path.insert(0, ".")
from artcoin.core.blockchain import Blockchain
b = Blockchain(testnet=True)
print("new testnet chain id:", b.chain_id, "\ngenesis:", b.chain[0].hash)
P
echo "Stop/start order: seed first, then the other nodes. Old nodes with the previous database will refuse this chain."
