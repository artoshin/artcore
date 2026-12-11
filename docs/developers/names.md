# ArtNames: `name.art` addresses

An ArtName is a readable name (`alice.art`) that points to an address. It is a native record on chain (rules v8): no
contract, no registrar company. Names are rented by the year, anyone can renew them, and they can be sent, sold at a
fixed price or auctioned like any other asset. Exact rules: [21-assets.md section 5b](../21-assets.md#5b-artnames-rules-v8).

```sh
export ARTCOIN_NODE=http://localhost:5001 ARTCOIN_WALLET=my_wallet.json
alias art-assets="python -m artcoin.assets_cli"
```

## Rules and prices

| | |
|---|---|
| characters | 3–32 of `a-z 0-9 -`, not starting or ending with `-` (`.art` is added for display) |
| price per year | 3 characters 10 ART · 4 characters 7 ART · 5 characters 5 ART · 6 or more 3 ART |
| where it goes | 50 % miners of the last 100 blocks (by blocks found) · 12 % Community Grants · 38 % validators |
| available from | block 3,282 on mainnet (330 on testnet) |
| term | 1–10 years per payment; one year = 52,560 blocks; at most 10 years paid ahead |
| after expiry | 90 days (12,960 blocks) in which only a renewal is possible, then anyone may register it |

## Register, renew, send

```sh
art-assets name alice.art                       # status, owner, expiry, price; "available": true when free
art-assets --wait name-register alice 2         # 2 years: pays 2 x the yearly price
art-assets --wait name-renew alice.art 1        # anybody may renew any name
art-assets --wait name-primary alice            # show my address as alice.art
art-assets --wait name-primary --clear
art-assets --wait name-transfer alice ART1...   # give the name away (or to another name.art)
art-assets names --owner ART1...                 # names of an address and its primary name
```

## Paying to a name

`python cli.py send --to alice.art --amount 5 ...`, the web wallet's Send box, and the asset commands
`token-transfer` / `item-transfer` accept `name.art`. They ask the node where the name points **now**
(`GET /name/resolve/<name>`), show the address and send to it: the transaction itself carries the address, so a later
change of owner does not redirect a payment that is already signed. A name that is free, in its grace period or for
sale points nowhere and the payment is refused before signing.

## Selling names

```sh
art-assets --wait list-name alice 50 --expires 250000     # fixed price; the listing must end before the name expires
art-assets --wait auction-name alice 10 1008               # reserve 10 ART, one week of blocks
art-assets --wait buy <listing id>                          # same commands as every other listing / auction
```

While a name is for sale the chain holds it (`custody:<id>`): it cannot be sent, set as primary or registered by
anybody else, and it resolves to nobody. A sale pays 1 % to the validators and the rest to the seller; there is no
royalty.

## Building a name app or marketplace

The official wallet and explorer only *show* names and *pay* to them; buying and managing names is left to name apps
anyone can build:

| Read | |
|---|---|
| `GET /name/<name>` | `status` (active, grace, free, for_sale), `owner`, `expires`, `grace_ends`, `resolves_to`, `available`, `yearly_price` |
| `GET /name/resolve/<name>` | `{"address": ...}`, 404 when it points nowhere |
| `GET /names?owner=&limit=&offset=` | names, newest first; with `owner` also its `primary` |
| `GET /name/primary/<addr>` | the name an address is shown as |
| `GET /market/listings?kind=name`, `GET /market/auctions` | names for sale (auctions carry `name`) |
| `GET /assets/params` | `ARTNAME_*` constants (prices, year, grace) |

| Write (signed by the user's wallet) | memo | amount |
|---|---|---|
| `name_register` | `{"name":N,"years":Y}` | yearly price × Y |
| `name_renew` | `{"name":N,"years":Y}` | yearly price × Y |
| `name_transfer` | `{"name":N,"to":ADDR}` | 0 |
| `name_set_primary` | `{"name":N}` (`""` clears) | 0 |
| `listing_create` | `{"kind":"name","name":N,"price":P,"expires":H}` | 0 |
| `auction_create` | `{"name":N,"reserve":R,"duration":D,"min_increment_bps":B}` | 0 |

Memos are compact JSON with sorted keys, like every asset action ([trading.md](trading.md#hand-built-transactions)).
