# Fungible tokens

A token is created by one transaction (`token_create`). Its creator receives the initial supply; nobody needs to deploy or
audit code. Exact rules: [21-assets.md section 4](../21-assets.md#4-fungible-tokens).

The examples use the asset command-line tool from the node package:

```sh
export ARTCOIN_NODE=http://localhost:5001   # any node
export ARTCOIN_WALLET=my_wallet.json        # the wallet that signs
alias art-assets="python -m artcoin.assets_cli"
```

Add `--wait` before the command name to return only after the block confirms it. Without it, several commands from one
wallet can follow each other at once (up to 25 waiting transactions per address).

## Decide the parameters

| Parameter | Meaning | Rules |
|---|---|---|
| name | display name, e.g. `Game Gold` | 1–32 characters, printable ASCII or Cyrillic, single spaces |
| symbol | ticker, e.g. `GOLD` | 1–8 characters `A–Z 0–9`; not unique, some words are reserved (ART, BTC, USDT, ...) |
| decimals | how divisible one token is | 0–18; 8 is like ART, 0 makes whole units only |
| supply | tokens created now, credited to you | up to 10^30 smallest units |
| mintable | can you create more later? | `false`: the supply is fixed for ever. `true`: you can mint up to `max_supply` |
| max_supply | ceiling for minting | ≥ supply; for a fixed token it equals the supply |
| uri | optional link to a description or logo | `ipfs://`, `ar://` or `https://`, ≤ 128 characters |

Each address can create at most 20 tokens.

## Create

A fixed supply of 1,000,000 tokens with 8 decimals:

```sh
art-assets --wait token-create "Game Gold" GOLD --decimals 8 --supply 1000000
```
```
submitted: ok
tx: ef1af3f3ac0e5118c178dc4eca074fd7733eb058024d326403792e593a570af5
token id: ef1af3f3ac0e5118
confirmed in block 34
```

A mintable token that starts at zero and can grow to 1,000,000 whole units:

```sh
art-assets --wait token-create "Arcade Credits" CRED --decimals 0 --supply 0 --mintable --max-supply 1000000
```

The guided tool checks everything first, shows a summary and waits for the block:

```sh
python tools/token_deploy.py create --wallet my_wallet.json --node http://localhost:5001 \
       --name "Game Gold" --symbol GOLD --supply 1000000 --decimals 8
```

The memo the tools send for the first example (amounts are smallest units: 1,000,000 × 10^8):

```json
{"decimals":8,"mintable":false,"name":"Game Gold","supply":100000000000000,"symbol":"GOLD"}
```

## Look it up

```sh
art-assets tokens                     # all tokens: id, symbol, name, supply
art-assets token ef1af3f3ac0e5118     # one token: creator, supply, holders, top holders, pool
art-assets balance ART1...            # every token, item and LP share an address holds
```

Or over REST: `GET /token/<id>`, `GET /tokens?creator=ART1...`, `GET /assets/address/<address>`.

## Send

```sh
art-assets --wait token-transfer ef1af3f3ac0e5118 ART1...recipient... 2500.5
```

Amounts are whole tokens with up to `decimals` decimal places; add `--units` to give smallest units instead. Memo:
`{"amount":250050000000,"asset":"ef1af3f3ac0e5118","to":"ART1..."}`.

## Send to many at once

`token_multisend` pays up to 100 addresses in one transaction. Put one `address amount` per line in a file (`#` starts a
comment); a longer file is sent as several transactions in a row:

```sh
cat > airdrop.txt <<'EOF'
ART1...first...   1000
ART1...second...  250.5
EOF
art-assets --wait multisend ef1af3f3ac0e5118 airdrop.txt
```

Memo of one transaction: `{"asset":"ef1af3f3ac0e5118","outputs":[{"amount":100000000000,"to":"ART1..."},...]}`.

## Mint more (mintable tokens, creator only)

```sh
art-assets --wait token-mint 60f3f457d917c3b7 ART1...recipient... 5000
```

Refused when the token is not mintable or the new supply would pass `max_supply`.

## Burn

Any holder can destroy tokens it holds; the supply goes down. For a fixed-supply token the maximum goes down with it, so it
stays fixed.

```sh
art-assets --wait token-burn ef1af3f3ac0e5118 100
```

## Give it a market

Three ways to let people buy and sell it, described in [trading.md](trading.md):

* list a lot at a fixed price (`list-token`);
* place sell and buy orders on the order book (`order`);
* open an AMM pool with tokens and ART so anyone can swap at any time (`pool-create`).

## Errors you may see

| Message | Meaning |
|---|---|
| `Invalid token symbol (1-8 characters A-Z, 0-9)` | lowercase letters, a dash or a symbol that is too long |
| `Name or symbol is reserved` | ART, BTC, USDT, OFFICIAL ... (case, spaces and Cyrillic look-alikes are ignored) |
| `A token that is not mintable must have max_supply equal to supply` | drop `--max-supply` or add `--mintable` |
| `Token limit per creator reached` | 20 tokens per address |
| `Only the creator can mint` / `Token is not mintable` | minting rules |
| `Insufficient token balance` | the sender holds fewer units than it sends |
| `Too many unconfirmed transactions from this address (max 25)` | wait for a block (`--wait`) |
| `token_create must burn exactly 0 artoshi (got N)` | a hand-built transaction carried an `amount` |
