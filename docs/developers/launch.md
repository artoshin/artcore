# Launching a collection or a token

How to get a new collection or token into people's hands with the native tools: a public mint where buyers mint for
themselves, batch minting, auctions, a token market and airdrops. Everything below works on testnet now (from block 1,100)
and on mainnet from block 52,500. Exact rules: [21-assets.md](../21-assets.md).

```sh
export ARTCOIN_NODE=http://localhost:5001 ARTCOIN_WALLET=creator.json
alias art-assets="python -m artcoin.assets_cli"
```

A launchpad is simply a web page that reads the collection from a node (`GET /collection/<id>`) and lets a visitor's wallet
sign `public_mint`. The rules, the payment and the delivery are consensus: the page cannot change them and needs no backend.

## Public mint (collections)

The buyer pays and receives the item in one transaction; the price goes straight to the creator, with no protocol fee.

1. **Prepare the metadata.** Item *n* gets the uri `base_uri + n + ".json"`, so name the files `1.json`, `2.json`, ... in one
   folder and upload it (IPFS / Arweave). Compute one SHA-256 over the whole set (for example over the list of the files'
   own hashes, in order) and publish how you computed it: that is the collection's `provenance`.
2. **Create the collection** with the folder as `base_uri`:
   ```sh
   art-assets --wait collection-create "Pixel Pals" PALS --max-supply 1000 --royalty-bps 500 \
              --base-uri ipfs://bafypals/ --provenance <64 hex>
   ```
3. **Open the sale:**
   ```sh
   art-assets --wait sale-open a8956cc89eb8fa57 2.5 --per-address 3 --per-tx 2
   #   2.5 ART per item, at most 3 per address, at most 2 per transaction, starts now, no end
   ```
   Options: `--start <height>` and `--end <height>` (0 = no end) set the window; `--per-address 0` means no limit;
   `--per-tx` is 1–20. Run `sale-open` again to change the settings (a buyer whose transaction carries the old price is
   simply refused). A price of 0 is a free mint.
4. **Buyers mint:**
   ```sh
   art-assets --wait public-mint a8956cc89eb8fa57 2          # pays 2 x 2.5 ART, receives the next two items
   ```
   The tool reads the price from the node. Hand-built: `tx_type` `public_mint`, memo `{"collection":"<id>","qty":2}`, amount =
   price × qty in artoshi.
5. **Watch it:** `GET /collection/<id>` shows `sale`, `sale_status` (live, not started, ended, sold out, closed) and
   `remaining`; `GET /collection/<id>/minted/<address>` shows what one address has taken.
6. **Close it** when you want: `art-assets --wait sale-close a8956cc89eb8fa57`. The sale also stops by itself at `--end` or
   when the collection is sold out.

The creator can still mint with `item-mint` / `mint-batch` during a sale (for example a reserve for the team); all items
share one numbering and the max supply.

### Whitelist (allowlist) phase

Put the allowed addresses in a file, one per line, and build the allowlist:

```sh
art-assets allowlist whitelist.txt --out wl_proofs.json      # prints the root; wl_proofs.json holds every address's proof
art-assets --wait sale-open a8956cc89eb8fa57 1 --per-address 2 --per-tx 2 --allowlist <root> --end 130000
```

Publish `wl_proofs.json` (it contains only addresses and hashes). An allowed buyer mints with
`art-assets --wait public-mint a8956cc89eb8fa57 2 --proofs wl_proofs.json`; anybody else is refused. For the public phase run
`sale-open` again without `--allowlist`. The chain keeps only the 64-hex root, however long the list is (up to 16 million
addresses); a minting site can build proofs in the browser the same way (rules in [21-assets.md](../21-assets.md) section 5a).

Fungible tokens have no public mint of their own: sell an allowlisted token sale through an allowlisted collection drop, or
distribute tokens with `multisend` / `lock-create` (vesting) to the allowed addresses.

## Creator-minted drop (batch mint, then list)

When you want to choose who gets which item, or sell at different prices:

1. **Mint everything** to yourself (or to helper wallets) with `mint-batch`: 100 items per transaction, up to 25
   transactions per block from one address ([nfts.md](nfts.md#3-mint-items)).
2. **List** each item at its price: `art-assets list-item <collection> <n> <price>` (up to 25 at once per address, 200 open
   listings per address).
3. **Buyers** buy with `art-assets --wait buy <listing id>`. The seller receives the price minus the 1 % market fee (to the
   validators) and minus the royalty (to the creator: on your own primary sale it comes back to you).
4. **Hand out** items directly with `transfer-batch` (100 per transaction).

If two buyers send `buy` for the same listing in the same block, the first one the miner includes gets it; the other
transaction is invalid, is left out of the block, costs nothing, and nodes drop it from their mempool after that block.

## Auction drop (one-of-a-kind items)

```sh
art-assets --wait auction-create "$COLLECTION" 7 10 1008 --increment-bps 500   # item 7, reserve 10 ART, 1,008 blocks (~1 week on mainnet)
```

Bidders: `art-assets --wait bid <auction id> 12.5` (their ART is held; an outbid bidder is refunded in the same block; a bid in
the last 6 blocks extends the auction by 6 blocks). After the end anyone settles it: `art-assets --wait settle <auction id>`.
See [trading.md](trading.md#english-auctions).

## Token launch

Create the token with its whole supply ([tokens.md](tokens.md)), then choose how it reaches the market. They can be combined.

**Fixed-price lots.** Sell blocks of tokens at a set price per lot:
```sh
art-assets --wait list-token "$TOKEN" 10000 50        # 10,000 tokens for 50 ART
```

**Order book ladder.** Rest sell orders at rising prices; buyers fill them with buy orders (up to 20 fills per order):
```sh
art-assets order "$TOKEN" sell 0.005 100000 --tif post_only
art-assets order "$TOKEN" sell 0.006 100000 --tif post_only
art-assets --wait order "$TOKEN" sell 0.008 100000 --tif post_only
```
Prices are ART per whole token. `post_only` makes sure your order only rests and never trades against an existing one.

**AMM pool.** Deposit tokens and ART; the ratio sets the starting price and anyone can swap at any time:
```sh
art-assets --wait pool-create "$TOKEN" 100000 500     # 100,000 tokens + 500 ART: 0.005 ART per token
```
You receive LP shares for the deposit and can withdraw them later (`pool-remove`); 1,000 shares stay locked forever. Buyers
should know that the creator's liquidity can be withdrawn. The 0.3 % swap fee stays in the pool for the liquidity providers.

## Airdrops

`multisend` pays up to 100 addresses per transaction, and one address can queue 25 transactions, so 2,500 recipients fit in
one block:

```sh
art-assets --wait multisend "$TOKEN" recipients.txt     # one "address amount" per line
```

For items, mint them straight to the recipients with `mint-batch` (the `to` of each line), or move existing ones with
`transfer-batch`.

## Allowlists

There is no on-chain allowlist. Common patterns:

* **Phased sale:** open the sale with a high `--per-address` for a short window announced to the allowlist, then change the
  settings for the public phase.
* **Mint to the list:** `mint-batch` the allowlist's items straight to their addresses (free or after an off-chain payment;
  the buyer then trusts you to deliver).
* **Reserved listings:** list items with a short `--expires` and give the allowlist the listing ids first.

## Planning numbers

| Work | Transactions | Testnet (~30 s blocks) | Mainnet (~10 min blocks) |
|---|---|---|---|
| mint 1,000 items (creator) | 10 batches | 1 block | 1 block |
| public mint of 1,000 items, 2 per buyer | 500 buyers | as fast as buyers send | as fast as buyers send |
| airdrop to 2,500 addresses | 25 multisends | 1 block | 1 block |
| list 1,000 items from one address | 1,000 | ~40 blocks (~20 min) | ~40 blocks (~7 h) |

A block holds about 1 MB, so very large batches from many people at once may spill into the next blocks; fees decide the order.

## Checklist

- [ ] Metadata and images uploaded and pinned (IPFS / Arweave), files named `1.json` ... for a public mint
- [ ] Provenance hash computed and published (for a public mint)
- [ ] Collection: name, symbol, max supply, royalty, base URI decided (they cannot be changed later)
- [ ] Sale settings: price, start, end, per address, per transaction
- [ ] The whole flow tested on testnet with a small collection first
- [ ] A page that shows the collection / token id (not just the symbol) and the sale status
