# ArtCoin node (`artcoin/`)

The full node: it validates and stores the chain, talks to other nodes over P2P, serves the REST API, the block explorer
and the web wallet, and can mine and attest as a validator.

## Install
```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt               # production: pip install --require-hashes -r requirements.lock
```

## Wallet
```sh
python cli.py wallet my_wallet.json           # new wallet, encrypted with a passphrase; prints 12 recovery words
python cli.py wallet my_wallet.json --words 24
python cli.py send --testnet --wallet my_wallet.json --to ART1... --amount 10
python cli.py send-nft --testnet --wallet my_wallet.json --to ART1... --nft <id>[,<id>...]
python cli.py rotate --testnet --wallet my_wallet.json         # move everything to a new key
```

## Run a node
```sh
python cli.py node --testnet --peer seed1.artcoin.network:5001 --payout ART1...   # mine to an address (no key on the server)
python cli.py node --testnet --peer seed1.artcoin.network:5001 --no-mine         # relay and verify only
```

A node that mines downloads the network's chain first: until no connected peer is ahead of it, its miner prints
`Mining paused: syncing: block N of M` and `/mine/candidate` answers `503`. A node given `--peer` (or seeds) never mines
without a connected peer; only a node started with no peer at all mines on its own.

| Option | Meaning |
|---|---|
| `--testnet` | testnet (REST 5001, P2P 6001); without it mainnet (REST 5000, P2P 6000) |
| `--port N` | REST port; P2P listens on N + 1000 |
| `--peer host:port` | a peer to connect to (repeatable). Also `ARTCOIN_SEEDS` and `seeds.txt` |
| `--payout ART1...` | mine to this address |
| `--no-mine` | do not mine |
| `--attest-wallet FILE` | attest blocks as a validator from inside the node |
| `--signal ID[,ID]` | signal for governance proposals in mined blocks |
| `--host 0.0.0.0` | bind the REST API to all interfaces (put a reverse proxy in front; see `deploy/`) |

The chain is stored in `testnet_data/` (or `mainnet_data/`) in the working directory.

Explorer: `http://localhost:5001/` · Wallet: `http://localhost:5001/wallet` · Statistics: `/stats`

## REST API (selection)
`/stats` `/chain?size=N` `/block/<height>` `/address/<addr>` `/fee` `/mempool` `/holders` `/validators` `/chainlock`
`/governance` `/nfts` `/tokens` `/collections` `/market/*` `/amm/*` `/network/map` · submit: `POST /tx/receive`.
Admin routes under `/node/*` answer only on localhost.

## Packages inside
`core/` consensus and chain · `network/` P2P, REST, seeds · `explorer/` · `wallet/` · `miner/` · `validator/` ·
`governance/` · `assets/` native assets · `pool/` private staking · `shield_cli.py` `spool_cli.py` `assets_cli.py` command-line tools.
