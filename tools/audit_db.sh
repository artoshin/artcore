#!/usr/bin/env bash
# Audit a database written by an OLDER Python node: both implementations replay it accepting each block's own
# difficulty, stop at the first block the current rules reject, and must agree on every state_hash checkpoint.
#   tools/audit_db.sh /path/chain.db [INITIAL_DIFFICULTY used by that chain, default 26]
# NOTE: the testnet genesis now carries a tag, so a database written  (the audited one) is refused by this
# version. Run this audit with the archive that matches that database (result recorded in docs/16-rust-core.md).
set -euo pipefail
cd "$(dirname "$0")/.."
DB=${1:?chain.db}; INIT=${2:-26}; T=$(mktemp -d)
cp "$DB" "$T/chain.db"; for s in -wal -shm; do [ -f "$DB$s" ] && cp "$DB$s" "$T/chain.db$s"; done
python3 tools/export_params.py "$T/params.json" "$INIT"
python3 tools/audit_db.py "$T/chain.db" "$T/py.json" "$INIT" 1000
(cd artcoin-rs && cargo run -q --release -p artcoin-store --example audit_db -- "$T/chain.db" "$T/params.json" 1000 > "$T/rs.json")
python3 - "$T" <<'P'
import json, sys
t = sys.argv[1]; r = json.load(open(t + "/rs.json")); p = json.load(open(t + "/py.json"))
print("rust  :", r["height"], r["failure"]); print("python:", p["height"], p["failure"])
ok = r["height"] == p["height"] and r["checkpoints"] == p["checkpoints"] and (r["failure"] is None) == (p["failure"] is None) \
     and (r["failure"] is None or r["failure"]["height"] == p["failure"]["height"])
print("checkpoints:", len(r["checkpoints"]), "->", "ALL MATCH" if ok else "MISMATCH"); sys.exit(0 if ok else 1)
P
