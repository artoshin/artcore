#!/usr/bin/env bash
# One command to prove the Rust core still matches the Python reference.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 tools/gen_poaw_vectors.py >/dev/null
python3 tools/gen_consensus_vectors.py >/dev/null
python3 tools/gen_golden_chain.py >/dev/null
python3 tools/gen_fork_scenarios.py >/dev/null
python3 tools/gen_pool_vectors.py >/dev/null
python3 tools/gen_asset_golden.py >/dev/null                  # every native asset action + 28 invalid blocks
python3 tools/gen_asset_fuzz_golden.py 7 500 >/dev/null       # differential fuzz of the asset rules (two seeds)
python3 tools/gen_asset_fuzz_golden.py 11 500 >/dev/null
python3 tools/gen_wire_vectors.py >/dev/null
python3 tools/gen_proto_vectors.py >/dev/null 2>&1
git diff --quiet -- docs/*.json 2>/dev/null || \
  echo "NOTE: vectors changed -- review and commit them together with the rule change"
(cd artcoin-rs && cargo test --workspace)
(cd artcoin-rs/py && maturin build --release -o ../target/wheels >/dev/null)
pip install --force-reinstall --break-system-packages -q artcoin-rs/target/wheels/artcoin_core-*.whl
(cd artcoin-rs && cargo build --release -p artcoin-node)
python3 -m pytest test_rust_parity.py test_state_hash.py test_consensus_pins.py test_rust_interop.py -q
