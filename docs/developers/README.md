# ArtCoin for developers

ArtCoin has no smart contracts. Tokens, NFT collections, a marketplace, an order book and AMM pools are built into the
protocol: you create and use them with signed transactions, and every node answers questions about them over a REST API.
There is no contract to write or audit and no indexer to run.

| Guide | What it covers |
|---|---|
| [Quick start](#quick-start) | a wallet, test ART, your first token in five commands |
| [tokens.md](tokens.md) | create, send, mint and burn fungible tokens |
| [nfts.md](nfts.md) | NFT collections and items, metadata, royalties; ArtNFTs from mining |
| [vaults.md](vaults.md) | Multisig, vesting and time locks, HTLC swaps, ART multisend |
| [names.md](names.md) | ArtNames (`name.art`): register, renew, pay to a name, sell; building a name app |
| [launch.md](launch.md) | launching a collection or a token: public mint, batch mint, auctions, liquidity, airdrops |
| [trading.md](trading.md) | marketplace, auctions, order book and AMM pools in detail |
| [rest-api.md](rest-api.md) | every read endpoint of a node |
| [sdk.md](sdk.md) | the JavaScript SDK: keys, signing, every action, the node client, sign-in with ArtCoin |
| [payment-requests.md](payment-requests.md) | `artcoin:` payment requests, QR codes and `…/pay` links; invoices a shop can match to payments |
| [wallet-connect.md](wallet-connect.md) | `window.artcoin`: connect a website to the ArtCoin Wallet extension |
| [token-registry.md](token-registry.md) | get a ✓ for your token or collection in the explorer |
| [fair-mint.md](fair-mint.md) | build a launchpad: fair-mint tokens anyone can mint, and app fees for your app |
| [stress-test.md](stress-test.md) | load-test a testnet node: every fair-mint type, app fees, pools, and a 5,000-transaction flood |
| [../TX_HASH_SPEC.md](../TX_HASH_SPEC.md) | the transaction format, hash, signature and fee, with Python and JavaScript examples |
| [../21-assets.md](../21-assets.md) | the exact consensus rules of every asset action |

## What to know first

* **Activation.** ArtNames and app fees switch on at block **3,282**, ArtNFT transfers at **6,562**, tokens / collections / market /
  vaults at **52,500** on mainnet (330 / 660 / 1,100 on testnet). `GET /assets/stats` says whether assets are active.
* **Everything is an action.** Each operation is one transaction with a `tx_type` (for example `token_create`) and its
  parameters as JSON in `memo`. It costs the normal network fee (a few thousand artoshi), paid to the miner. Creating a
  token, a collection or an item costs nothing more.
* **Up to 25 waiting transactions per address.** An address may queue up to 25 unconfirmed transactions, actions included;
  the node checks each one on the state the earlier ones will leave, and a block can take them all. On testnet a block comes
  every ~30 seconds, on mainnet every ~10 minutes. For bulk work there are batch actions (100 items minted, 100 items moved
  or 100 token payments in one transaction) and a native public mint where buyers mint for themselves. An action that a
  block made impossible (someone else bought the item first, the listing was cancelled) is dropped from the mempool after
  that block and costs nothing.
* **Ids, not symbols.** A token or collection is identified by its 16-character id (the first 16 hex characters of the
  transaction that created it). Symbols are not unique; always show and use the id.
* **Integers.** ART amounts are integers in artoshi (1 ART = 100,000,000 artoshi); token amounts are integers in the token's
  smallest unit (1 token = 10^decimals units). The command-line tool converts decimal input for you.
* **Fees of trades go to validators.** Every marketplace sale pays 1 % and every order-book fill 0.1 % to the validator pool;
  the seller pays it. Collection royalties go to the collection's creator.

## Tools

Both come with the node package (`artcoin-node-<ver>.zip`) and the full source (`artcore-<ver>.zip`). Run them from the
package folder with its virtual environment active.

* `python -m artcoin.assets_cli` — every asset action and read (`--help` lists them). It signs locally with your wallet file
  and sends the transaction to any node: your keys never leave your computer.
* `python tools/token_deploy.py` — a guided token tool (create, list, info, transfer, mint) that checks every rule before
  sending and waits for the confirmation.

The web wallet (`/wallet` on any node) shows token and NFT balances once assets are active.

## Quick start

On testnet, with the node package unpacked and a node running at `http://localhost:5001` (see the main README):

```sh
. .venv/bin/activate
python cli.py wallet dev.json --no-encrypt           # a testnet wallet; copy the address it prints
```

Get some testnet ART: the [faucet](https://faucet.artcoin.network) sends 5 test ART to your address. Or mine a few blocks
(`python cli.py node --testnet --peer seed1.artcoin.network:5001 --payout <address>`). Then:

```sh
export ARTCOIN_NODE=http://localhost:5001 ARTCOIN_WALLET=dev.json

python -m artcoin.assets_cli info                                    # "active": true ?
python -m artcoin.assets_cli --wait token-create "Dev Token" DEV --decimals 8 --supply 1000000
python -m artcoin.assets_cli tokens                                  # your token and its id
python -m artcoin.assets_cli balance <your address>
```

The `token-create` command prints the transaction hash and the new token's id:

```
submitted: ok
tx: ef1af3f3ac0e5118c178dc4eca074fd7733eb058024d326403792e593a570af5
token id: ef1af3f3ac0e5118
confirmed in block 4
```

From here: [tokens.md](tokens.md) to send and manage it, [nfts.md](nfts.md) for a collection, [launch.md](launch.md) to sell.

## Building your own client

Any language works. A client needs to:

1. read `next_nonce` and `chain_id` from `GET /address/<address>`;
2. build the transaction and its memo ([TX_HASH_SPEC.md](../TX_HASH_SPEC.md), [21-assets.md](../21-assets.md));
3. hash and sign it (ECDSA secp256k1, low-S);
4. `POST /tx/receive`, then follow `GET /tx/<txid>` until it has `block_idx`.

The node dry-runs every action before it accepts it, so a mistake (wrong owner, too little balance, a missing key in the
memo) comes back at once with the reason, and costs nothing.
