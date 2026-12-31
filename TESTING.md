# Testing ArtCore

## Python (consensus reference, node, wallet, CLI)
```
pip install -r requirements-dev.txt
python3 -m pytest -q                      # a few minutes, over a thousand tests
```
The browser-side tests (web wallet and explorer in jsdom) are skipped unless jsdom is installed:
```
mkdir /tmp/jsd && cd /tmp/jsd && npm init -y && npm install jsdom
JSDOM_PATH=/tmp/jsd/node_modules python3 -m pytest -q
```

## Rust (second implementation of the consensus rules, node)
```
cd artcoin-rs
cargo test --workspace --exclude artcoin-py          # Rust 1.75+; replays every golden vector in docs/
```
Python <-> Rust parity tests need the extension module:
```
cd artcoin-rs/py && maturin build --release && pip install ../target/wheels/artcoin_core-*.whl
cd ../.. && python3 -m pytest -q test_rust_parity.py test_rust_interop.py
```

## Golden vectors
`docs/*.json` hold block-by-block verdicts that both implementations must reproduce. They are produced by the generators
in `tools/gen_*.py`; regenerate them only together with a deliberate consensus change, and run both test suites.

## A local network
`local_testnet/local_testnet.py` starts several nodes on one machine. For a public testnet node see `deploy/`.
