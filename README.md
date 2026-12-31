# ArtCore

**ArtCore** is the reference implementation of **ArtCoin**, a peer-to-peer electronic cash system in which every mined
block also paints a unique 16×16 artwork (an *ArtNFT*).

- Proof of work (SHA-256, ASERT difficulty, one block every 10 minutes)
- **Proof of Art-Work**: each block hash becomes a picture, scored with integer math for symmetry, entropy, balance and
  harmony; the score sets the rarity (Common → Mythic)
- 21,000,000 ART maximum, 50 ART per block, halving every 210,000 blocks, no pre-mine
- Validators stake ART and lock ArtNFTs, sign blocks and seal them with **ChainLocks**; they share half of every reward
- On-chain governance: stake votes plus miner signalling switch features on
- ArtNames (`name.art`) from block 3,282; ArtNFT transfers from block 6,562
- Native assets from block 52,500 (tokens, NFT collections, marketplace, order book, liquidity pools, multisig, vesting, HTLC)
- Optional privacy (shield pool, private staking) from block 210,000, only if governance approves

White paper: [docs/whitepaper/artcoin.pdf](docs/whitepaper/artcoin.pdf)

Building on ArtCoin (tokens, NFT collections, the market, the REST API): [docs/developers/](docs/developers/README.md)

## Downloads

Ready-to-use packages are attached to every [release](https://github.com/artoshin/artcore/releases):

| Package | For | Contents |
|---|---|---|
| `artcoin-node-<ver>.zip` | running a full node, mining with it, validating | the node, REST API, web wallet, validator tools, attester |
| `artcoin-miner-<ver>.zip` | mining against any node | one file: `miner.py` |
| `artcoin-wallet-extension-<ver>.zip` | Chrome / Brave / Edge | the browser extension (load unpacked) |
| `artcoin_core-*.whl` | faster mining (optional) | the compiled search for Linux x86-64, Python 3.9+: `pip install` it next to the miner |
| `SHA256SUMS` | verifying downloads | `sha256sum -c SHA256SUMS` |

## Quick start

Requirements: Python 3.10+.

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

python cli.py wallet my_wallet.json                    # create a wallet (encrypted; write down the 12 words)
python cli.py node --payout <your ART1... address>      # a node that also mines; --no-mine: only verify and relay
```

The node finds the network by itself (`node1.artcoin.network`), downloads the chain and then starts to mine. The REST API is
at http://localhost:5000 and the web wallet at http://localhost:5000/wallet. **Testnet** (its coins are worthless, it can be
reset): `python cli.py node --testnet --peer seed1.artcoin.network:5001 --payout <address>`, REST port 5001. See
[`artcoin/README.md`](artcoin/README.md) for every command, [`artcoin/miner/README.md`](artcoin/miner/README.md) for
mining and [`artcoin/validator/README.md`](artcoin/validator/README.md) for validators (in the node package:
`python -m artcoin.validator.standalone ...`).

## Repository layout

```
artcoin/            the node: consensus, chain, P2P, REST API, wallet, miner, validator (Python)
artcoin-rs/         a second implementation of the consensus rules and a node in Rust, checked against the same vectors
wallet/             the web wallet (one self-contained HTML file)
apps/
  wallet-extension/ the Chrome extension (built from the web wallet)
deploy/             systemd units, Caddy configs, server setup and backup scripts
docs/               specifications, golden test vectors, white paper
tools/              vector generators, release packaging and signing, audits
cli.py              command-line entry point (node, wallet, send, ...)
test_*.py           the test suite (over a thousand tests)
```

## Building and testing

See [TESTING.md](TESTING.md). In short: `pip install -r requirements-dev.txt && python3 -m pytest -q`, and
`cargo test --workspace --exclude artcoin-py` in `artcoin-rs/`. Release packages are built with
`python3 tools/build_packages.py` and signed with `tools/sign_release.sh`.

## Contributing

ArtCoin has no company and no owner. Anyone can review the code, run a testnet node, report problems and propose
changes. Protocol changes that affect consensus need both implementations and the golden vectors updated together.
Report security issues privately through GitHub's private vulnerability reporting, not in public issues: see [SECURITY.md](SECURITY.md).

## Important notice

ArtCoin is experimental open-source software with **no promise of value**: there is no company, no token sale and no
investment. The code has not been audited by an independent firm. You hold your own keys and transactions cannot be
reversed; the project will never ask for your recovery phrase. It is not intended for anyone in a country or on a list
under comprehensive sanctions, and you are responsible for following the law where you are. Read
[DISCLAIMER.md](DISCLAIMER.md) before using it.

## License

MIT — see [LICENSE](LICENSE). Testnet coins have no value.
