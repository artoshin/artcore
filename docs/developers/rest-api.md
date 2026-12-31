# REST API of a node

Every node serves the same JSON API (testnet REST port 5001, mainnet 5000; public nodes put it behind HTTPS). Reads need
no key. Writes are signed transactions sent to `POST /tx/receive` ([TX_HASH_SPEC.md](../TX_HASH_SPEC.md)). CORS is open
for reads, so a web page can call a node directly.

Conventions: ART values are integers in artoshi unless a field ends in `_art`; token amounts are decimal strings (they can
exceed 2^53); heights are block numbers (genesis = 0). Errors come back as `{"error": "..."}` with a 4xx status.

Rate limits per client IP: 200 requests per minute in general, 100 per minute for `POST /tx/receive`, 120 per minute for the
mining and attestation endpoints, 60 per minute for `/network/map`. A `429` reply means slow down.

## Chain

| Endpoint | Returns |
|---|---|
| `GET /` | node name, testnet flag, links to the main endpoints |
| `GET /stats` | height, rewards, supply, difficulty, validator counts, mempool size, NFT rarity counts |
| `GET /chain?size=20&offset=0` | the latest blocks (at most 100 per call), newest last |
| `GET /block/<height>` | one block with its transactions and `total_fees` |
| `GET /tx/<txid>` | a transaction (a prefix of the hash works): `block_idx` and `confirmations` when confirmed, `"status": "pending"` and `instant: {locked, weight_pct, validators}` (InstantLock) in the mempool |
| `GET /mempool` | mempool statistics and the first 50 waiting transactions |
| `GET /fee?size=250` | fee rates per byte (`low_priority`, `medium_priority`, `high_priority`) and totals for a transaction of `size` bytes; `min_multiplier`, `min_fee` and `busy`: what a busy mempool asks right now (never above 32x the minimum; docs/developers/stress-test.md) |
| `GET /chainlock` | the highest ChainLocked block, lock depth, the validator set's weight; `eligible_validators` counts the active validators also while there are too few for locks (`validators` is 0 then) |
| `GET /ilock/<txid>` | InstantLock status of an unmined transaction and the validator signatures this node holds ([31-instant-lock.md](../31-instant-lock.md)) |
| `GET /search?q=` | finds a block number, block hash, txid (or its prefix, so a token or collection id finds the transaction that created it), address or NFT id |

## Addresses

| Endpoint | Returns |
|---|---|
| `GET /address/<addr>` | `balance` (spendable), `breakdown` (UTXO, locked stake, own validator stake, unbonding, immature coinbase, unclaimed rewards), `nonce`, `next_nonce`, `chain_id`, ArtNFTs (`?nft_limit=N` returns only the first N; `nft_count` counts all), the last 20 transactions, pending rewards |
| `GET /address/<addr>/txs` | the address' history, newest first: `?type=all\|art\|token\|nft\|names\|validator\|mining\|other`, `?limit=1..100` (25), `?offset=N`; `total`, `counts` of every kind, each row's `kind`, `direction` (in / out / self), payload or transfer `memo`, and `pending` (its transactions in the mempool, with `memo` and `instant_locked`) |
| `GET /address/<addr>/nfts` | its ArtNFTs a page at a time, rarest first: `?rarity=<rarity>\|locked`, `?limit=1..96` (24), `?offset=N`; `counts` by rarity and `locked` |
| `GET /address/<addr>/validator` | its validator (status, active from, weight share, own and delegated stake, locked NFTs, uptime this epoch, delegators), the validators it stakes to, its unbonding stake |
| `GET /assets/address/<addr>` | tokens, collection items, LP shares, created tokens and collections, open listings, auctions, bids and orders |
| `GET /holders` | the largest ART balances |
| `GET /staker/<addr>` | the validators an address has staked with, and its pending rewards |

Before signing a transaction read `next_nonce` and `chain_id` from `GET /address/<addr>`.

## ArtNFTs (mining)

| Endpoint | Returns |
|---|---|
| `GET /nfts?owner=&rarity=` | ArtNFTs, filterable by owner and rarity |
| `GET /nft/<nft_id>` | one ArtNFT: owner, rarity, score, the block it came from, its 16×16 grid |
| `GET /nft/merge/options/<addr>` | which merges the address could make and their fees |

## Native assets

Tokens, collections, items, listings, auctions, order books and pools: see the table in
[21-assets.md section 11](../21-assets.md#11-rest-read-only). The most used:

```
GET /tokens                         GET /token/<id>
GET /collections                    GET /collection/<id>/items
GET /collection/<id>                (sale, sale_status, remaining of a public mint)
GET /collection/<id>/minted/<addr>  (items an address took through the public mint)
GET /market/listings?seller=&kind=  GET /market/auctions   (kind: item, token, artnft or name; ArtNFT / ArtName auctions carry `nft` / `name`)
GET /name/<name>                    GET /name/resolve/<name>   (ArtNames, see names.md)
GET /names?owner=                   GET /name/primary/<addr>
GET /names/primaries                (every address's active primary name: {address: "name.art"})
GET /vault/<id>                     GET /vaults?address=       (multisigs, locks, HTLCs, see vaults.md)
GET /mine/candidate?miner=&payout=  (payout: coinbase address when it differs from the ArtNFT receiver, for pools)
GET /market/orderbook/<token>       GET /amm/pool/<token>
GET /amm/quote?asset=&dir=&amount_in=
GET /assets/stats                   GET /assets/params
```

`GET /tokens?sort=` takes `newest` (default), `holders`, `liquidity` or `market_cap`. Every token carries `holders`
(addresses with a balance, marketplace custody not counted), `liquidity` (artoshi in its pool, 0 without one), `price`
(artoshi per whole token at the pool's spot price, or null), `market_cap` (artoshi as a decimal string, null unless
the pool holds at least 100 ART, because a thin pool's price is easy to move) and `same_symbol` (how many other tokens
use the same symbol: symbols are not unique, only the id is). Which tokens are verified is not on chain: see
[token-registry.md](token-registry.md).

## Validators, staking and governance

| Endpoint | Returns |
|---|---|
| `GET /validators` | every validator: stake, effective stake, NFT boost, commission, earnings, registration height, active / exited |
| `GET /validator/<addr>` | one validator |
| `GET /validator/requirements` | what registering costs now (NFTs to burn and lock, ART to burn, minimum stake) |
| `GET /governance` | governance parameters and the state of each switchable feature |
| `GET /governance/proposals?active=1` | proposals and their votes |
| `GET /shield/params`, `GET /spool/params` | whether the optional privacy features are active |

## Network

| Endpoint | Returns |
|---|---|
| `GET /network/map` | per-country counts of the node's peers and of miners / validators that used it in the last hour, and country-to-country links (countries only, never an IP address). While fewer than 20 participants from 5 countries are on it: `{"few": true}` and no counts |

## Writing

| Endpoint | Body | Used by |
|---|---|---|
| `POST /tx/receive` | a signed transaction | wallets and every tool: transfers and all actions |
| `GET /mine/candidate?miner=<addr>` | – | external miners: a block template paying `miner` (503 while the node is still syncing) |
| `POST /blocks/receive` | a mined block | external miners |
| `GET /attest/todo/<addr>` / `POST /attest` | – / a signed attestation | validator software |
| `GET /ilock/todo/<addr>?wait=10` / `POST /ilock` | – / a signed ilock | validator software (InstantLock; `wait` long-polls up to 20 s) |
| `GET /ilock/votes/<sender>/<nonce>?h=<height>` | – | the lock weight the ilocks for (sender, nonce) carry per transaction, measured at `h`; `proof_rule`, `weights_known` (validators: a promise that can no longer become a lock, docs/31 section 6.1) |

`/node/*` endpoints (mining switch, peers, saving) answer only on the node's own machine and are refused through a proxy.

## Following new blocks

There is no push channel; poll `GET /stats` (or `GET /chain?size=1`) every few seconds and fetch `GET /block/<height>` for
each new height. A block can be replaced by a competing one during the first few blocks; treat a transaction as final after
6 confirmations, or once its block is at or below the ChainLocked height (`GET /chainlock`) when ChainLocks are active.
