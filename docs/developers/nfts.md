# NFT collections and items

ArtCoin has two kinds of NFT:

* **Collection items**: NFTs that anyone creates in their own collection (art, game items, tickets, memberships). This page.
* **ArtNFTs**: the 16×16 pictures that mining produces, one per block. They are described [at the end](#artnfts-from-mining).

Exact rules: [21-assets.md section 5](../21-assets.md#5-nft-collections-and-items). The examples use the command-line tool:

```sh
export ARTCOIN_NODE=http://localhost:5001 ARTCOIN_WALLET=my_wallet.json
alias art-assets="python -m artcoin.assets_cli"
```

## 1. Prepare the files

The chain stores, for each item, a link (`uri`) and optionally the SHA-256 of the file it points to. The files themselves
live on IPFS, Arweave or a web server. Use the common metadata layout so wallets and markets can read it:

```json
{
  "name": "Pixel Cat #1",
  "description": "The first cat.",
  "image": "ipfs://bafybei.../1.png",
  "attributes": [{"trait_type": "Fur", "value": "Gold"}, {"trait_type": "Eyes", "value": "Green"}]
}
```

1. Put the images and one metadata file per item in a folder (`1.json`, `2.json`, ...).
2. Upload the folder to IPFS (any pinning service) or Arweave. A `https://` server works too but can be changed later.
3. Note the link of every metadata file, and its SHA-256 (`sha256sum 1.json`) if you want to pin its exact content.

With `sha256` set, anyone can download the file and check that it is the one that was minted, even from a mutable `https://` link.

## 2. Create the collection

```sh
art-assets --wait collection-create "Pixel Cats" PCAT --max-supply 1000 --royalty-bps 500 --base-uri ipfs://bafybei.../
```
```
submitted: ok
tx: 53c096f3466622b2f3f1fac3ffb57cf9376b1e34e88fba266326739707f50251
collection id: 53c096f3466622b2
confirmed in block 37
```

| Option | Meaning | Rules |
|---|---|---|
| name, symbol | display name and short code | name 1–32 characters, symbol 1–8 `A–Z 0–9`; not unique; some words are reserved |
| `--max-supply` | most items that can ever exist | 1–100,000 (default 100,000) |
| `--royalty-bps` | creator's share of every marketplace sale | 0–1,000 basis points (0–10 %); 500 = 5 % |
| `--base-uri` | informational link to the folder | stored, not used to build item links |
| `--closed` | create a collection nobody can mint into | rarely useful |
| `--provenance` | SHA-256 over all the metadata, published before the mint | 64 hex; fixed for ever; shows the set was not reshuffled later |

Memo of the example: `{"base_uri":"ipfs://bafybei.../","max_supply":1000,"name":"Pixel Cats","royalty_bps":500,"symbol":"PCAT"}`.
Each address can create at most 20 collections. Royalties are part of consensus: every sale on the native marketplace pays
them, no market can skip them.

## 3. Mint items

Only the collection's creator can mint. Each item gets the next number (1, 2, 3, ...) and can go to any address:

```sh
art-assets --wait item-mint 53c096f3466622b2 ART1...owner... ipfs://bafybei.../1.json --sha256 9f86d081884c7d65...
```

Memo: `{"collection":"53c096f3466622b2","sha256":"9f86...","to":"ART1...","uri":"ipfs://bafybei.../1.json"}`.

An item is named `<collection>:<number>`, for example `53c096f3466622b2:1`.

**Many at once.** `item_mint_batch` mints up to 100 items in one transaction, numbered in order. Put one
`address uri [sha256]` per line in a file; a longer file goes out as several transactions in a row:

```sh
for i in $(seq 1 300); do
  echo "$MY_ADDRESS ipfs://bafybei.../$i.json $(sha256sum metadata/$i.json | cut -c1-64)"
done > mint.txt
art-assets --wait mint-batch 53c096f3466622b2 mint.txt        # 3 transactions of 100
```

An address can queue up to 25 transactions, so this whole file can go into one block: 300 items in ~10 seconds on testnet, in
one block (~10 minutes) on mainnet. To let buyers mint for themselves, open a public mint instead ([launch.md](launch.md)).

## 4. Look them up

```sh
art-assets collections                      # id, symbol, name, minted/max, royalty
art-assets collection 53c096f3466622b2      # one collection
art-assets items 53c096f3466622b2           # its items and owners
art-assets balance ART1...                  # everything an address holds
```

REST: `GET /collection/<id>/items?owner=ART1...`, `GET /item/<id>/<n>` (an item that is for sale shows `"owner": "custody:<id>"`
and `"custody": "<listing or auction id>"`).

## 5. Transfer and burn

```sh
art-assets --wait item-transfer 53c096f3466622b2 1 ART1...new-owner...
art-assets --wait item-burn 53c096f3466622b2 3         # owner only; the number is never reused
```

**Mass transfer.** `item_transfer_batch` moves up to 100 items (of any collections) in one transaction, all or none. One
`collection item-number address` per line:

```sh
printf "53c096f3466622b2 4 ART1...a...\n53c096f3466622b2 5 ART1...b...\n" > move.txt
art-assets --wait transfer-batch move.txt
```

## 6. Sell

Fixed price (`list-item`), English auction (`auction-create`) or buying (`buy`, `bid`): see [trading.md](trading.md). To sell a
whole new collection to the public, see [launch.md](launch.md).

## ArtNFTs from mining

Every mined block creates one ArtNFT for its miner: a 16×16 picture computed from the block hash, scored for symmetry, entropy,
balance and harmony, with a rarity from Common to Mythic. They are not part of a collection.

| What | How |
|---|---|
| list them | `GET /nfts?owner=ART1...&rarity=Rare`, `GET /nft/<nft_id>`, or the `nfts` field of `GET /address/<addr>` |
| send one | `python cli.py send-nft --wallet my_wallet.json --to ART1... --nft <nft_id> --testnet` (action `nft_transfer`: recipient = new owner, memo = the NFT id) |
| merge | several NFTs of one rarity become one of the next rarity for a fee (`nft_merge`; `GET /nft/merge/options/<addr>` lists what is possible): 10 Common, 5 Uncommon, 3 Rare, 2 Epic or 2 Legendary |
| become a validator | 10 are burned and 10 locked (their rarity gives the reward boost): `python -m artcoin.validator.standalone register` |
| sell | fixed price: `art-assets --wait list-nft <nft_id> 12`; auction: `art-assets --wait auction-nft <nft_id> 5 144` (rules v7, see [trading.md](trading.md#artnfts-and-third-party-marketplaces)) |

While an ArtNFT is listed or auctioned the chain holds it: it cannot be sent, merged or used for a validator until the sale,
cancellation or settlement. A sale pays the seller the price minus the 1 % market fee; there is no royalty.
