# Wallet connect (`window.artcoin`)

The ArtCoin Wallet extension (Chrome, Brave, Edge; version 0.3.0 or later) gives every web page a `window.artcoin`
provider. A dApp asks it for the user's address, asks it to send transactions and to sign messages. The user approves
each request in a window of the extension that shows the site and what the request does; the private key stays in the
extension and the page never sees it.

## With the SDK

```js
import { connect, actions, toArtoshi } from 'artcoin-sdk';      // or './artcoin-sdk.js' (dist/)

const s = await connect();                                    // opens the "Connect" window the first time
console.log(s.address, s.network, s.chainId);

const { hash, id } = await s.send(actions.nameRegister('mygallery', 1));
const proof = await s.signMessage('Sign in to example.app\nnonce: 8f3a…');

s.on('accountsChanged', ([address]) => { /* the user switched account */ })
 .on('chainChanged', (chainId) => { /* the user switched mainnet / testnet */ })
 .on('disconnect', () => { /* the user disconnected this site */ });
```

`s.send` accepts any builder of [sdk.md](sdk.md). To follow the transaction, use an `ArtcoinClient` on the same network:
`await new ArtcoinClient({ network: s.network }).waitFor(hash)`.

A complete page: [`apps/sdk/examples/demo-dapp/index.html`](../../apps/sdk/examples/demo-dapp/index.html).

## Without the SDK

```js
const p = window.artcoin;                    // undefined until the extension has injected it: listen for 'artcoin#initialized'
const [address] = await p.request({ method: 'art_requestAccounts' });
const { hash } = await p.request({ method: 'art_sendTransaction', params: {
  tx_type: 'transfer', recipient: 'ART1…', amount: 150000000, memo: '' } });
```

| Method | Params | Result | Asks the user |
|---|---|---|---|
| `art_requestAccounts` | – | `[address]` | the first time per site |
| `art_accounts` | – | `[address]`, or `[]` when the site is not connected | no |
| `art_chainId` | – | the chain id the wallet is set to (`e0f2397cb08cmain` or `f685ca41cb85test`) | no |
| `art_network` | – | `{ network, chainId }` | no |
| `art_sendTransaction` | `{ tx_type, recipient, amount, memo, fee? }` | `{ hash, id, nonce }` once the node accepted it | yes |
| `art_signMessage` | `{ message }` (text, up to 4,096 characters) | `{ address, public_key, message, signature }` | yes |
| `art_pay` | `{ request }`: an `artcoin:` URI or a `…/pay` link ([payment requests](payment-requests.md)) | `{ hash, id, nonce, to, amount, invoice }` | yes; no connection needed |
| `wallet_disconnect` | – | `true` | no |

`art_sendTransaction` takes the action fields only: the wallet adds the sender, nonce, timestamp, chain id and the
minimum fee (a `fee` below the minimum is refused, one above 10× the minimum is shown as a warning). `amount` is integer
artoshi; `memo` is the action's JSON as a string. Shielded pool and private staking actions cannot be requested by a site.
The hash comes back when a node accepted the transaction into its mempool, not when it is confirmed.

Errors are thrown with a `code`:

| Code | Meaning |
|---|---|
| 4001 | the user rejected the request (pressed Reject or closed the window) |
| 4100 | the site is not connected: call `art_requestAccounts` first |
| 4200 | unknown method |
| 4900 | the extension was updated or reloaded: reload the page |
| -32602 | invalid parameters (the message says which) |
| -32603 | anything else, e.g. the node refused the transaction: the message is the node's reason |

## What the user sees

* **Connect:** the site's host and page title, the account and network. A site can be connected and disconnected in
  the extension's Settings ("Connected websites"). Connecting shares the address only.
* **Send:** the action's name ("Register an ArtName", "Buy a listing", …), the ART leaving the wallet, the fields of the
  action, the fee, the total, the network and the account, with the raw memo one click away. A locked wallet asks for
  its password in the same window.
* **Sign a message:** the exact text. A message signature cannot be replayed as a transaction (see [sdk.md](sdk.md)).

## Security notes for dApp authors

* Show the user what you are about to request before you request it; the wallet shows the raw fields, your page can
  explain them.
* Never ask users for a seed phrase or private key. A page that does is a phishing page.
* Verify a login signature on your server with `verifyMessage` and a nonce your server issued.
* Read balances and state from your own node or the public one; the provider deliberately exposes only the address.

## How it works

`inpage.js` (page world) defines `window.artcoin` and talks to `content.js` (the extension's isolated world, top frame
only) through `window.postMessage`. The content script forwards to the service worker (`background.js`), which answers
read-only calls itself and, for a request that needs the user, stores it and opens `approve.html`. That window signs
with the same code as the popup (`core.js`) and answers the tab directly. The site's origin is taken from Chrome
(`sender.origin`), never from the page. The service worker keeps no state in memory; connected sites are in
`chrome.storage.local`, waiting requests in `chrome.storage.session`.
