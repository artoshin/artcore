# artcoin-rs

A second, independent implementation of the ArtCoin consensus rules, plus a node, in Rust.

- `primitives/` `crypto/` — encodings, hashes, secp256k1, address and transaction formats
- `consensus/` — block and transaction rules, Proof of Art-Work, registry, ChainLocks, governance, assets, privacy
- `store/` — chain storage · `net/` — P2P protocol engine · `node/` — the node binary · `py/` — Python bindings
- `vectors/` — copies of the golden vectors in `../docs`

```sh
cargo test --workspace --exclude artcoin-py
cargo run --release -p artcoin-node -- --help
```
Every golden vector is replayed against the Python reference; any difference is a bug in one of them.
