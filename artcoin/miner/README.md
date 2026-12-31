# ArtCoin miner

`miner.py` (in the release: `artcoin-miner-<ver>.zip`) mines against any ArtCoin node over its REST API. It needs no
chain data: the node gives it a block template, the miner searches for a valid hash and sends the block back.

## Install
```sh
python3 -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt                    # requests, ecdsa, mnemonic
```

## Mine
Mining needs only your **address**, never your seed phrase or private key. Copy the address from your ArtCoin Wallet
(browser extension or web wallet), then:
```sh
python miner.py --address ART1… --node https://node1.artcoin.network --workers 4
```
That is all: this miner stores no chain, so there is nothing to download or to sync. It prints `ArtCoin 1.01 · mainnet ·
block N` and starts on block N + 1. (Testnet: `--node https://seed1.artcoin.network`.)

Nothing secret is stored on the computer that mines: if it (or the VPS) is ever compromised, your rewards are safe,
because they are in a wallet whose key is somewhere else. This is the recommended way to mine, at home or on a server.

Prefer a wallet file on this machine (to spend from it here with the command-line tools)? Create one instead:
```sh
python miner.py --new --wallet my_wallet.json --node https://node1.artcoin.network     # first time: write down the 12 words
python miner.py --wallet my_wallet.json --node https://node1.artcoin.network --workers 4
```
The file then holds the key and the seed phrase in plain text: keep it readable by you only (`chmod 600`) and never
copy it to a server you do not control.

| Option | Meaning |
|---|---|
| `--address ART1…` | mine to this address; no wallet file, no key on this machine (also `--payout`) |
| `--wallet FILE` | mine to the wallet in this file |
| `--new` | create a new wallet file (write down the 12 words it prints) |
| `--restore` | restore a wallet file from its recovery phrase |
| `--node URL[,URL]` | node(s) to mine against; several give failover |
| `--pool HOST:PORT` | mine for a pool instead of a node (works with `--address`) |
| `--workers N` | CPU cores to use |

Set `ARTCOIN_SIGNAL=<proposal id>` to signal for a governance proposal in the blocks you mine.

The miner asks the node for a fresh block every 30 seconds and checks for a newer tip every 5; the search itself does
not pause. Before it searches it checks that the block pays **your** address (the reward, the ArtNFT and the header that
commits to them). If a node sends a block that pays somebody else, the miner says so in red and uses the next node in
`--node`. Reach a node on the internet over `https://` only: on plain `http://` anybody on the way can interfere.

**Faster:** with the compiled search installed the same cores do more work: about three times as much on a processor with SHA
instructions (`grep -c sha_ni /proc/cpuinfo` is not 0), about a third more on one without. The line `Search :` at the start
says which one is used. Linux on x86-64: download `artcoin_core-*.whl` from the same release and `pip install artcoin_core-*.whl`.
Other systems build it once from the source code (needs [Rust](https://rustup.rs)):
`pip install maturin && cd artcoin-rs/py && maturin build --release && pip install ../target/wheels/artcoin_core-*.whl`.

Each block pays its miner the block reward plus fees, and its ArtNFT, to your address: 50 ART until block 1,000, then
half of it (25 ART) while validators are active, the other half going to the validators. It halves every 210,000
blocks. Newly mined ART can be spent after 100 blocks.
While the node is still downloading the chain it answers "Node is not synced yet"; the miner waits and starts by itself.
Once a day the miner looks whether a newer version is out (`https://artcoin.network/version.json`) and says so; it installs
nothing. A red `UPDATE REQUIRED before block N` means: without the new version your blocks will not count from there on.
Running your own node (`artcoin-node`, started with `--no-mine`) and pointing the miner at `http://localhost:5000` means you verify every block yourself.
