# Stress testing fair mints and throughput

`tools/stress_fair.py` runs every kind of fair mint against a live testnet node, checks the result of each one, and
then floods the node with transactions to measure what it can take. Run it on a machine that runs a node, from the
node's folder and with the node's Python, once the chain has passed the fair-mint activation height (testnet: block
20,000).

The wallets it creates are throw-away wallets. Their private keys are written in clear text to
`~/artcoin_fairstress/wallets.json` (mode 600). Use it on testnet only.

## 1. Let your own node accept the flood

A node takes 100 transactions per minute from one IP address. That protects public nodes, but it would turn most of
the flood away before it reaches the mempool. Raise the limit on your own node only, by starting it with:

```bash
ARTCOIN_TX_RATE="100000 per minute" ARTCOIN_READ_RATE="100000 per minute" ./start-node.sh 1
```

Without this the test still runs, and the report then shows how the rate limit behaves (`HTTP 429 rate limit`).

## 2. See the plan

```bash
venv/bin/python tools/stress_fair.py --wallet wallets/miner1.json --plan
```

It prints how many wallets get which role, how many transactions the scenarios send and how much ART the funder
sends out. With the defaults (2,500 wallets, 0.05 ART each, more for creators, traders and minters) it is a few hundred ART.

Every wallet a run creates stays in the chain state for good, and every node keeps that state in memory: three runs
with 10,000 wallets pushed the testnet seed (1 GB RAM) into swap. Keep `--count` small, and reuse the wallets of an
earlier run with `--wallets-from <out>/wallets.json` instead of creating new ones.

## 3. Run it

```bash
venv/bin/python tools/stress_fair.py --wallet wallets/miner1.json --compare https://seed1.artcoin.network
```

The funder wallet can be encrypted: the passphrase comes from `ARTCOIN_PASSPHRASE` or is asked for. The run asks
once before it spends anything (`--yes` skips the question). It is resumable: if it stops, run the same command
again and the finished phases are skipped (`--redo flood` runs a phase again; a new flood needs new flood wallets
or a higher `--count`).

| Phase | What it does |
|---|---|
| preflight | Node height, activation height, funder balance |
| wallets | Creates `--count` wallets, or reuses `--wallets-from` |
| fund | Funder -> hubs -> wallets with `art_multisend` (100 outputs each) |
| fair | FREE, PAID, POOL, LOCK, ENDS, APPFEE, MANUAL, BURN: each checked against what the chain reports |
| trade | Swaps on the locked pool and orders on the order book, all with an app fee |
| negative | Transactions the node must refuse, with the reason it must give |
| flood | `--flood` transactions sent at once from as many wallets |
| verify | Every scenario token must read the same on `--node` and `--compare` |
| report | Writes `report.md`, `report.json`, `flood.csv`, `blocks.csv`, `fees.csv` |

## The flood

Every flood wallet sends one transaction (so no address hits the limit of 25 unconfirmed transactions):
70 % are mints of one free fair-mint token with `per_block` = `--flood-per-block` (default 200), 30 % are plain
transfers. Fees range from the minimum to `--fee-spread` times it (default 10), most of them near the minimum.

The burst goes out with `--flood-threads` threads (default 32). What the node turns away for lack of room
(rate limit, full mempool) is sent again every few seconds until it fits (`--no-flood-retry` sends once).
`--flood-nodes http://a:5001,http://b:5001` spreads the burst over several nodes.

The report shows:

- the node's answers to the first burst and after the retries (`accepted`, `Mempool full (min fee rate N artoshi/vB)`,
  `HTTP 429 rate limit`, ...)
- `resent_after_replacement`: accepted transactions that a full mempool later gave up for better-paying ones and that
  the tool sent again, as a wallet would. A full mempool admits a newcomer only in place of the transaction with the
  lowest fee rate (the last queued one of another sender, never one holding an InstantLock) and only if the newcomer
  pays a higher rate; otherwise it answers `Mempool full (min fee rate N artoshi/vB)`.
- how long it took until every transaction was in a mempool
- user transactions and bytes per block, the most in one block, confirmed transactions per second
- the mempool size and the recommended fee rate every 2 seconds (`fees.csv`)
- the time to confirm by fee level (1x, 2-4x, 5x and more)
- that no block took more lots of the flood token than its `per_block` limit

What to expect on testnet: the mempool holds 500 transactions (mainnet 5,000). From 60 % full the node asks a higher
fee (below), so the cheapest flood transactions are refused with `Network busy: fee too low (...)` before the mempool
fills; a full mempool takes a newcomer only in place of a cheaper one. The fair mint's
`per_block` limit makes mints wait for the next block; they stay in the mempool and are not refused.

## Options

| Option | Default | |
|---|---|---|
| `--node` | `http://localhost:5001` | The node to test |
| `--compare` | none | A second node for verify |
| `--count` | 2500 | Wallets (about 1,200 of them flood) |
| `--amount` | 0.05 | ART for each wallet |
| `--flood` | 1000 | Transactions in the flood |
| `--flood-threads` | 32 | Parallel senders |
| `--flood-per-block` | 200 | `per_block` of the flood token |
| `--fee-spread` | 10 | Highest flood fee, as a multiple of the minimum |
| `--rate` | 95 | Transactions per minute outside the flood |
| `--out` | `~/artcoin_fairstress` | Wallets, state and reports |
| `--wait-activation` | off | Wait for the activation height instead of stopping |

## The busy mempool fee

A node raises the fee it asks for as its mempool fills. This is node policy, not a consensus rule: a block may hold any
valid transaction, whatever its fee.

| Mempool | Minimum fee |
|---|---|
| up to 59 % | the normal minimum |
| 60 % | 2x |
| 70 % | 4x |
| 80 % | 8x |
| 90 % | 16x |
| full | 32x (never more; beyond that only the full-mempool rule applies) |

It falls back as soon as the mempool drains. `GET /fee` reports it (`min_multiplier`, `min_fee`, `busy`) and never
quotes a tier below it, so a wallet that pays the quote gets in. A transaction that comes back to the mempool from a
block undone by a reorg is not refused for its fee.

## Spam test: `tools/stress_spam.py`

Many addresses flood the mempool with transfers while the funder keeps making an ordinary payment at the quoted fee.

    venv/bin/python tools/stress_spam.py --wallet wallets/miner1.json --plan
    venv/bin/python tools/stress_spam.py --wallet wallets/miner1.json --count 300 --minutes 10 \
        --spam-nodes http://localhost:5001,https://seed1.artcoin.network --yes

`--attacker pay` (default) pays what the node asks, up to `--max-mult`; `--attacker cheap` always pays the minimum (it
is refused from 60 % full). The report (`report.md`) checks that the node answered every 2-second probe within 10 s,
that the fee stayed within 32x, that every ordinary payment was accepted and mined, and how many blocks the mempool took
to drain after the spam; `samples.csv` holds the fill, the multiplier, the answer time and the ChainLock lag every 2 s.
