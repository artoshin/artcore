# 31 — InstantLock: payments final in seconds

Status: **implemented** (rules v12, Python reference and Rust core; golden vectors `docs/golden_chain_ilock.json`).
Active from the genesis on mainnet and on testnet 4 (testnet 3: block 25,000). It replaces the InstantLock sketch in `27-chainlocks.md` section 8, which made a block
that contradicts a lock invalid by consensus; this design does not (D5).

## 1. Goal

A customer pays for a coffee in ART and the shop sees "paid" within a few seconds, with no channel, no extra fee and no
special wallet. Blocks stay as they are (mainnet about 10 minutes); the speed comes from the validators, who promise within
seconds that a payment is the only one its sender can make with that nonce, and who are slashed if they break that promise.

Non-goals: instant spending of money received (D7), locking actions whose outcome depends on other people (swaps, purchases,
mints), payment channels (left to second layers, section 9).

## 2. Overview

1. The customer's wallet sends an ordinary transaction. It reaches every node in well under a second.
2. Every active validator checks it and, if it qualifies (D3, D4), signs an **ilock**: "for sender S, nonce N, the only
   transaction is T". The ilock spreads over P2P like an attestation.
3. When ilocks of validators holding more than 2/3 of the capped lock weight are collected (D1, D2), every node marks T as
   **locked**. The shop's wallet shows "paid (instant)". Expected time 1-3 s (to be measured on testnet).
4. T is mined in a later block as usual. Until then the money received is shown but not spendable (D7).

If too few validators are online, nothing is locked and T confirms by blocks, as today.

## 3. Decisions

| # | Decision | Rule | Why |
|---|---|---|---|
| D1 | Threshold | more than 2/3 of the capped lock weight | Same as ChainLocks, so any lock and any ChainLock share honest weight |
| D2 | Who signs | the ChainLock set: active, unslashed, bonded validators; weight `(100 + nft_boost) x bonded stake`, capped at 30 % (27-chainlocks.md section 2); no locks below `CHAINLOCK_MIN_VALIDATORS` (mainnet 4, testnet 3) or before `VALIDATOR_PHASE_START` | Reuses tested code and its limits |
| D3 | What can be locked | `transfer`, `art_multisend`, `token_transfer`, `token_multisend` | Their validity depends only on the sender's own balance and nonce |
| D4 | Preconditions | valid on the node's current state; every earlier nonce of the sender is mined or locked; fee at least the minimum fee | A lock can only fail if the sender's own queue fails |
| D5 | Enforcement | no new block-validity rule; node fork-choice policy + validators' refusal to attest + slashing (section 5) | Block validity must not depend on what a node happened to see (lesson of the 6 December split) |
| D6 | Slashing | two new kinds of evidence for `validator_slash` (section 6); same penalty as a double attestation (`SLASH_BPS` 10 % of own stake burned, 10 locked NFTs burned, exit) | One penalty for every broken promise |
| D7 | Money received | shown at once as "paid (instant)", spendable after its block | No chains of dependent unmined transactions; spending received money at once can come later as an extension |
| D8 | Lifetime | an ilock signed at height `h` is valid until its transaction is mined or the tip passes `h + MAX_REORG_DEPTH` (144) | Bounded memory; a lock older than the finality depth means nothing |
| D9 | Fee | no extra fee | Locking must be free to be the default |
| D10 | Validator reward | none in v1 (part of the duty); signing record unchanged | Keeps consensus small; can be added by governance later |
| D11 | Activation | rules v12; mainnet and testnet 4 from genesis of the v12 rules (locks start with the ChainLock set at block 1,000 with 4+ validators, testnet 3+) | After the fair-mint stress test on testnet |
| D12 | Clean-up | remove the unused `pre_confirm_tx` / `is_pre_confirmed` code | It was never wired to anything |
| D13 | Naming | users see "Instant"; the protocol name is InstantLock, the message `ilock` | |

## 4. The ilock message

An ilock is signed like an attestation (same signing code in Python, Rust and the JavaScript SDK), as a transaction tuple
that can never be a valid transaction:

    sender    = validator V          recipient = zero address     amount = 0     fee = 0
    nonce     = h (V's tip height)   timestamp = 0                tx_type = "ilock"
    memo      = canonical JSON {"from": S, "nonce": N, "tx": T}   chain_id = this chain

`T` is the 64-hex hash of the locked transaction, `S` its sender, `N` its nonce. P2P message `ilock` carries
`{validator, pk, height, from, nonce, tx, sig}`. A node accepts an ilock when the signature verifies, V is in the lock set at
the node's tip, `h` is within `MAX_REORG_DEPTH` of the tip and not above it + 2, and the node has no other ilock of V for
`(S, N)`. It relays each new ilock once. On connecting, nodes send each other the ilocks they hold for unmined
transactions (as for attestations).

A node holds, for each `(S, N)`, the transaction and the set of validators that signed it. The pair is **locked** when
`3 x signed capped weight > 2 x total capped weight` at the node's tip.

## 5. Enforcement without a new validity rule

| Layer | Rule | Kind |
|---|---|---|
| Mempool | a transaction of sender S with nonce N is refused when another transaction holds a lock for `(S, N)`; a locked transaction is never evicted (full mempool, dead-queue clean-up after a block); a transaction already in the mempool when another one wins the lock for `(S, N)` leaves it, with those queued behind it, and the node asks its peers for the locked one | node policy |
| Full mempool | a payment a validator has signed, or was shown in the last 10 s, is not evicted; `/ilock/todo` offers nothing new while 90 % of the mempool is held this way, so the last tenth can always be outbid; a node takes back a payment it gave up when a lock forms on it | node policy |
| Restart | waiting payments that hold a lock are saved (`locked_txs.json`, beside `ilocks.json`) and wait again after the start; a node that knows a lock but lacks its payment asks the peers for it; the higher fee of a busy mempool does not apply to a locked payment | node policy |
| Block template | never contains a transaction that goes against a lock this node holds: the node would refuse its own block | node policy |
| Block template | miners place locked transactions first | node policy |
| Fork choice | a node does not take as its tip a block that contains a transaction conflicting with a lock it holds (same `(S, N)`, other hash), **unless that block's branch carries a ChainLock** | node policy (like `locked_height`) |
| Validators | a validator never attests a block that contains, or descends from a block that contains, a user transaction conflicting with a lock it signed, within the slashing window: at or after the lock's height and at most `MAX_REORG_DEPTH` (144) blocks below the attested block. Once such a block is deeper, it attests again (attesting is no longer slashable there) | validator software + guard file |
| Slashing | section 6 | **consensus** |

Why this is enough: honest miners never build on a conflicting block (fork choice), honest validators never attest one, so
a conflicting branch cannot obtain a ChainLock, while the honest branch can. ChainLock fork choice (27-chainlocks.md section 4)
then makes every node follow the honest branch, even one that briefly saw more work on the other. A ChainLock always wins
over an InstantLock (as in Dash): if a branch is ChainLocked, nodes follow it whatever ilocks they hold. That can only happen
if validators with more than 1/3 of the weight broke their promise, and they are slashable for it.

Race: if a sender broadcasts two conflicting transactions at the same moment, validators sign whichever they see first and
neither may reach 2/3. Then neither is locked, and the block decides, as today. Honest validators are never slashed for this
because each signs only one.

## 6. Slashing evidence (consensus, rules v12; v13 in 6.1)

`validator_slash` gains a `kind` field; the existing payload becomes `kind: "attest"` (default when absent, so old evidence
stays valid).

* `kind: "ilock"`: two ilocks of V for the same `(S, N)` with different `tx`. Payload
  `{kind, validator, pk, from, nonce, a: {height, tx, sig}, b: {height, tx, sig}}`.
* `kind: "ilock_attest"`: an ilock of V for `(S, N, T)` and an attestation of V for a block of this chain that contains a
  transaction of S with nonce N whose hash is not T. Payload `{kind, validator, pk, ilock: {height, from, nonce, tx, sig},
  attest: {height, hash, sig}}`; the block is read from the chain (it must be in the main chain within `MAX_REORG_DEPTH`).

Both are checked only from the evidence and the chain, so every node reaches the same verdict. Effect: as in
27-chainlocks.md section 6. Golden vectors for both kinds, accepted and refused, in Python and Rust.

### 6.1 Rules v13: only a lock that formed binds (`ILOCK_PROOF_HEIGHT`)

From `ILOCK_PROOF_HEIGHT` (mainnet and testnet 4: genesis; testnet 3: block 45,000) `kind: "ilock_attest"` evidence also carries
`lock`: a list (1 to `ILOCK_PROOF_MAX_SIGS` = 256 entries) of the other validators' ilocks for the same `(S, N, T)`,
each `{validator, pk, height, sig}`. (With equal weights 256 entries show 2/3 for up to 385 validators: docs/27, "How many validators the network carries".) It is valid only if the accused and the validators listed held **more than 2/3 of
the lock weight at the height of the accused's ilock**, each listed once and each signature valid. The weights come from
a record every node keeps of the lock weights of the last `2 x MAX_REORG_DEPTH` blocks (in the chainstate snapshot, not
in the state hash); stake bonded after the promise does not count. An ilock older than `2 x MAX_REORG_DEPTH` blocks
before the evidence can no longer be weighed and is refused.

Why: a promise that never became a lock was relied on by nobody. Under the v12 rule it still made its signer slashable,
so in a double spend split between two nodes (testnet 3, 19 December: one side's validators promised T, the other side's
T', no lock formed, a miner took T') every validator that promised the losing transaction had to refuse every block
until the conflicting one left the `MAX_REORG_DEPTH` window: no ChainLock for 144 blocks (24 hours on mainnet), caused
by two transactions sent to two nodes.

Safety is unchanged: a lock on T and a ChainLock on a branch with T' each need more than 2/3 of the weight, so
validators with more than 1/3 signed both, and the evidence against each of them now carries the lock that formed.

Validators (`standalone.py attest`, the node's attest loop): a promise for T no longer binds once the ilocks of the
other transactions for `(S, N)` hold **at least 1/3** of the weight at the promise's height (no validator signs two, so
T can never have reached more than 2/3), and the v13 rule applies from the next block on. `GET
/ilock/votes/<sender>/<nonce>?h=<promise height>` gives the weights per transaction; the node keeps contested `(S, N)`
pairs for `2 x MAX_REORG_DEPTH` blocks even after one side is mined, and every other pair for `MAX_REORG_DEPTH` blocks
whether mined or not (the other side's ilocks can arrive late: a node that was cut off, a restart). A node saves its
ilocks to `ilocks.json` next to its chain database (every 30 s and on a clean stop) and reads them back when it starts,
and on every new P2P link it sends the ilocks it holds, contested pairs first. The promise stays recorded (the validator still
never signs another transaction for that nonce); it only stops blocking attestations. When the other side holds less
than 1/3 (validators that signed neither), a lock could still form and the validator stays out until the conflicting
block leaves the window, as before. To keep that rare, a validator that signed neither transaction is offered the MINED
one (`GET /ilock/todo` lists it with `"mined": true` when ilocks for another transaction of that `(S, N)` exist) and signs
it: the mined side then carries every validator that did not sign the other side, so unless the other side really got
more than 2/3, the mined side reaches 1/3 and the others' promises are void. A validator offered a transaction for a
nonce it already promised sends its own promise again (the same deterministic signature) instead. `standalone.py attest
--extra-node URL` (repeatable) also asks other nodes for the votes.

Every node must run v13 before `ILOCK_PROOF_HEIGHT`, and at least `2 x MAX_REORG_DEPTH` blocks before it, so its record
of the lock weights covers every promise the rule can weigh.

## 7. Interfaces

* `GET /tx/<id>`: adds `instant: {locked, weight_pct, validators}` while unmined.
* `GET /ilock/<tx>`: the signatures held. `GET /ilock/todo/<validator>?wait=10`: long-poll feed of transactions to lock,
  for validators that run outside a node (`standalone.py attest` runs it in a second thread); `POST /ilock` takes an ilock.
* SDK: `client.waitInstant(txid, {timeout})`, `client.instantStatus(txid)`; wallets show three states: pending, paid
  (instant), confirmed.
* Wallet warning when the sender has an unmined, unlocked transaction (for example a fair mint): the payment will not be
  instant until that one is mined (D4). Separate accounts for trading and payments avoid it.
* Example point-of-sale page in the SDK examples (QR invoice, "paid" on lock). Real point-of-sale systems are left to others.

## 8. Risks and limits

| Risk | Effect | Mitigation |
|---|---|---|
| Validators with more than 2/3 of the weight collude | They can lock T and later ChainLock a branch with a conflicting transaction | Every one of them is slashable (D6). Early mainnet, with few validators, is the weakest time; shops should wait for a ChainLock on large amounts |
| One owner runs several validators | The weight cap does not stop it (27-chainlocks.md section 8) | Same as ChainLocks; documented |
| The last blocks are PoW-only | Between lock and ChainLock a conflicting block may briefly be some nodes' tip | Fork choice and attest refusal; ChainLock settles it within `CHAINLOCK_DEPTH` blocks |
| Bandwidth | about 200 bytes per validator per lockable transaction (50 validators x 30 tx/s = 300 KB/s per node) | Fine at launch volumes; a random signing subset per transaction (like Dash's quorums) when needed, by governance |
| Validators must be fast and online | No locks while 1/3 or more of the weight is offline | Funds are never at risk; payments fall back to blocks |
| Mempool full of other transactions | A payment cannot even enter the mempool | Fee-based replacement when the mempool is full: a payment that pays a higher fee rate than the cheapest waiting transaction takes its place |
| Spam of lockable transfers | More signing work | Every transfer pays a fee; validators may require more than the minimum fee if needed |
| Complexity | New P2P message, mempool, fork-choice and validator code | Multi-node tests (netlab): double-spend race, offline validators, reorg, partition; then at least 1-2 weeks on testnet |

## 9. Second layers

InstantLock covers everyday payments. The protocol stays open for second layers:

* **Federated** (Fedimint/Cashu-style ecash): possible today with native multisig; users trust the federation.
* **Trustless payment channels** are not possible today: a pre-signed transaction is refused two hours after its timestamp
  and depends on the sender's nonce. A small primitive (`channel_open`, cooperative close, force close with a dispute
  period, dispute with a newer signed state) would let others build channel networks. Not part of this proposal; can be
  added later by a fork if there is demand.

## 10. Test plan

* Unit: ilock signing and verification (Python, Rust, SDK give the same bytes), lock weight, lifetime, mempool rules.
* Consensus: golden vectors for both slashing kinds, accepted and refused variants.
* Netlab: a double-spend race (no lock, blocks decide); a double spend after a lock (refused everywhere; the attacker's
  private block is never followed and its branch never ChainLocked); 1/3 of the weight offline (no locks, no harm);
  partition and re-join; a validator restarted without its guard file must not sign twice.
* Stress: lock latency and bandwidth during a 5,000-transaction flood (`tools/stress_fair.py` extended).

## 11. Implementation map

| Piece | Python | Rust |
|---|---|---|
| ilock message, store, threshold, lifetime | `artcoin/core/instantlock.py`, `Blockchain.add_ilock / ilock_todo / ilock_status` | (node-local; the Rust node ignores `ilock` messages for now) |
| mempool, block template, fork choice (D5) | `Blockchain._add_transaction`, `create_candidate`, `_submit_block`, `_consider_side_branch`, `try_replace_chain` | – |
| P2P relay, new peers | `network/p2p.py` `_on_ilock`, `_send_ilock_pool`, `broadcast_ilock` | – |
| validator signer, attest refusal | `network/node.py` `run_ilock_loop`, `_attest_contradicts`; `validator/standalone.py` `ilock_once`, `_block_tainted`; promises in the guard file under `_ilocks` | – |
| slashing evidence (consensus) | `actions.ilock_evidence_problem` | `chain.rs` `ilock_evidence_problem` (keeps the last `MAX_REORG_DEPTH + 1` blocks' transaction keys; a snapshot needs that many tail blocks) |
| tests | `test_instantlock.py` (19), `tools/gen_ilock_golden.py` | `consensus/tests/golden_chain.rs::instantlock_slashing_golden_chain` |

