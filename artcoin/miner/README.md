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
python miner.py --address ART1… --node http://seed1.artcoin.network --workers 4
```
Nothing secret is stored on the computer that mines: if it (or the VPS) is ever compromised, your rewards are safe,
because they are in a wallet whose key is somewhere else. This is the recommended way to mine, at home or on a server.

Prefer a wallet file on this machine (to spend from it here with the command-line tools)? Create one instead:
```sh
python miner.py --new --wallet my_wallet.json --node http://seed1.artcoin.network     # first time: write down the 12 words
python miner.py --wallet my_wallet.json --node http://seed1.artcoin.network --workers 4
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

Each block pays its miner the block reward plus fees, and its ArtNFT, to your address: 50 ART until block 1,000, then
half of it (25 ART) while validators are active, the other half going to the validators. It halves every 210,000
blocks. Newly mined ART can be spent after 100 blocks.
While the node is still downloading the chain it answers "Node is not synced yet"; the miner waits and starts by itself.
Running your own node (`artcoin-node`) and pointing the miner at `http://localhost:5001` means you verify every block yourself.
