# 21 — Native assets: specification

Status: current. Python reference `artcoin/core/assets.py`, `market.py`, `orderbook.py`, `amm.py`; Rust core
`artcoin-rs/consensus/src/assets/`. Both implementations reach the same state on the golden chains
`docs/golden_chain_assets*.json`. How-to guides with commands: [developers/](developers/README.md).

## 1. Principles

* **No virtual machine, no user code.** A token, an NFT collection, a listing, an order or a pool is created and changed by a
  signed transaction (an *action*) whose rules are part of consensus. Every node applies them identically.
* **No indexer.** Balances, items, listings, orders and pools are part of the chain state; any node answers them over REST
  (section 10). Wallets and explorers read them straight from a node.
* **Integers only.** ART is counted in artoshi (10^-8 ART), tokens in their smallest unit (10^-decimals of a token). There are
  no floats, no wall clock and no randomness in these rules.
* **Custody instead of approvals.** Something put up for sale (an item, a lot of tokens, the ART of a bid or a buy order) moves
  into a custody record that nobody can sign for. It leaves custody only through the rules of that record (a sale, a
  cancellation, a refund). There are no allowances to revoke.

## 2. Activation, transaction form and fees

* Activation (rules v10), per feature; before its height an action is refused. `GET /assets/stats` reports `active`.

  | Feature | Constant | Mainnet | Testnet |
  |---|---|---|---|
  | `art_multisend` (pool payouts) | — | block 1 | block 1 |
  | ArtNames, and listing / auctioning names | `ARTNAMES_ACTIVATION_HEIGHT` | 3,282 | 330 |
  | sending ArtNFTs (`nft_transfer`), listing / auctioning them | `ARTNFT_TRANSFER_HEIGHT` | 6,562 | 660 |
  | an app fee on any action that allows one (4b) | `APP_FEE_ACTIVATION_HEIGHT` | 3,282 | 330 |
  | tokens, collections, market, order book, pools, vaults, fair mints | `ASSETS_ACTIVATION_HEIGHT` | 52,500 | 1,100 |

  Before `ARTNFT_TRANSFER_HEIGHT` the miners keep the ArtNFTs they mine (they can still merge them and lock them to become
  validators), which favours the early miners as the first validators. Buying, bidding, settling and cancelling work from
  the lowest of the three heights, since they only act on something already offered.
* An action is a transaction ([TX_HASH_SPEC.md](TX_HASH_SPEC.md)) with `tx_type` = the action name, `recipient` = the zero address
  (`"0" × 64`), `memo` = a JSON object with exactly the keys listed below (optional keys may be left out, no other key is
  allowed) and `amount` = exactly the artoshi the action requires (section 9 lists which actions carry ART). A memo is at
  most 4,096 characters, except for the three batch actions (`item_mint_batch`, `item_transfer_batch`, `token_multisend`):
  32,768.
* One block may contain several actions of the same address; they are applied in nonce order, each on the state the
  earlier ones leave.
* Every action pays the normal transaction fee to the miner. Creating a token, a collection or an item costs nothing else
  (`TOKEN_CREATE_FEE` = `COLLECTION_CREATE_FEE` = `ITEM_MINT_FEE` = 0); state growth is bounded by per-address limits instead.
* **Protocol trading fees** are paid in ART by the seller and go to the **validator pool** of the block (they are burned if
  no validator is active): 1.00 % of every marketplace sale (`MARKET_FEE_BPS` = 100) and 0.10 % of every order-book fill
  (`ORDERBOOK_FEE_BPS` = 10). The AMM fee (0.30 %) stays in the pool for its liquidity providers.
* **Ids.** A token, collection, listing, auction or order gets the id `txid[:16]` of the transaction that creates it.
  An item is named by its collection id and its number: `<collection>:<n>`, numbered 1, 2, 3 ... in mint order.

## 3. Common value rules

| Value | Rule |
|---|---|
| name | 1–32 characters: printable ASCII or Cyrillic, no leading/trailing space, no double space |
| symbol | 1–8 characters `A–Z`, `0–9` |
| reserved | a name or symbol that equals (ignoring case, spaces and Cyrillic look-alikes) ART, ARTCOIN, ARTOSHI, OFFICIAL, ADMIN, SUPPORT, VALIDATOR, TREASURY, BTC, ETH, USDT, USDC, USD, EUR, BNB, SOL, XRP, ADA, DOGE, TON, TRX, DAI, WBTC, WETH is refused |
| uri | at most 128 characters, starting with `ipfs://`, `ar://` or `https://`, printable ASCII without spaces |
| sha256 | 64 lowercase hex characters |
| address | a valid `ART1` address; a custody holder can never be a recipient |
| integers | JSON integers (not strings, not floats, not booleans) |

Symbols are **not unique**: two tokens may both be called `GOLD`. The id is what identifies an asset; wallets should show it.

## 4. Fungible tokens

**State** `tokens[id] = {creator, name, symbol, decimals, supply, max_supply, mintable, uri, created}`, balances `bal["id:holder"]`.

| Action | memo | Rules |
|---|---|---|
| `token_create` | `name`, `symbol`, `decimals`, `supply`, `mintable`, optional `max_supply`, `uri` | `decimals` 0–18; `supply` 0–10^30 units, credited to the creator; `mintable` true/false; `max_supply` ≥ `supply` (default: `supply` if not mintable, else 10^30); a non-mintable token needs `supply` > 0 and `max_supply` = `supply`; at most 20 tokens per creator |
| `token_transfer` | `asset`, `to`, `amount` | `amount` > 0 units, not more than the sender holds, `to` ≠ sender |
| `token_mint` | `asset`, `to`, `amount` | creator only, `mintable` token only, `supply + amount ≤ max_supply` |
| `token_burn` | `asset`, `amount` | any holder; lowers `supply` (and `max_supply` too for a non-mintable token, so it stays fixed) |
| `token_multisend` | `asset`, `outputs`: list of 1–100 `{to, amount}` | every `amount` > 0, every `to` a valid address other than the sender (the same address may appear twice); the sum must not exceed the sender's balance |

Amounts are in smallest units: 12.5 tokens of a token with 8 decimals is `1250000000`.

### 4a. Fair mint (rules v11)

A token that **anyone** mints in fixed lots, like an inscription token: the creator sets the rules once and cannot
mint it afterwards. Active from `FAIR_MINT_ACTIVATION_HEIGHT` (mainnet 52,500 with the other assets; testnet 1,100).

**State** the token is an ordinary `tokens[id]` record with `mintable` false and `max_supply` = its total; the mint is in
`fair[id] = {per_mint, mints, minted, price, per_tx, per_block, per_address, start, end, pool_tokens, pool_bps,
pool_art, locked, unlock, blk, blk_n, done}`, and `fmints["id:holder"]` = lots that address took.

| Action | memo | ART | Rules |
|---|---|---|---|
| `token_fair_create` | `name`, `symbol`, `decimals`, `per_mint`, `mints`, `price`, `per_tx`, `per_block`, `per_address`, `start`, `end`; optional `uri`, `premine`, `premine_unlock`, `pool_tokens`, `pool_bps` | 0 | `per_mint` 1–10^30 units per lot; `mints` 1–10,000,000 lots; `price` 0–21,000,000 ART per lot (artoshi, 0 = free); `per_tx` 1–20; `per_block` 1–1,000 (lots all mints of this token in one block may take together); `per_address` 0 (no limit) to `mints`; `end` 0 or after both `start` and the current block. Total = `per_mint × mints + premine + pool_tokens` ≤ 10^30, and `premine + pool_tokens` ≤ 50 % of it. `premine_unlock` 0 (the premine goes to the creator now) or a future height (it is held by `custody:<id>` until then; needs a premine). `pool_tokens` > 0, `pool_bps` 1–10,000 and `price` > 0 go together. Counts against the 20 tokens per creator |
| `token_fair_mint` | `asset`, `qty` | `price × qty` | the mint is not over, `start ≤ height`, `height < end` when `end` > 0; `1 ≤ qty ≤ per_tx`; lots left; this block's lots of this token + `qty` ≤ `per_block` (a mint that does not fit waits in the mempool for the next block); with `per_address` > 0 the sender's lots + `qty` ≤ `per_address`. The sender receives `qty × per_mint` units. Of the payment, 1 % (`FAIR_FEE_BPS`) goes to the validator pool, `pool_bps` of the rest is held for the pool, the remainder is paid to the creator in the same block |
| `token_fair_close` | `asset` | 0 | **anybody**, once `end` > 0 is reached and the mint is not over: ends it |
| `token_fair_unlock` | `asset` | 0 | the creator, once `height ≥ premine_unlock`: the locked premine moves to the creator |

**When the mint is over** (the last lot is minted, or `token_fair_close`): `max_supply` drops by the unminted lots; the
pool reserve is scaled to the minted share (`pool_tokens × minted ÷ mints`, the rest burned) and, with the ART held for
it, opens the token's AMM pool. Its LP shares belong to `custody:<id>`, so **nobody can ever remove that liquidity**.
While a token with a pool reserve is being minted, nobody may create its pool. A reserve too small for a pool
(`isqrt(tokens × art) ≤ AMM_MINIMUM_LIQUIDITY`) is burned and its ART paid to the creator. Without a reserve no pool is
made: the token trades on the order book, or anyone creates a pool as usual.

A burn during the mint lowers `supply` and `max_supply` by the same amount, so the unminted lots stay available.

### 4b. App fee (rules v11)

Any app (a launchpad, a marketplace, a trading bot, a wallet) can take a fee for the action it built, paid by the user in
the same transaction. The memo of these actions may carry `"app_fee": {"to": <address>, "amount": <artoshi>}`:
`token_create`, `token_fair_create`, `token_fair_mint`, `collection_create`, `item_mint`, `item_mint_batch`,
`public_mint`, `listing_create`, `listing_buy`, `auction_create`, `auction_bid`, `order_place`, `pool_create`,
`pool_add`, `pool_swap`, `name_register`, `name_renew`.

* `amount` 1 artoshi – 1,000 ART (`APP_FEE_MAX`), `to` a valid address; the action's `amount` (ART it carries) is its usual
  amount **plus** the fee, and the fee is paid to `to` in the block when the action succeeds.
* The fee changes nothing else: prices, royalties, protocol fees and escrows are computed without it.
* App fees start with ArtNames, at `APP_FEE_ACTIVATION_HEIGHT` (mainnet 3,282; testnet 330): registering, renewing, listing and
  auctioning names can carry one from the start. The height opens no other action early: each keeps its own (section 2).
* An `app_fee` on any other action, or a malformed one, makes the action invalid; so does one before the activation height.
* Wallets show it (the ArtCoin Wallet's approval window lists "App fee ₳x → address").

## 5. NFT collections and items

**State** `collections[id] = {creator, name, symbol, max_supply, minted, royalty_bps, mintable, base_uri, created}`
(plus `provenance` and `sale` when set), `items["collection:n"] = {owner, uri, sha256}`, `pmints["collection:holder"]` = items
that address took through `public_mint`.

| Action | memo | Rules |
|---|---|---|
| `collection_create` | `name`, `symbol`, optional `max_supply`, `royalty_bps`, `mintable`, `base_uri`, `provenance` | `max_supply` 1–100,000 (default 100,000); `royalty_bps` 0–1,000 (0–10 %, default 0); `mintable` default true (false = a closed collection nobody can mint into); `provenance` = 64 hex (a SHA-256 the creator publishes over all the metadata, fixed for ever); at most 20 collections per creator |
| `item_mint` | `collection`, `to`, `uri`, optional `sha256` | **creator only**; collection `mintable` and not full; the item gets number `minted + 1`; `to` may be any address |
| `item_transfer` | `collection`, `token`, `to` | owner only, `to` ≠ owner; `token` is the item number |
| `item_burn` | `collection`, `token` | owner only; the number is not reused |
| `item_mint_batch` | `collection`, `items`: list of 1–100 `{to, uri, sha256?}` | creator only, as `item_mint` for every entry; `minted + entries ≤ max_supply`; numbered in list order; every entry is checked before any is minted |
| `item_transfer_batch` | `items`: list of 1–100 `{collection, token, to}` | every item owned by the sender, every `to` a valid address other than the sender, no item twice; all move or none |

`uri` points at the item's metadata (a JSON file, by convention `{"name", "description", "image", "attributes"}`), and
`sha256` can pin the exact bytes of that file so anyone can check that it was not changed. The chain stores only the uri and
the hash; the files live on IPFS, Arweave or a web server. `base_uri` is informational (it is not combined with anything by
the node).

Collection items are different from the **ArtNFTs** that mining produces: an ArtNFT is painted by its block hash, owned through
`nft_transfer` / `nft_merge` and used by validators; it is not part of a collection. Since rules v7 an ArtNFT can be sold
through the same fixed-price listings and auctions as items (section 6).

### 5a. Public mint

The creator opens a sale; anyone then mints items for themselves and pays the creator in the same transaction.

| Action | memo | amount | Rules |
|---|---|---|---|
| `collection_sale` | `collection`, `open`: true, `price`, `start`, `end`, `per_address`, `per_tx`, optional `allowlist` | 0 | creator only; the collection must be mintable and have a `base_uri`; `price` 0–21,000,000 ART (artoshi, 0 = free mint); `start` ≥ 0; `end` 0 (no end) or greater than both `start` and the current block; `per_address` 0 (no limit) to 100,000; `per_tx` 1–20. Sending it again replaces the settings |
| `collection_sale` | `collection`, `open`: false | 0 | creator only; closes the sale (refused when none is open) |
| `public_mint` | `collection`, `qty`, optional `proof` | = `price × qty` | the sale is open at this block (`start ≤ height`, and `height < end` when `end` > 0); `1 ≤ qty ≤ per_tx`; with an `allowlist`, `proof` must lead from the buyer to it; `minted + qty ≤ max_supply`; with `per_address` > 0, the buyer's earlier public mints of this collection plus `qty` ≤ `per_address` |

**Allowlist (rules v10).** `allowlist` is the root of a Merkle tree of addresses (64 lower-case hex; "" or absent = anyone).
Leaf = sha256(`"artcoin-allowlist:" + address`); a parent = sha256 of its two children concatenated in byte order (so a
proof needs no left / right flags); `proof` = the sibling hashes from the leaf up, at most 24 (16 million addresses). The
chain stores only the root. A whitelist phase followed by a public phase is two `collection_sale` calls: first with the
root, then again without it. `art-assets allowlist FILE` builds the root and every address's proof.

Items minted this way belong to the buyer, get the next numbers, the uri `base_uri + n + ".json"` and an empty `sha256`
(the collection's `provenance` covers the whole set). The whole payment goes to the creator, with no protocol fee. The
per-address count is kept for the collection even when a sale is closed and opened again. The creator can still mint with
`item_mint` / `item_mint_batch` while a sale is open (for example a reserve); all of them share one numbering and `max_supply`.

### 5b. ArtNames (rules v8)

An ArtName is a human-readable name such as `alice.art` that points to an address. It is rented by the year and can
be renewed, transferred and sold. The chain stores the name without the `.art` suffix.

* **Name:** 3–32 characters `a-z`, `0-9` and `-`, not starting or ending with `-`. Wallets lower-case what the user types and
  strip `.art`; the chain refuses anything else.
* **Yearly price:** 3 characters 10 ART, 4 characters 7 ART, 5 characters 5 ART, 6 or more characters 3 ART. One year is
  52,560 blocks (the same number on testnet).
* **Where the payment goes (rules v10):** 50 % to the miners of the last 100 blocks in proportion to the blocks each found
  (the `miner` field, so pool members, not the pool; paid in address order, rounded down); 12 % to the Community Grants
  address (`GRANTS_ADDRESS`); the rest (38 % plus rounding) to the validator pool. With no grants address, or no miner
  yet, those parts go to the validator pool too, which is burned when no validator is active.

| Action | memo | amount | Rules |
|---|---|---|---|
| `name_register` | `name`, `years` | = yearly price × `years` | `years` 1–10; the name is free: never registered, or past `expires + 12,960` (grace) and not for sale. `expires` = height + `years` × 52,560 |
| `name_renew` | `name`, `years` | = yearly price × `years` | **anyone** may pay; the name exists and is not past its grace period (a name in custody can always be renewed); `expires` grows by `years` × 52,560 and may be at most 10 years ahead |
| `name_transfer` | `name`, `to` | 0 | owner only; the name is active (height < `expires`); `to` is a valid address other than the sender |
| `name_set_primary` | `name` | 0 | owner only, active name: the address is shown as this name. `name` = "" removes the primary name (refused when none is set) |

**Life cycle** at height h: *active* while h < `expires` (it resolves, can be moved and sold); *grace* while
h < `expires + 12,960` (only a renewal); *free* afterwards (anyone may register it again, unless it is in custody).

**Resolution** (wallets, explorers; not consensus): an active name that is not in custody points to its owner. A
primary entry is shown only while that address still owns the name and the name is active, so a sale or expiry
hides it without a transaction.

**Sale.** `listing_create` with `kind` "name", `name`, `price` and a **required** `expires` that is not after the
name's own `expires`; `auction_create` with `name` instead of `collection`/`token`, whose end (height + `duration`)
is not after the name's `expires`. While for sale the name's owner is `custody:<id>`: it cannot be transferred,
set as primary or registered by somebody else, and it resolves to nobody. A sale pays the 1 % market fee and no
royalty.

## 6. Marketplace: fixed-price listings and English auctions

**Listings** `listings[id] = {seller, kind, price, expires, created, collection+token | asset+qty | nft}`.

| Action | memo | amount | Rules |
|---|---|---|---|
| `listing_create` | `kind`:"item", `collection`, `token`, `price`, optional `expires` | 0 | owner only; the item moves into custody |
| `listing_create` | `kind`:"token", `asset`, `qty`, `price`, optional `expires` | 0 | the lot of `qty` units moves into custody; `price` is for the whole lot |
| `listing_create` | `kind`:"artnft", `nft`, `price`, optional `expires` | 0 | rules v7; owner only; the ArtNFT must not be locked by a validator; it moves into custody |
| `listing_create` | `kind`:"name", `name`, `price`, `expires` | 0 | rules v8; owner of the active name; `expires` (required, not 0) must not be after the name's expiry; the name moves into custody |
| `listing_cancel` | `listing` | 0 | seller only; the item / lot / ArtNFT goes back |
| `listing_buy` | `listing` | = `price` | not expired; the buyer gets the item / lot / ArtNFT |

`price` is in artoshi, from 1,000 artoshi (0.00001 ART) up to 21,000,000 ART. `expires` is a block height (0 = never), at most 100,000 blocks ahead.
At most 200 open listings and auctions per address.

**Settlement of a sale** of price P: `fee = P × 100 / 10,000` to the validator pool; `royalty = P × royalty_bps / 10,000` to the
collection's creator (collection items only; token lots, ArtNFTs and ArtNames pay no royalty); the seller receives `P − fee − royalty`. Everything is paid out in the block of the sale.

**Auctions** `auctions[id] = {seller, collection+token | nft, reserve, end, inc, bidder, bid, created}` (collection items, and
ArtNFTs since rules v7).

| Action | memo | amount | Rules |
|---|---|---|---|
| `auction_create` | `collection`, `token`, `reserve`, `duration`, `min_increment_bps` | 0 | owner only; `duration` 6–20,160 blocks; `reserve` ≥ 1,000 artoshi; `min_increment_bps` 0–10,000 |
| `auction_create` | `nft`, `reserve`, `duration`, `min_increment_bps` | 0 | rules v7: the same for an ArtNFT (owner only, not locked by a validator) |
| `auction_create` | `name`, `reserve`, `duration`, `min_increment_bps` | 0 | rules v8: the same for an ArtName (owner, active, the auction ends before the name expires) |
| `auction_bid` | `auction`, `amount` | = `amount` | before `end`; not the seller; first bid ≥ `reserve`, later bids ≥ `bid + max(1, bid × inc / 10,000)`; the previous bidder is refunded in the same block; a bid in the last 6 blocks moves `end` to 6 blocks after it |
| `auction_settle` | `auction` | 0 | **anyone**, once `end` is reached; with a bid the item goes to the bidder and the bid is settled like a sale, without one it goes back to the seller |
| `auction_cancel` | `auction` | 0 | seller only, only while there is no bid |

**ArtNFT custody.** While an ArtNFT is listed or auctioned its owner is the custody holder `custody:<listing or auction id>`.
It therefore cannot be sent with `nft_transfer`, merged, used to register a validator or offered a second time until the sale,
cancellation or settlement returns it to a real address. A marketplace built by anyone can show and trade these listings: the
chain holds the ArtNFT and the payment, so neither side has to trust the marketplace.

## 7. Order book (token / ART limit orders)

**State** `orders[id] = {owner, asset, side, price, qty, rem, locked_art, expires, seq, created}`.

* `price` is artoshi per **one whole token** (10^decimals units), 1 to 10^15; `qty` is in smallest units.
  `quote(x, p) = x × p / 10^decimals` is the ART value of x units.
* `order_place` memo: `asset`, `side` ("buy" or "sell"), `price`, `qty`, optional `expires` (height, 0 = never), optional
  `tif`: "gtc" (default, the rest stays on the book), "ioc" (the rest is refunded), "post_only" (refused if it would trade).
* A **sell** order carries amount 0 and moves `qty` units into custody. A **buy** order carries
  `amount = ceil(qty × price / 10^decimals) + 20` artoshi (20 = one artoshi of rounding per possible fill); what is not needed is refunded.
* **Matching** happens inside the transaction that places the order: best price first, then the older order; every fill is at
  the resting (maker) order's price; rounding favours the maker; at most 20 fills per order; a fill must be worth at least
  1,000 artoshi unless it finishes the resting order; an order may not trade against its owner's own resting order. If matching
  stops early (dust or the fill limit), the rest of the order is refunded instead of resting.
* The seller of every fill pays 0.10 % of the quote to the validator pool.
* `order_cancel` memo: `order`. Owner only; returns the escrowed tokens or ART. Expired orders no longer match and stay until
  their owner cancels them.
* An order must be worth at least 1,000 artoshi; at most 50 open orders per address.

## 8. AMM pools (constant product, token / ART)

**State** `pools[token] = {token, art, lp_total}`, LP shares `lp["token:holder"]`. One pool per token.

| Action | memo | amount | Rules |
|---|---|---|---|
| `pool_create` | `asset`, `token_amount`, `art` | = `art` | no pool for that token yet; `shares = isqrt(token_amount × art)` must exceed 1,000; 1,000 shares are locked forever |
| `pool_add` | `asset`, `token_amount`, `art`, `min_lp` | = `art` | `shares = min(token_amount × L / R_token, art × L / R_art)` ≥ `min_lp`; the pool takes `ceil(shares × R / L)` of each side; unused ART is refunded, unused tokens stay with the sender |
| `pool_remove` | `asset`, `lp`, `min_token`, `min_art` | 0 | pays `lp × R / L` of each side (rounded down), refused below the minimums |
| `pool_swap` | `asset`, `dir`, `amount_in`, `min_out` | `dir`="buy": = `amount_in` (ART); "sell": 0 | `out = in × 9,970 × R_out / (R_in × 10,000 + in × 9,970)`; refused if `out < max(min_out, 1)` |

The 0.30 % fee stays in the pool, so `R_token × R_art` never decreases. `GET /amm/quote` runs the same formula without
changing anything.

## 8a. Vaults: multisig, time locks / vesting, HTLC (rules v9)

A vault is a record that holds ART (counted in `custody_art`) or a token (balance of `custody:<id>`). Addresses and the
transaction format do not change. `asset` is optional everywhere: absent or "" = ART, else a token id; `amount` is
artoshi or smallest token units. ART put into a vault is the transaction's `amount`; tokens move from the sender's
balance. Each address may have at most 200 open vaults it created; a lock or HTLC ends at most 525,600 blocks ahead.

| Action | memo | amount | Rules |
|---|---|---|---|
| `msig_create` | `owners` (2–20 distinct addresses), `threshold` (1–owners) | 0 | anybody; owners are stored sorted, comma separated |
| `msig_deposit` | `msig`, `amount`, optional `asset` | ART: = `amount` | anybody may fill a multisig |
| `msig_propose` | `msig`, `to`, `amount`, optional `asset` | 0 | owners only; counts as the proposer's approval; at most 50 open proposals per multisig, shared equally between the owners; with threshold 1 it pays at once |
| `msig_approve` | `proposal` | 0 | another owner; the approval that reaches the threshold pays (refused when the multisig holds too little) and removes the proposal |
| `msig_cancel` | `proposal` | 0 | the proposer only |
| `lock_create` | `to`, `amount`, `start`, `end`, optional `cliff`, `asset` | ART: = `amount` | `0 ≤ start ≤ cliff ≤ end`, `height < end ≤ height + 525,600`; `cliff` defaults to `start`; `start == end` is a plain time lock |
| `lock_claim` | `lock` | 0 | the beneficiary `to`; pays `vested(h) − claimed`, where vested = 0 before `cliff`, `amount` from `end`, else `amount × (h − start) / (end − start)` (rounded down); refused when that is 0 |
| `htlc_create` | `to`, `amount`, `hash` (sha256, 64 lower-case hex), `timeout`, optional `asset` | ART: = `amount` | `height < timeout ≤ height + 525,600` |
| `htlc_claim` | `htlc`, `preimage` (1–64 bytes as lower-case hex) | 0 | **anybody**, while `height < timeout`, when sha256(preimage) = `hash`; pays `to`. The preimage becomes public in this transaction (what the other side of an atomic swap needs) |
| `htlc_refund` | `htlc` | 0 | **anybody**, from `timeout` on; pays the creator |
| `art_multisend` | `outputs`: 1–100 × {`to`, `amount`} | = the sum | pays every output in the same block (pool payouts, airdrops); no output to the sender; memo up to 32,768 characters |

**Atomic swap with another chain (e.g. BTC).** A has ART and wants BTC; B has BTC and wants ART.

1. A makes a random secret and its sha256 `H`, and locks the ART to B with `htlc_create` (hash `H`, a long timeout).
2. B checks it and locks the BTC to A in a BTC HTLC with the same `H` and a **shorter** timeout.
3. A takes the BTC by revealing the secret on the BTC chain; B reads it there and takes the ART with `htlc_claim`.
4. If A never reveals the secret, B refunds the BTC after its timeout and A refunds the ART after the longer one.
The one who knows the secret funds the lock with the longer timeout, so the other side always has time to use it.

## 9. Which actions carry ART (`amount`)

`public_mint` (price × qty), `listing_buy` (the price), `auction_bid` (the bid), `order_place` with side "buy" (the lock), `pool_create` and `pool_add` (the
`art` value), `pool_swap` with dir "buy" (`amount_in`). Every other asset action carries 0. A transaction whose amount differs
from the required value is refused (`... must burn exactly N artoshi`).

## 10. Limits (consensus)

| Constant | Value |
|---|---|
| `MAX_TOKEN_DECIMALS` | 18 |
| `MAX_TOKEN_SUPPLY` | 10^30 units |
| `MAX_TOKENS_PER_CREATOR`, `MAX_COLLECTIONS_PER_CREATOR` | 20 each |
| `MAX_COLLECTION_SUPPLY` | 100,000 items |
| `MAX_ROYALTY_BPS` | 1,000 (10 %) |
| `MAX_LISTINGS_PER_ADDRESS` | 200 (listings + auctions) |
| `MAX_ORDERS_PER_ADDRESS` | 50 |
| `MAX_FILLS_PER_ORDER` | 20 |
| `MIN_FILL_QUOTE` | 1,000 artoshi (minimum price, reserve, order value and fill) |
| `MAX_PRICE` | 10^15 artoshi per whole token |
| `MIN_AUCTION_BLOCKS` / `MAX_AUCTION_BLOCKS` | 6 / 20,160 |
| `AUCTION_EXTENSION_BLOCKS` | 6 |
| `MAX_LISTING_BLOCKS` | 100,000 (furthest expiry) |
| `NAME_MAX` / `SYMBOL_MAX` / `URI_MAX` | 32 / 8 / 128 characters |
| `MAX_BATCH_ITEMS` | 100 entries per batch action |
| `MAX_BATCH_MEMO` | 32,768 memo characters for batch actions (others: 4,096) |
| `MAX_MINT_PER_TX` | 20 (the highest `per_tx` a sale may set) |

`GET /assets/params` returns these values from the node itself.

## 11. REST (read only)

| Endpoint | Returns |
|---|---|
| `GET /assets/stats` | `active`, `activation_height`, record counts, ART in custody |
| `GET /assets/params` | the constants of section 10 |
| `GET /assets/address/<addr>` | token balances, items, LP shares, created tokens / collections, listings, auctions, bids, orders of an address |
| `GET /tokens?creator=&limit=&offset=` | tokens (big numbers as strings) |
| `GET /token/<id>` | one token, holder count, top 20 holders, its pool |
| `GET /collections?creator=&limit=&offset=` | collections |
| `GET /collection/<id>` / `GET /collection/<id>/items?owner=` | one collection (with `sale`, `sale_status` = live / not started / ended / sold out / closed, `remaining`) / its items |
| `GET /collection/<id>/minted/<addr>` | how many items an address took through the public mint |
| `GET /item/<collection>/<n>` | one item (with `custody` = the listing or auction holding it) |
| `GET /market/listings?seller=&kind=` / `GET /market/listing/<id>` | listings |
| `GET /market/auctions` / `GET /market/auction/<id>` | auctions and the current height |
| `GET /market/orderbook/<token>` | aggregated bid and ask levels |
| `GET /market/orders?owner=&asset=` | open orders |
| `GET /amm/pools` / `GET /amm/pool/<token>` | pools |
| `GET /amm/quote?asset=&dir=buy|sell&amount_in=` | the exact output of a swap now (`amount_out`, null if it would fail) |

Token amounts (`supply`, `balance`, `qty`, `rem`, `token`, `lp_total`) are returned as decimal strings, because they can
exceed 2^53.
