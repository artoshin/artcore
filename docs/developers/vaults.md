# Vaults: multisig, vesting and time locks, HTLC swaps, ART multisend

Rules v9 adds four tools that hold ART or tokens on chain under conditions, without smart contracts: the chain itself
keeps the funds in a vault record and pays them out when the condition is met. Exact rules:
[21-assets.md section 8a](../21-assets.md#8a-vaults-multisig-time-locks-vesting-htlc-rules-v9).

```sh
export ARTCOIN_NODE=http://localhost:5001 ARTCOIN_WALLET=my_wallet.json
alias art-assets="python -m artcoin.assets_cli"
```

Amounts are ART, or whole tokens with `--asset <token id>` (`--units` for smallest units). Commands that create a
vault print its id. Read any vault with `art-assets vault <id>`, all of an address with `art-assets vaults ART1...`.

## Multisig (m-of-n)

A shared account for a team, a treasury or an exchange: owners propose payments, and a payment leaves only when
enough owners approve it.

```sh
art-assets --wait msig-create ART1aaa... ART1bbb... ART1ccc... --threshold 2     # -> multisig id
art-assets --wait msig-deposit <msig> 100                          # anybody can fill it (ART)
art-assets --wait msig-deposit <msig> 5000 --asset <token>         # or tokens
art-assets --wait msig-propose <msig> ART1ddd... 25                # an owner proposes (and approves) -> proposal id
art-assets --wait msig-approve <proposal>                          # a second owner: paid now (2 of 3)
art-assets --wait msig-cancel <proposal>                           # the proposer withdraws an open proposal
```

2 to 20 owners; at most 50 open proposals per multisig, shared equally between the owners (50 / owners each). With threshold 1 a proposal pays at once.

## Vesting and time locks

Lock ART or tokens for somebody until a block height, or release them gradually: team and investor tokens of a launch,
a salary, a savings lock.

```sh
art-assets --wait lock-create ART1team... 1000000 --asset <token> --start 120000 --end 172560 --cliff 133140
#   1,000,000 tokens vest linearly over a year from block 120000, nothing before the cliff (3 months)
art-assets --wait lock-create ART1me... 50 --start 130000 --end 130000      # plain time lock: 50 ART at block 130000
art-assets --wait lock-claim <lock>                                         # the beneficiary takes what is free
```

`art-assets vault <lock>` shows `claimable` now. Locks cannot be cancelled: once created, the beneficiary will get
everything.

## HTLC: trustless swaps with other chains

A hash time-locked contract pays `to` whoever shows the secret before the timeout, else it goes back to the creator.
The same secret on both chains makes a cross-chain swap atomic (see the sequence in the specification).

```sh
art-assets htlc-secret                                    # makes a secret and its hash (keep the secret private)
art-assets --wait htlc-create ART1bob... 10 --hash <hash> --timeout 140000
art-assets --wait htlc-claim <htlc> <secret hex>          # anybody may submit it; the ART goes to `to`
art-assets --wait htlc-refund <htlc>                      # from the timeout block on: back to the creator
```

## ART multisend

One transaction pays up to 100 addresses (pool payouts, airdrops, salaries). A file with one `address amount` per line:

```sh
art-assets --wait multisend-art payouts.txt               # longer files are sent as several transactions
```

## Building on vaults

| Read | |
|---|---|
| `GET /vault/<id>` | a multisig (owners, threshold, ART, tokens, open proposals), a proposal, a lock (`claimable`) or an HTLC |
| `GET /vaults?address=` | multisigs it owns, locks and HTLCs it created or receives |
| `GET /assets/params` | `MSIG_MAX_OWNERS`, `MSIG_MAX_PROPOSALS`, `MAX_LOCK_BLOCKS`, `MAX_VAULTS_PER_ADDRESS` |

| Write | memo | amount |
|---|---|---|
| `msig_create` | `{"owners":[A,B,C],"threshold":2}` | 0 |
| `msig_deposit` | `{"msig":ID,"amount":N}` (+`asset`) | N for ART, else 0 |
| `msig_propose` | `{"msig":ID,"to":ADDR,"amount":N}` (+`asset`) | 0 |
| `msig_approve` / `msig_cancel` | `{"proposal":ID}` | 0 |
| `lock_create` | `{"to":ADDR,"amount":N,"start":S,"end":E}` (+`cliff`, `asset`) | N for ART, else 0 |
| `lock_claim` | `{"lock":ID}` | 0 |
| `htlc_create` | `{"to":ADDR,"amount":N,"hash":H,"timeout":T}` (+`asset`) | N for ART, else 0 |
| `htlc_claim` | `{"htlc":ID,"preimage":HEX}` | 0 |
| `htlc_refund` | `{"htlc":ID}` | 0 |
| `art_multisend` | `{"outputs":[{"to":ADDR,"amount":N},...]}` | the sum |
