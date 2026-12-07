# ArtCoin miner

`miner.py` (in the release: `artcoin-miner-<ver>.zip`) mines against any ArtCoin node over its REST API. It needs no
chain data: the node gives it a block template, the miner searches for a valid hash and sends the block back.

## Install
```sh
python3 -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt                    # requests, ecdsa, mnemonic
```

## Mine
```sh
python miner.py --new --wallet my_wallet.json --node http://seed1.artcoin.network     # first time: creates a wallet
python miner.py --wallet my_wallet.json --node http://seed1.artcoin.network --workers 4
```
| Option | Meaning |
|---|---|
| `--wallet FILE` | the wallet that receives the rewards |
| `--new` | create a new wallet (write down the 12 words it prints) |
| `--restore` | restore a wallet from its recovery phrase |
| `--node URL[,URL]` | node(s) to mine against; several give failover |
| `--workers N` | CPU cores to use |

Set `ARTCOIN_SIGNAL=<proposal id>` to signal for a governance proposal in the blocks you mine.

Each block pays 50 ART plus fees and its ArtNFT to your address. Newly mined ART can be spent after 100 blocks.
While the node is still downloading the chain it answers "Node is not synced yet"; the miner waits and starts by itself.
Running your own node (`artcoin-node`) and pointing the miner at `http://localhost:5001` means you verify every block yourself.
