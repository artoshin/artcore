# 30 — Mining pool

Solo mining pays in lumps: with a small share of the hashrate a miner may wait days for a block. A pool lets many
miners share every block it finds in proportion to their work. ArtCoin ships a reference pool anybody can run
(`artcoin/pool/server.py`) and a pool mode in the standalone miner.

## What makes an ArtCoin pool different: the ArtNFT

Every block creates an ArtNFT for the address in the header field `miner`, and validators need ArtNFTs. A block's
ART reward goes to the coinbase output, which is a **separate** address. The pool asks the node for a template with
`GET /mine/candidate?miner=<pool>&payout=<pool>` and then puts each member's own address into `miner`: the ART of
every pool block is shared, and the ArtNFT goes straight to the member whose share completed the block. No consensus
rule changes for this; nodes always accepted a `miner` different from the coinbase address.

## Running the pool

```sh
python -m artcoin.pool.server --node http://127.0.0.1:5001 --wallet pool_wallet.json --new --testnet \
       --port 3333 --http-port 8080 --fee-bps 100 --min-payout 1
#   --new creates pool_wallet.json the first time, ENCRYPTED (you choose a passphrase; write the seed phrase down
#   offline); leave it out afterwards. Every start asks for the passphrase, or reads ARTCOIN_PASSPHRASE.
```

| Option | |
|---|---|
| `--node` | the pool's own synced node (keep it next to the pool) |
| `--wallet` | the pool wallet: the coinbase address, signs the `art_multisend` payouts |
| `--port` | the miners' port (stratum+tcp) |
| `--http-port` | JSON statistics on `GET /` (members, window, blocks, balances, payouts); 0 = off |
| `--fee-bps` | pool fee (100 = 1 %), stays in the pool wallet |
| `--min-payout` | ART a member must have earned before it is paid |
| `--testnet` | testnet coinbase maturity (5 blocks instead of 100) |
| `--state` | where balances and found blocks are kept (`pool_state.json`); back it up |

## Mining for a pool

```sh
python artcoin/miner/standalone.py --wallet miner_wallet.json --pool pool.example.org:3333 --rig rig1
```

The wallet's address is the user name: payouts go to it, and so do the ArtNFTs of the blocks it completes. No key
leaves the miner.

## Accounting

* **Shares.** The pool gives each connection an easier share target and adjusts it to about one share every 10 s.
  A share's weight is proportional to its difficulty. A share that also meets the block target is a block and is sent
  to the node at once. A share hash is credited once per tip, pool-wide: the same solution sent through several
  connections of one address, or under several job ids, counts once.
* **Limits.** At most 2,000 connections, 64 from one IP address; a miner that does not read a job within 10 s is
  disconnected (it cannot hold up the jobs of the others).
* **PPLNS.** A block's reward minus the pool fee is split over the newest shares worth two blocks of work. Pool hopping
  does not pay, and a member who stops is paid for its recent work by the next blocks.
* **Maturity.** A split becomes a balance once the block is `COINBASE_MATURITY` deep and still in the chain; an
  orphaned block pays nothing.
* **Payouts.** Every 10 minutes balances above `--min-payout` are paid with `art_multisend`, up to 100 members per
  transaction, one transaction at a time. It is signed and written to the state file (fsync) with the balances moved
  into it BEFORE it is sent; until it is 3 blocks deep the pool checks it and sends the same signed transaction again if
  the node lost it. A lost answer therefore never leads to a second payment, and a dropped transaction never to a lost
  one. If its nonce was used by another transaction of the pool wallet, it can never be mined: the balances come back.
* **Restarts.** Balances, blocks, the payout in flight and the PPLNS window are in the state file.

## Protocol

One JSON object per line over TCP (Stratum v1 style). The ArtCoin proof of work is
`sha256(prefix + decimal(nonce) + suffix)`, where prefix and suffix are the header JSON on both sides of the nonce, so
a job carries those two halves:

```
-> {"id":1,"method":"mining.subscribe","params":["agent"]}         <- {"id":1,"result":{"session":S,"nonce_start":N}}
-> {"id":2,"method":"mining.authorize","params":["ART1...[.rig]","x"]}   <- {"id":2,"result":true}
<- {"id":null,"method":"mining.set_target","params":["<share target, 64 hex>"]}
<- {"id":null,"method":"mining.notify","params":[job_id, prefix_hex, suffix_hex, clean_jobs]}
-> {"id":3,"method":"mining.submit","params":["ART1...", job_id, nonce]}  <- {"id":3,"result":true}
```

Each connection searches nonces from its own `nonce_start`. Shares for a job of an older tip are refused as stale.
Other miner programs (GPU miners) can implement the same five messages.
