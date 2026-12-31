# Trading: marketplace, auctions, order book, AMM pools

Four native ways to trade, all settled by consensus in the block that confirms the transaction, with no operator in the
middle. Prices and payments are always in ART. Exact rules: [21-assets.md sections 6–8](../21-assets.md#6-marketplace-fixed-price-listings-and-english-auctions).

```sh
export ARTCOIN_NODE=http://localhost:5001 ARTCOIN_WALLET=my_wallet.json
alias art-assets="python -m artcoin.assets_cli"
```

| | Sells | Price | Fee (paid by the seller) |
|---|---|---|---|
| Fixed-price listing | one item, one ArtNFT, or a lot of tokens | set by the seller | 1 % to the validator pool + the collection royalty (items) |
| English auction | one item or one ArtNFT | the highest bid | same as a listing |
| Order book | tokens | limit orders, matched by price then time | 0.1 % of every fill to the validator pool |
| AMM pool | tokens | constant product, always available | 0.3 %, kept by the pool's liquidity providers |

While something is for sale it sits in **custody**: it is not in the seller's balance, cannot be sent or sold twice, and only
the sale, a cancellation or an expiry releases it. A sold item or lot goes to the buyer and the ART to the seller in the same
block.

## Fixed-price listings

```sh
art-assets --wait list-item 53c096f3466622b2 1 25              # item #1 for 25 ART  -> prints the listing id
art-assets --wait list-token ef1af3f3ac0e5118 10000 50         # 10,000 tokens for 50 ART (the price is for the whole lot)
art-assets --wait list-nft <nft_id> 12                         # a mined ArtNFT for 12 ART (rules v7)
art-assets listings                                            # open listings
art-assets --wait buy d27788b6be69bfb3                         # buy: pays exactly the price
art-assets --wait listing-cancel d27788b6be69bfb3              # seller takes it back
```

Options: `--expires <height>` ends the listing at a block height (0 = never, at most 100,000 blocks ahead). Each address can
have at most 200 open listings and auctions together. The lowest price is 0.00001 ART.

A sale of P ART pays `P × 1 %` to the validators, `P × royalty` to the collection creator, the rest to the seller. Example:
an item of a collection with a 5 % royalty sells for 25 ART: 0.25 ART to the validators, 1.25 ART to the creator,
23.5 ART to the seller. ArtNFTs and token lots have no creator, so they pay no royalty: an ArtNFT sold for 12 ART gives
0.12 ART to the validators and 11.88 ART to the seller.

## English auctions

```sh
art-assets --wait auction-create 53c096f3466622b2 2 10 20 --increment-bps 500
#   item #2, reserve 10 ART, runs 20 blocks, each new bid at least 5 % above the last
art-assets --wait auction-nft <nft_id> 5 144                   # a mined ArtNFT, reserve 5 ART, 144 blocks (rules v7)
art-assets auctions                                            # reserve, current bid, end height
art-assets --wait bid 00efecf2a13f0948 10.5                    # the bid is held by the auction
art-assets --wait settle 00efecf2a13f0948                      # anyone, once the end height is reached
art-assets --wait auction-cancel 00efecf2a13f0948              # seller, only while there is no bid
```

* Duration: 6 to 20,160 blocks (one hour to 140 days on mainnet).
* The first bid must reach the reserve; each later bid must exceed the current one by `min_increment_bps` (at least 1 artoshi).
* The outbid bidder is refunded in the same block.
* A bid in the last 6 blocks moves the end to 6 blocks after that bid, so nobody can snipe in the last second.
* After the end anyone may send `settle` (it costs only the network fee): with a bid, the item goes to the highest bidder
  and the seller is paid like a listing sale; without one, it returns to the seller.

## ArtNFTs and third-party marketplaces

Since rules v7 the ArtNFTs that mining produces can be listed and auctioned with the same rules as collection items. While one
is for sale its owner on chain is `custody:<listing or auction id>`, so the seller cannot send, merge, register or list it
again until the sale, a cancellation or the settlement. ArtNFTs that back a validator (locked) cannot be offered.

Anyone can build a marketplace on top: read `GET /market/listings` and `GET /market/auctions` (entries with `kind` "artnft" or
an `nft` field), show the picture from `GET /nft/<nft_id>`, and let the user's wallet sign `listing_buy` or `auction_bid`. The
chain holds the ArtNFT and the payment, so neither buyer nor seller has to trust the marketplace, and the marketplace never
holds funds. A marketplace that wants its own fee asks the buyer for a separate payment; the protocol fee is always 1 %.

## Order book

Every token has a market against ART. Prices are **ART per one whole token**; quantities are whole tokens (the tool converts
both; add `--units` to give smallest units).

```sh
art-assets book ef1af3f3ac0e5118                               # asks above, bids below
art-assets --wait order ef1af3f3ac0e5118 sell 0.05 1000        # rest 1,000 tokens at 0.05 ART
art-assets --wait order ef1af3f3ac0e5118 buy 0.055 1200        # buys what is offered up to 0.055, the rest rests as a bid
art-assets --wait order ef1af3f3ac0e5118 buy 0.06 500 --tif ioc     # fill what you can now, refund the rest
art-assets --wait order ef1af3f3ac0e5118 sell 0.07 500 --tif post_only   # only ever rests (refused if it would trade)
art-assets --wait order-cancel 9ab422870b4c4901
```

What happened in the second command: the resting sell order of 1,000 at 0.05 was filled at **its** price (0.05, the maker's
price), the buyer paid 50 ART for 1,000 tokens, and the remaining 200 tokens now rest as a bid at 0.055:

```
GOLD: price in ART per whole token
  ask           0.06               500
  ------------------------------------
  bid          0.055               200
```

Rules worth knowing:

* A **buy** order locks `qty × price` ART (+ 20 artoshi for rounding) when it is placed; whatever is not spent is refunded.
  A **sell** order locks the tokens.
* Matching is best price first, then the oldest order; every fill is at the resting order's price, so a taker never pays more
  (or receives less) than its own limit.
* At most 20 fills per order; a fill must be worth at least 0.00001 ART unless it completes the resting order. If matching
  stops for one of these reasons, the rest of the order is refunded rather than left on the book.
* An order may not trade against an order of the same address (cancel your own first).
* `--expires <height>`: an expired order stops matching and stays until its owner cancels it (which returns the locked funds).
* At most 50 open orders per address. An order must be worth at least 0.00001 ART.
* Market makers: one address can queue up to 25 transactions, so it can cancel and replace several orders in the same block.

REST: `GET /market/orderbook/<token>` (aggregated levels, `best_bid`, `best_ask`, and the individual orders),
`GET /market/orders?owner=ART1...`.

## AMM pools

One constant-product pool per token, holding tokens and ART. Anyone can swap against it at any time, and anyone can add
liquidity.

```sh
art-assets --wait pool-create ef1af3f3ac0e5118 100000 500       # 100,000 tokens + 500 ART; starting price 0.005 ART
art-assets pools
art-assets quote ef1af3f3ac0e5118 buy 1                         # what 1 ART buys right now
art-assets --wait swap ef1af3f3ac0e5118 buy 1 --min-out 195     # ART in, tokens out; refused below 195 tokens
art-assets --wait swap ef1af3f3ac0e5118 sell 250 --min-out 1.2  # tokens in, ART out; refused below 1.2 ART
art-assets --wait pool-add ef1af3f3ac0e5118 5000 25 --min-lp 1  # add at the current ratio; unused ART is refunded
art-assets --wait pool-remove ef1af3f3ac0e5118 1000000 --min-token 0 --min-art 0
```

* Output of a swap: `out = in × 0.997 × R_out / (R_in + in × 0.997)`; the 0.3 % fee stays in the pool, so liquidity providers
  earn it in proportion to their shares.
* Always set `--min-out`: it protects you if the pool moves before your transaction is confirmed (someone else swaps in the
  same block). `quote` gives the exact output for the current state.
* The first deposit receives `√(tokens × ART)` LP shares, of which 1,000 are locked forever; later deposits receive shares in
  proportion. `art-assets balance <address>` shows LP shares; `pool-remove` takes your share of both sides out.

REST: `GET /amm/pools`, `GET /amm/pool/<token>` (reserves and `spot_price` in artoshi per whole token),
`GET /amm/quote?asset=<token>&dir=buy|sell&amount_in=<artoshi or units>`.

## Hand-built transactions

Each command above sends one action; the memo and the `amount` it carries are:

| Command | `tx_type` | memo | `amount` |
|---|---|---|---|
| list-item | `listing_create` | `{"kind":"item","collection":C,"token":N,"price":P}` (+`expires`) | 0 |
| list-token | `listing_create` | `{"kind":"token","asset":T,"qty":Q,"price":P}` (+`expires`) | 0 |
| list-nft | `listing_create` | `{"kind":"artnft","nft":ID,"price":P}` (+`expires`) | 0 |
| buy | `listing_buy` | `{"listing":L}` | the listing price |
| listing-cancel | `listing_cancel` | `{"listing":L}` | 0 |
| auction-create | `auction_create` | `{"collection":C,"token":N,"reserve":R,"duration":D,"min_increment_bps":B}` | 0 |
| auction-nft | `auction_create` | `{"nft":ID,"reserve":R,"duration":D,"min_increment_bps":B}` | 0 |
| bid | `auction_bid` | `{"auction":A,"amount":X}` | X |
| settle / auction-cancel | `auction_settle` / `auction_cancel` | `{"auction":A}` | 0 |
| order | `order_place` | `{"asset":T,"side":S,"price":P,"qty":Q}` (+`tif`, `expires`); S = "buy" or "sell" | buy: `ceil(Q×P/10^dec)+20`; sell: 0 |
| order-cancel | `order_cancel` | `{"order":O}` | 0 |
| pool-create | `pool_create` | `{"asset":T,"token_amount":Q,"art":A}` | A |
| pool-add | `pool_add` | `{"asset":T,"token_amount":Q,"art":A,"min_lp":M}` | A |
| pool-remove | `pool_remove` | `{"asset":T,"lp":S,"min_token":Q,"min_art":A}` | 0 |
| swap | `pool_swap` | `{"asset":T,"dir":D,"amount_in":X,"min_out":Y}`; D = "buy" or "sell" | buy: X; sell: 0 |

All prices and ART values in memos are integers in artoshi; token quantities are integers in smallest units.
