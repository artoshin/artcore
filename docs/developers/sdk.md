# JavaScript SDK

`artcoin-sdk` (source: [`apps/sdk`](../../apps/sdk)) does in JavaScript what the Python wallet does: seed phrases,
addresses, transaction signing, every action type and the node's REST API. It runs in Node.js 18+ and in browsers.
For a website, prefer the wallet extension ([wallet-connect.md](wallet-connect.md)) so your page never holds a key;
use the SDK's own `Wallet` for servers, bots and scripts.

The SDK is one file without dependencies. It is **not** published on npm: a package with this name there is not ours. Download it
from the repository and put it next to your page or script (Node.js needs `"type": "module"` in `package.json`):

```sh
curl -LO https://raw.githubusercontent.com/artoshin/artcore/main/apps/sdk/dist/artcoin-sdk.js
```

```html
<script type="module">
  import { connect, actions, toArtoshi } from './artcoin-sdk.js';
</script>
```

## A script that sends ART

```js
import { ArtcoinClient, Wallet, actions, toArtoshi, fromArtoshi } from './artcoin-sdk.js';

const client = new ArtcoinClient({ network: 'testnet' });              // or { node: 'http://localhost:5001', network: 'testnet' }
const wallet = Wallet.fromMnemonic(process.env.SEED);                   // the same address as the web wallet for this phrase

console.log(fromArtoshi(await client.balance(wallet.address)), 'ART');
const { hash } = await client.send(wallet, actions.transfer('ART1…', toArtoshi('2.5')));
await client.waitFor(hash);                                             // resolves when a block contains it
```

`client.send` reads the next nonce, checks that the node is on the chain the client expects (mainnet and testnet are
pinned by their genesis hash; `network: 'custom'` with `chainId` for a private chain), pays the minimum fee, signs and
posts. `client.sendMany(wallet, [a, b, c])` sends up to 25 at once with consecutive nonces.

## Actions

Every builder returns `{ tx_type, recipient, amount, memo }` and does nothing on its own. ART amounts are integer
artoshi (`toArtoshi('1.5')` → `150000000n`); token amounts are integer base units (`10^decimals` per token, BigInt
for large values). Ids of what an action creates are the first 16 hex characters of its hash: `send()` returns it as `id`.

```js
const { id: token } = await client.send(wallet, actions.tokenCreate({ name: 'Paint', symbol: 'PNT', decimals: 2, supply: 1_000_000 }));
await client.send(wallet, actions.tokenTransfer(token, 'ART1…', 5000));               // 50.00 PNT

const { id: col } = await client.send(wallet, actions.collectionCreate({ name: 'Sketches', symbol: 'SKT', base_uri: 'ipfs://…/' }));
await client.send(wallet, actions.itemMintBatch(col, [{ to: wallet.address, uri: 'ipfs://…/1.json' }]));
const { id: listing } = await client.send(wallet, actions.listingCreate({ collection: col, token: 1 }, toArtoshi(5)));

await client.send(buyer, client.actions.listingBuy(listing));                           // reads the price from the node
await client.send(wallet, actions.nameRegister('mygallery.art', 2));                    // 6 ART: 3 ART a year for 6+ characters
await client.send(wallet, actions.nameSetPrimary('mygallery'));
```

| Group | Builders |
|---|---|
| ART | `transfer`, `artMultisend` |
| ArtNFTs, validators, staking | `nftTransfer`, `nftMerge`, `validatorRegister`, `validatorSetName`, `validatorExit`, `validatorCommission`, `stake`, `unstake`, `claim` |
| Governance | `govProposeText`, `govProposeFeature`, `govVote` |
| ArtNames | `nameRegister`, `nameRenew`, `nameTransfer`, `nameSetPrimary` (prices: `artNamePrice`) |
| Tokens | `tokenCreate`, `tokenTransfer`, `tokenMint`, `tokenBurn`, `tokenMultisend` |
| Collections | `collectionCreate`, `itemMint`, `itemMintBatch`, `itemTransfer`, `itemTransferBatch`, `itemBurn`, `collectionSaleOpen`, `collectionSaleClose`, `publicMint` |
| Market | `listingCreate`, `listingCancel`, `listingBuy`, `auctionCreate`, `auctionBid`, `auctionSettle`, `auctionCancel` |
| Order book, AMM | `orderPlace`, `orderCancel`, `poolCreate`, `poolAdd`, `poolRemove`, `poolSwap` |
| Vaults | `msigCreate`, `msigDeposit`, `msigPropose`, `msigApprove`, `msigCancel`, `lockCreate`, `lockClaim`, `htlcCreate`, `htlcClaim`, `htlcRefund` |

`client.actions` has the same builders; its `listingBuy`, `publicMint` and `orderPlace` (buy side) look up the price or
the token's decimals first, because the ART they carry must match the node's state exactly. Shielded pool and private
staking actions need ring signatures over the wallet's own notes and are left to the wallets.

The rules each action is checked against are in [21-assets.md](../21-assets.md); the guides next to this page
explain them by task.

## Reading

`client.get(path)` calls any endpoint of [rest-api.md](rest-api.md). Shortcuts: `account`, `balance` (spendable artoshi),
`nextNonce`, `stats`, `fee`, `block`, `transaction`, `assetsOf`, `token`, `collection`, `item`, `listing`, `pool`,
`validators`, `params`, `resolveName('alice.art')`, `primaryName(address)`.

## Sign in with ArtCoin

A login proves a user owns an address without a transaction:

```js
// in the browser, through the wallet extension
const session = await connect();
const proof = await session.signMessage(`Sign in to example.app\nnonce: ${nonceFromServer}`);

// on the server
import { verifyMessage } from './artcoin-sdk.js';
if (verifyMessage(proof) && proof.message.includes(nonceFromServer)) { /* proof.address is the user */ }
```

The signed text starts with `"\x19ArtCoin Signed Message:\n" + <byte length> + "\n"`, so a message signature can never
be submitted as a transaction. Use a fresh nonce per login so a signature cannot be replayed.

## Keys

* `Wallet.fromMnemonic(phrase, account = 0)`: account 0 is the wallet's main address; 1, 2, … are the further accounts
  of the same phrase (`cli.py rotate`). Keys follow BIP39 / BIP32 / BIP44 ([seed derivation](../33-seed-derivation.md)); a
  phrase made by wallet 0.7 or earlier needs `Wallet.fromMnemonic(phrase, 0, { scheme: 'v2' })`.
* `Wallet.fromPrivateKey(hex)`: 128 hex characters (the wallets' "Show private key" export: key + rescue commitment)
  restores the same address; a bare 64-hex key has no rescue commitment and so a different address.
* `wallet.privateKey` is not enumerable and is left out of `JSON.stringify(wallet)`. Keep seeds in environment
  variables or a secret store, never in source code.

## Tests

`npm test` checks addresses and keys against the Python wallet, the golden transaction hashes of
[TX_HASH_SPEC.md](../TX_HASH_SPEC.md), signatures, fees, units and every builder. `test_sdk_live.py` in the repository
root runs `test/live.mjs` against a regtest node: transfers, names, tokens, NFTs, the market, a public sale, AMM, the
order book, HTLC, multisig and vesting, all confirmed in blocks.
