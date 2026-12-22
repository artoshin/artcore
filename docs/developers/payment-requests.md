# Payment requests: `artcoin:` URIs, QR codes and pay links

A payment request tells a wallet who to pay, how much, and which invoice the payment settles. It travels as a QR code,
as an `artcoin:` URI, or as an https link to a `/pay` page. It works like Bitcoin's BIP21 and needs nothing from the
protocol: the payment is an ordinary `transfer` whose memo carries the invoice reference.

```
artcoin:ART1…?amount=4.5&label=Coffee%20Shop&message=Latte&invoice=INV-7K2QH9MA&exp=1797400000&net=testnet
https://testnet-explorer.artcoin.network/pay?to=ART1…&amount=4.5&label=Coffee%20Shop&invoice=INV-7K2QH9MA&exp=1797400000
```

| Field | Meaning |
|---|---|
| address (`to` in a link) | the receiving `ART1…` address. Required. |
| `name` | the receiver's ArtName, shown to the payer. The wallet checks that it still resolves to the address and refuses the request if it does not. |
| `amount` | ART as a decimal, at most 8 decimal places. Without it the payer types the amount. |
| `label` | who asks (a shop's name), up to 100 characters. |
| `message` | what the payment is for, up to 100 characters. |
| `invoice` | the request's reference: letters, digits and `. _ : # / -`, up to 64 characters. The payment's memo is exactly this text. |
| `exp` | unix time after which a wallet refuses to pay the request. |
| `net` | `mainnet` or `testnet`. A wallet on the other network refuses the request. |

An unknown parameter is ignored, except one that starts with `req-`: it means the receiver requires something, so a
wallet that does not know it refuses the request. `artcoin:coffee.art?amount=2` (a name instead of an address) is
accepted for typing by hand; the wallet resolves it and shows the address. A request that a shop prints or shows should
always carry the address: an ArtName can change owner, an address cannot.

## Paying

- **ArtCoin Wallet extension.** Paste the URI or the link into Send → To: the wallet fills the amount, shows the
  label, invoice and expiry on the review screen, checks the name and the expiry again right before signing, and puts
  the invoice in the memo. A website asks the extension to pay with `art_pay` (no connection needed):

  ```js
  const r = await window.artcoin.request({ method: 'art_pay', params: { request: 'artcoin:ART1…?amount=4.5&invoice=INV-7' } });
  // r = { hash, id, nonce, to, amount, invoice }
  ```

- **The `/pay` page** of the explorer shows the request, its QR code and a *Pay with ArtCoin Wallet* button, and watches
  for the payment.

## Receiving: is the invoice paid?

Read the receiver's history; `pending` holds transactions still in the mempool, with their memo:

```
GET /address/<receiver>/txs?type=art&limit=50
```

A request is paid by a `transfer` to the receiver, from another address, whose `memo` equals the invoice and whose
`amount` is at least the requested amount. Shown in order of certainty:

| Seen as | Meaning |
|---|---|
| in `pending`, `instant_locked: false` | the payment is in the mempool: not final yet |
| in `pending`, `instant_locked: true` | **paid**: the validators locked it (InstantLock); a conflicting spend is refused by every node. Usually within a second. |
| in `txs` | confirmed in the block `block_idx` |

The extension's *Receive → Request a payment* does this for you: it makes the invoice reference, shows the QR code and
the link, and turns to *Paid (Instant) ✓* when the payment is locked.

The parser used by the extension and the `/pay` page is one file, `apps/wallet-extension/popup/payuri.js`
(`ArtPay.parse`, `build`, `link`, `expired`, `memo`, `pays`, `newInvoice`); it also loads in Node with `require`.
