# 28 — Feature-switch governance (consensus rules v5)

Status: specified and implemented  (`RULES_VERSION` 5), Python reference and Rust core, same verdicts on every golden
vector.

## 1. Purpose and scope

Governance in ArtCoin is deliberately **narrow**. It can only flip switches that the released code already contains:

* **activate** a dormant feature (the shield pool, the private staking pools),
* **pause** new deposits into an active feature, and **resume** them,
* record a **text** proposal (a signal with no effect on the chain).

Governance can not change code, monetary policy, fees, limits or any other rule. A change of rules still needs a new release
that node operators choose to run (the Bitcoin way). Withdrawals from a pool are never stopped by any vote.

The v1 governance (`gov_propose` with free-form `type`/`value`, votes weighted by spendable balance, quorum as a share of the
whole supply, passed proposals changing nothing) is **replaced**. Its three faults and the fix:

| v1 fault | v5 rule |
|---|---|
| A vote is weighted by spendable balance: one coin votes again from a new address | Weight = **bonded stake**, the smaller of the amount bonded when the proposal was made and when the vote ends |
| Quorum is a share of the whole supply | Quorum is a share of the **bonded stake** that could vote |
| A passed proposal changes nothing | A passed and signalled feature proposal **schedules** the switch in consensus state |

## 2. Features and their switches

| Feature | Actions gated | Earliest active height (mainnet / testnet) | Governance gated |
|---|---|---|---|
| `shield` | `shield_deposit`, `shield_withdraw` | `SHIELD_ACTIVATION_HEIGHT` 210,000 / 1,000 | yes (regtest: no) |
| `spool`  | `spool_deposit`, `spool_withdraw`, `spool_transfer` | `SPOOL_ACTIVATION_HEIGHT` 210,000 / 1,000 | yes (regtest: no) |

With `FEATURE_GOVERNANCE = True` (mainnet, testnet) a feature action in block `n` is valid only when the feature is
**active** in the governance state and `n >= its earliest height`. With `FEATURE_GOVERNANCE = False` (regtest) only the height
rule applies, as before.

**Pause** stops the deposit action (`shield_deposit`, `spool_deposit`) only. `shield_withdraw`, `spool_withdraw` and
`spool_transfer` are never paused.

Native assets (tokens, collections, market, auctions, order book, AMM) are **not** governed: they switch on at the fixed
`ASSETS_ACTIVATION_HEIGHT` = **52,500** on mainnet (1,100 on testnet, 1 on regtest); ArtNames from 3,282 and ArtNFT
transfers from 6,562 (330 / 660 on testnet), see [21-assets.md](21-assets.md) section 2.

## 3. Parameters

| Constant | Mainnet | Testnet | Meaning |
|---|---|---|---|
| `GOVERNANCE_ENABLED` | True | True | `gov_propose` / `gov_vote` are valid transactions |
| `FEATURE_GOVERNANCE` | True | True | features need a passed proposal (regtest False) |
| `GOV_START_HEIGHT` | 1,000 | 1,000 | first block in which a proposal may be made (= validator phase) |
| `GOV_DEPOSIT` | 100 ART | 100 ART | burned by `gov_propose`; refunded as claimable reward unless the proposal fails quorum or is vetoed |
| `GOV_VOTING_PERIOD` | 4,032 (~4 weeks) | 50 | blocks from the proposal to the end of voting |
| `GOV_SIGNAL_WINDOW` | 2,016 (~2 weeks) | 20 | blocks after the vote in which miners signal |
| `GOV_SIGNAL_BPS` | 7,500 | 7,500 | share of the signal window's blocks that must signal |
| `GOV_ENACT_DELAY` | 4,320 (~30 days) | 30 | blocks from the end of voting to the switch (> signal window) |
| `GOV_QUORUM_BPS` | 4,000 | 4,000 | voted weight / eligible weight |
| `GOV_PASS` | yes ≥ 2/3 of voted | same | voted = yes + no + veto |
| `GOV_VETO` | veto ≥ 1/3 of voted | same | vetoed: deposit burned |
| `GOV_MIN_VALIDATORS` | 21 | 3 | active validators needed when voting ends |
| `GOV_COOLDOWN` | 26,280 (~6 months) | 100 | after a failed feature proposal, no new proposal for the same feature + action |
| `GOV_MAX_OPEN` | 8 | 8 | proposals not yet finished (voting, signalling or scheduled) at one time |

## 4. Transactions

### 4.1 `gov_propose`

`recipient` = zero address, `amount` = `GOV_DEPOSIT` (burned), normal fee. Memo (canonical JSON object, exactly these keys):

    {"kind": "feature", "feature": "shield"|"spool", "action": "activate"|"pause"|"resume", "title": T}
    {"kind": "text", "title": T, "text": X}

`T`: 1–100 characters; `X`: 0–1,000 characters (both strings, the usual text rules). Valid when, in this order (the first
failure is the error):

1. governance is enabled and the block index is ≥ `GOV_START_HEIGHT`;
2. the payload has exactly the keys of its kind and the right types and lengths;
3. fewer than `GOV_MAX_OPEN` proposals are unfinished;
4. no other proposal with the same id prefix (first 16 hex of the id) is unfinished;
5. feature proposals only:
   * no unfinished proposal for the same feature,
   * the action fits the feature's state: `activate` needs the feature inactive; `pause` needs it active and not paused;
     `resume` needs it active and paused,
   * the cooldown of (feature, action) is over: block index ≥ `cooldown_until[feature:action]`.

Effect: a proposal with id = the transaction hash (64 hex) is stored:

    created = tip height when applied (= block index − 1)
    vote_end = created + GOV_VOTING_PERIOD
    snapshot = the bonded stake now (section 5)
    status = "voting"

### 4.2 `gov_vote`

`recipient` = zero address, `amount` = 0, normal fee. Memo `{"prop": id, "choice": "yes"|"no"|"veto"}` (exactly these keys).
Valid when the proposal exists, its status is `voting`, the block index ≤ `vote_end`, and the sender has bonded stake now
(a non-exited validator with own stake > 0, or a delegation > 0 to any validator). The latest vote of a sender replaces
the earlier one.

## 5. Weight and tally

Bonded stake is the same snapshot the epoch rewards use: `own[V]` = validator V's own bonded stake (V not exited), and
`ext[V][d]` = delegator d's stake bonded to V. Private-staking pools do not vote (a vote would reveal the owner).

At the end of voting (the block whose index is `vote_end`, after its transactions and after unbonding) the chain takes the
current snapshot and, for every pair in the **proposal's** snapshot:

    w(V, V) = min(own_then[V],    own_now[V])        choice = vote[V]
    w(V, d) = min(ext_then[V][d], ext_now[V][d])     choice = vote[d] if d voted, else vote[V]

`eligible` = Σ w; `yes`, `no`, `veto` = Σ w of the pairs with that choice; `voted = yes + no + veto`. Then, in this order:

1. fewer than `GOV_MIN_VALIDATORS` active validators at `vote_end` → `failed_validators` (deposit refunded);
2. `voted × 10,000 < eligible × GOV_QUORUM_BPS` (or eligible = 0) → `failed_quorum` (deposit burned);
3. `3 × veto ≥ voted` → `vetoed` (deposit burned);
4. `3 × yes < 2 × voted` → `rejected` (deposit refunded);
5. otherwise: a text proposal becomes `passed` (refunded); a feature proposal becomes `signalling` (refunded).

A refund is credited to the proposer's claimable rewards (`claim` mints it; it matures like any claim). All arithmetic is
integer artoshi.

## 6. Miner signalling

A block **signals** for proposal P when its coinbase memo, split on ASCII spaces, contains the token `gov:` + the first 16
hex characters of P's id. A memo may carry several tokens. During the signal window (blocks `vote_end + 1` …
`vote_end + GOV_SIGNAL_WINDOW`) the chain counts the signalling blocks of every proposal in state `signalling`. At the end of the
block `vote_end + GOV_SIGNAL_WINDOW`:

* `count × 10,000 ≥ GOV_SIGNAL_WINDOW × GOV_SIGNAL_BPS` → `scheduled`, `enact_at = max(vote_end + GOV_ENACT_DELAY, earliest
  height of the feature)`;
* otherwise → `failed_signal`.

Miners set the tokens with `ARTCOIN_SIGNAL=<id16>[,<id16>…]` (Python node, Rust node) or `--signal` on the CLI.

## 7. Enactment

At the end of block `n`, every `scheduled` proposal with `enact_at ≤ n + 1` is enacted, in order of id: `activate` sets
`active = True`, `pause` sets `paused = True`, `resume` sets `paused = False`; status becomes `enacted`. The new state therefore
applies from block `enact_at` on.

## 8. Cooldown

When a feature proposal ends as `failed_validators`, `failed_quorum`, `vetoed`, `rejected` or `failed_signal` at block `n`,
`cooldown_until[feature:action] = n + GOV_COOLDOWN`.

## 9. State and state hash

`governance` in the state view:

    {"proposals": {id: {"id","proposer","kind","feature","action","title","text","created","vote_end",
                        "snapshot": {"ext": {...}, "own": {...}}, "votes": {addr: choice}, "status",
                        "tally": {"eligible","yes","no","veto"} (after voting), "signals": n, "enact_at": n},
     "features": {"shield": {"active": bool, "paused": bool}, "spool": {...}},
     "cooldown": {"feature:action": height}}

Finished proposals stay in the state (they are few: the deposit, the cooldown and `GOV_MAX_OPEN` bound them).

## 10. Why these numbers

* **Bonded stake, min(then, now):** coins bought or moved during a vote cannot vote; unstaking during a vote removes the weight.
* **Delegators override:** stakers are not forced to follow their validator; silent delegators follow it.
* **40 % quorum, 2/3, 1/3 veto:** a feature that changes the legal and cryptographic exposure of the chain should not switch on
  with a thin majority; a determined third can stop it.
* **21 validators:** with the ChainLock minimum (7) a handful of people could decide; 21 makes capture harder.
* **Miner signalling:** proof of work secures the chain; a switch should not happen against the miners.
* **Delays:** four weeks to vote, two to signal, at least thirty days before the switch: everyone can upgrade, read and react.
* **Withdrawals never stop:** governance can close the door in, never the door out.

## 11. Limits that remain

* Early stake and NFTs are concentrated in the first miners; for years a small group may decide.
* Moving a decision to token holders spreads, but does not remove, legal exposure (see the whitepaper, section 22).
* Governance cannot change the code: a vote that "everyone agrees" on still needs a release.
