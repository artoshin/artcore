# artcoin-sdk

JavaScript SDK for [ArtCoin](https://github.com/artoshin/artcore): seed phrases and addresses, transaction signing,
builders for every on-chain action (ART, ArtNames, tokens, NFT collections, marketplace, auctions, order book, AMM,
multisig, vesting, HTLC, staking, governance), a REST client for nodes, and `connect()` for the ArtCoin Wallet
browser extension. Node.js 18+ and browsers. Two dependencies: `@noble/curves` and `@noble/hashes`.

The SDK is **not** published on npm: a package with this name there is not ours. Download the one-file build and put it next to
your page or script (Node.js needs `"type": "module"` in `package.json`):

```sh
curl -LO https://raw.githubusercontent.com/artoshin/artcore/main/apps/sdk/dist/artcoin-sdk.js
```

```js
import { ArtcoinClient, Wallet, actions, toArtoshi } from './artcoin-sdk.js';

const client = new ArtcoinClient({ network: 'testnet' });
const wallet = Wallet.fromMnemonic(process.env.SEED);
const { hash } = await client.send(wallet, actions.transfer('ART1…', toArtoshi('2.5')));
await client.waitFor(hash);
```

In a web page, let the user's wallet sign:

```js
import { connect, actions } from './artcoin-sdk.js';
const session = await connect();
await session.send(actions.nameRegister('mygallery', 1));
```

Docs: [docs/developers/sdk.md](../../docs/developers/sdk.md) and
[docs/developers/wallet-connect.md](../../docs/developers/wallet-connect.md). Example page: `examples/demo-dapp`.

`npm test` runs the unit tests (vectors from the Python reference wallet). `npm run build` writes the single-file
browser module `dist/artcoin-sdk.js`.

MIT License.
