#!/usr/bin/env bash
# Regenerate every golden vector (docs/*.json and artcoin-rs/vectors) after a genesis or rule change. The order matters: the
# pool and message vectors replay golden_chain_a.json. Afterwards: cargo test in artcoin-rs, then the Python tests.
set -euo pipefail
cd "$(dirname "$0")/.."
g() { echo "== $*"; python3 "tools/$1.py" "${@:2}" >/dev/null; }
g gen_golden_chain
g gen_golden_chain attest
g gen_golden_chain claimcap
for s in asset_golden asset_fuzz_golden fair_golden fork_scenarios gov_golden ilock_golden maturity_golden shield_golden spool_golden spool_queue_golden; do g "gen_$s"; done
g gen_asset_fuzz_golden 11
g gen_asset_fuzz_golden 21 500 wide
g gen_ilock_golden --proof
g gen_ilock_golden --v17
for s in pool_vectors wire_vectors proto_vectors consensus_vectors poaw_vectors; do g "gen_$s"; done
echo "vectors regenerated"
