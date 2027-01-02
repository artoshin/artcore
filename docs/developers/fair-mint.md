# Fair mints and app fees: building a launchpad

ArtCoin has no smart contracts, so the things a launchpad needs are built into the chain (on mainnet app fees start
with ArtNames at block 3,282 and fair mints with the other assets at block 52,500; both are live on testnet). Exact rules: [21-assets.md, sections 4a and
4b](../21-assets.md#4a-fair-mint-rules-v11).

* **Fair mint**: a token that anyone mints in fixed lots until it is sold out, like an inscription token. The creator
  sets the rules once (lot size, number of lots, price, limits) and can never mint more.
* **App fee**: your app takes a fee on the actions it builds (deploys, mints, trades), paid by the user in the same
  transaction and shown in their wallet. Your revenue does not depend on anyone's permission.

Everything below is read from and sent to any node; a launchpad needs no backend of its own.

## The money

For a paid mint of `price × qty`:

| Who | Share |
|---|---|
| validator pool | 1 % |
| the token's pool reserve | `pool_bps` of the rest (only if the creator set a reserve) |
| the creator | the remainder, in the same block |
| your app | your `app_fee`, on top, if you set one |

## Deploy

```js
import { ArtcoinClient, actions, withAppFee, connect } from './artcoin-sdk.js';

const APP = 'ART1…your app address';
const w = await connect();                       // the user's ArtCoin Wallet (extension)
const deploy = actions.fairCreate({
  name: 'Ordinal Cats', symbol: 'OCAT', decimals: 0,
  per_mint: 1000, mints: 21000,                  // 21,000 lots of 1,000 = 21,000,000 to the public
  price: 10_000_000,                             // 0.1 ART per lot (0 = a free mint)
  per_tx: 10, per_block: 50, per_address: 0,     // anti-bot limits; per_block spreads the mint over blocks
  premine: 2_100_000, premine_unlock: 0,         // optional: creator share (premine + pool_tokens <= 50 %)
  pool_tokens: 4_200_000, pool_bps: 5000,        // optional: pool with locked liquidity when the mint ends
});
const { id } = await w.send(withAppFee(deploy, { to: APP, amount: 100_000_000 }));   // 1 ART to your app
```

`id` is the token id. A deploy without an app fee is just `w.send(deploy)`.

## Mint

```js
const c = new ArtcoinClient({ network: 'testnet' });
const mint = await c.actions.fairMint({ asset: id, qty: 5 });            // reads the price from the node
await w.send(withAppFee(mint, { to: APP, amount: 1_000_000 }));          // 0.01 ART per mint to your app
```

A mint that does not fit in a block (`per_block`) is not lost: it waits in the mempool for the next block.

## Read

| Endpoint | What |
|---|---|
| `GET /fairs?status=live&sort=progress` | fair mints; `status` live, not started, ended, done or all; `sort` progress, newest or minters |
| `GET /fair/<id>` | one token and its mint: `fair.status`, `price`, `per_mint`, `minted` / `mints`, `remaining`, `progress_bps`, `minters`, `room_next_block`, the pool once it exists |
| `GET /fair/<id>/minted/<address>` | lots an address took (for `per_address`) |
| `GET /tokens?sort=holders` | every token with holders, liquidity, price and market cap (`fair`: true for fair tokens) |
| `GET /assets/params` | `FAIR_*` limits, `APP_FEE_MAX`, `APP_FEE_TYPES` |

SDK: `c.fair(id)`, `c.fairs({ status, sort })`.

## After the mint

* With a pool reserve, the pool opens by itself when the last lot is minted (or when anyone sends `fairClose(id)` after
  `end`). Its liquidity is locked forever. Show that: it is the strongest trust signal a token can have.
* `fairUnlock(id)`: the creator releases a locked premine once `premine_unlock` is reached.
* Trading: the order book (`orderPlace`) and the pool (`poolSwap`) both accept `withAppFee`, so your app earns on
  trades too. Set the fee yourself, for example a percentage of the trade computed in your app.

## Command line

```sh
python -m artcoin.assets_cli --wallet me.json fair-create "Ordinal Cats" OCAT 1000 21000 --price 0.1 --per-tx 10 --per-block 50
python -m artcoin.assets_cli --wallet me.json --app-fee ART1… 0.01 fair-mint <id> 5
python -m artcoin.assets_cli fairs --status all
```

## Good practice for launchpads

* Show the creator share (premine and pool reserve), whether the premine is locked and whether liquidity is locked.
* Show how many different addresses minted (`minters`), not only the progress: one address can fill a mint.
* Symbols are not unique. Show the token id, and the ✓ of the [verified registry](token-registry.md).
