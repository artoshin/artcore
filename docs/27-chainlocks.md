# 27 — ChainLocks and equivocation slashing (consensus rules v4)

Status: implemented  (`RULES_VERSION` 4), Python reference and Rust core, same verdicts on every golden vector
(`docs/golden_chain_attest.json` contains a slashing and four refused pieces of evidence; `consensus/tests/forks.rs` and
`test_chainlock.py` cover the lock rule). v1.01 revised the lock rule (sections 2 to 4) after a testnet split, see section 9.

## 1. Why

Before v4 validators did not take part in consensus: an attestation only decided who was paid. Security therefore rested on
proof of work alone, and the PoW (single SHA-256 of a JSON header) runs on CPUs and GPUs that can be rented. Someone renting
more hash power than the network could rewrite any block younger than the finality depth (144 blocks, about a day) and
double-spend. ChainLocks make the validators' attestations binding: once validators holding more than two thirds of the lock
weight have attested a block and it is buried a few blocks deep, no node replaces it, however much work the other branch carries. A rented-hash attacker then
needs the validators too.

## 2. Lock set and weight

* The lock set is the set of validators that are **active at the node's tip** (`registry.get_active(height)`: registered,
  not exited, past `MIN_ACTIVE_BLOCKS`), not slashed, with a bonded stake > 0.
* Lock weight of a validator = `(100 + nft_boost) × bonded stake in artoshi` (own + delegated; `nft_boost` is the sum of the
  boosts of its 10 locked NFTs). Integers only; Python `Blockchain.lock_weights()`, Rust `ForkChain::lock_weights()`.
* **Cap (rules v17):** with four or more validators no one counts for more than 30 % of the total. Every weight is capped at
  `c`, the largest integer with `10c ≤ 3 Σ min(w, c)` (Python `Blockchain.cap_lock_weights`, Rust `fork::cap_lock_weights`).
  Since a lock needs more than 2/3, it always takes at least three validators; one validator with a large stake cannot lock a
  block on its own. Nor can it stop the locks by being offline: the others then hold at least 70 %.
  Before `RULES_V17_HEIGHT` (mainnet: from the genesis; testnet 4: block 8,000), and with exactly three validators, the cap is
  1/3 (`3c ≤ Σ min(w, c)`). At exactly 1/3 the others hold exactly 2/3, which is not more than 2/3, so locks waited for the
  large validator.
* **Minimum size:** with fewer than `CHAINLOCK_MIN_VALIDATORS` validators in the set (mainnet 4, testnet 3) there are no
  locks at all and the chain is plain proof of work. A tiny or single-owner validator set must not be able to steer the chain.
  Locks also do not exist before `VALIDATOR_PHASE_START`.

## 3. When a block is locked

A block B at height h of a chain is locked when both hold:

    3 × Σ capped weight(v) > 2 × total capped weight,   v ∈ validators whose attestation of (h, B.hash) is INCLUDED in
                                                         one of the next ATTEST_WINDOW blocks of that same chain
    h ≤ tip − CHAINLOCK_DEPTH

Attestations waiting in the pool do not count: a lock is taken only once proof of work has settled any race at that height
(two miners finding block h at the same moment is normal; locking one of them within seconds split the testnet, section 9).
Every included attestation was fully checked when its block was accepted (signature, active validator, block hash = the block
at that height of that chain, inside the attestation window). Python `Blockchain._locked_in`, Rust `fork::locked_in`; both
read the attestations from the blocks themselves, so the rule works the same for the main chain and for a competing branch.

The node keeps `locked_height` = the highest locked block of its main chain. It only ever moves up. It is node-local
fork-choice state, not part of the consensus state hash (like the set of side blocks), and it is saved in the node's snapshot
so a restart keeps it. Locks are re-evaluated whenever a block is appended and after a reorganisation. Endpoint:
`GET /chainlock` → `{enabled, locked_height, locked_hash, validators, eligible_validators, min_validators, total_weight, depth}`.
`eligible_validators` counts the active, unslashed validators with stake, however few there are. `validators` and
`total_weight` describe the lock set in force: both are 0 while `eligible_validators` is below `min_validators`.

## 4. Fork choice with locks

1. The branch with more cumulative work wins, never deeper than `MAX_REORG_DEPTH`, never across a hardcoded checkpoint.
2. **A branch whose fork point is at or below `locked_height` is never adopted** (`fork_at <= locked_height` → refused),
   both for side branches arriving block by block (`_consider_side_branch` / `consider_side_branch`) and for whole chains
   (`try_replace_chain`, also with the operator's `force_deep`).
3. **A valid competing branch that carries a lock is adopted even if it has less work** (Python `_branch_lock`, Rust
   `branch_locked`): the lock is evaluated on the branch's own blocks with the weights of the node's tip. This is how the two
   halves of a split network re-join: the half that holds the validators keeps its lock, the other half follows it. Two
   conflicting locks would need validators with more than 1/3 of the weight to sign two blocks at one height (section 6).
   The branch is still replayed and fully validated before it is adopted.

Liveness: if validators are offline nothing is locked and the chain continues as proof of work. Locks may skip heights.

## 5. Honest validators never double-sign

Signing two different blocks at one height is the slashable offence (section 6). After a reorganisation an honest node sees a
different block at a height it already attested; a naive attest loop would sign it. Every signer therefore goes through the
double-signing guard (`artcoin/validator/guard.py`; the standalone `validator.py attest` has the same logic inline), which
records `{validator: {height: hash}}` on disk **before** a signature leaves the process and refuses a different hash at a
signed height. Files: `<attest wallet>.attest_guard.json`. Keep that file with the wallet; deleting it can lead to a slashable
double signature after a reorganisation. An unreadable guard file stops the signer instead of being silently replaced.

## 6. Slashing (`validator_slash`)

Transaction: `tx_type = "validator_slash"`, recipient = zero address, amount 0, normal fee, sent by anyone (the reporter).
Memo (canonical JSON):

    {"validator": V, "height": h, "pk": <V's public key>,
     "a": {"hash": <64 hex>, "sig": <signature>}, "b": {"hash": <64 hex>, "sig": <signature>}}

Valid when (in this order, the first failure is the error): the payload has exactly these keys and types (`height` an integer
≥ 0, hashes 64 lowercase hex); the transaction's chain id is the chain's; `a.hash ≠ b.hash`; V is a registered validator; V
was not slashed before; `h ≥ V.registered_at`; both signatures verify for the attestation `(sender V, recipient zero, amount 0,
fee 0, nonce h, timestamp 0, tx_type "attestation", memo hash, chain id of this chain)` with `pk` belonging to V.

Effect (integer artoshi, `ValidatorRegistry.slash` / `Registry::slash`):

1. If V has not exited, it exits now: its own stake and every delegation start unbonding (`VALIDATOR_UNBONDING`);
   its 10 locked NFTs are **burned** instead of released.
2. `SLASH_BPS` (10 %) of V's own stake that is still unbonding is cut and recorded in `slashed[V]`: that amount stays in V's
   coins but is locked for ever (`locked_of` includes it), i.e. burned without touching the UTXO set. Delegators are not cut.
3. V's unclaimed rewards (validator earnings + own staker rewards) move to the reporter's claimable rewards.
4. `reputation = 0`, `slash_count += 1`, inactive: V earns nothing more and can never register again.

State hash: the registry view gains `"slashed": {address: artoshi}` only when it is not empty, so chains without slashing hash
exactly as before.

## 7. Parameters (consensus, part of the parameter hash)

| Constant | Mainnet | Testnet | Regtest |
|---|---|---|---|
| `CHAINLOCK_MIN_VALIDATORS` | 4 | 3 | 4 |
| `CHAINLOCK_DEPTH` | 6 | 6 | 6 |
| `SLASH_BPS` | 1000 (10 %) | 1000 | 1000 |
| `RULES_VERSION` | 4 | 4 | 4 |

## 8. Known limits

* The lock set is evaluated on the node's current tip. Two nodes a block apart may disagree on whether a lock already exists;
  that only delays a lock, it cannot create conflicting locks unless validators with more than 1/3 of the weight double-sign,
  which is slashable.
* A node that never saw a lock (offline, or syncing from scratch) learns locks only from attestations included in blocks. A
  new node fed a heavier chain by an attacker before it sees the honest one can still be misled, as with plain PoW: use
  several seeds (M1 hardening) and compare with a trusted explorer.
* Validators holding more than 2/3 of the (capped) weight can lock a branch of their choice; holding 1/3 or more they can
  prevent locks (the chain then falls back to proof of work). This is why locks start only at `CHAINLOCK_MIN_VALIDATORS`.
  The 30 % cap stops one large validator, not one owner who splits a large stake over several validator addresses.
* The cap has a price: when one validator holds far more stake than all the others together, the others can lock without it,
  although their stake is small. The remedy is several validators of similar weight, not one large one.
  In numbers (equal boosts, the attacker split over eight validators): the attacker needs about 20 times the stake of the
  honest validators below the cap. Against 100,000 + 3 x 1,024 ART that is about 61,400 ART (206,200 ART under the 1/3 cap);
  against 4 x 1,024 ART it is 8,200 ART with either cap, because the cap does not bind there.
* Offline is not the same as gone. A validator that exits or is slashed leaves the lock set: with exactly
  `CHAINLOCK_MIN_VALIDATORS` validators that stops every lock until another one is active (100 blocks after registering).
  Five validators survive it.
* The last `CHAINLOCK_DEPTH` blocks are protected by proof of work only, as in Bitcoin.
* InstantLock (locking single transactions before they are mined) is implemented in rules v12 without a new block-validity
  rule: see `31-instant-lock.md`.

## 9. Change in v1.01: the testnet split of 6 December 2026

Two miners found block 10,047 at the same time. One validator held 99.3 % of the lock weight (5,030 ART stake with a 395 %
NFT boost against 40 and 20 ART). It attested the block its own node had, the attestation in the pool brought that block over
2/3, and the node locked it within seconds. The rest of the network built on the other block; the locked node refused that
heavier chain for good and stayed on its own branch, while the rest of the network formed no lock at all (that validator's
attestations matched no block there). Three changes, each enough to prevent this, are now in place: the weight cap (1/3 then, 30 % since rules v17), locks
only from included attestations at `CHAINLOCK_DEPTH`, and following a locked branch. Regression tests:
`test_chainlock.py::test_a_dominant_validator_cannot_lock_alone_so_an_ordinary_race_settles_by_work`,
`test_a_node_follows_a_lighter_branch_that_carries_a_lock`, Rust `forks.rs::a_lighter_branch_that_carries_a_lock_is_followed`.

## 10. How many validators the network carries

Every active validator attests every block, and each attestation takes about 0.7 KB of a block (1 MB):

| Active validators | Share of a block | Growth of the chain |
|---|---|---|
| 50 | 4 % | 2 GB a year |
| 100 | 7 % | 4 GB a year |
| 200 | 15 % | 8 GB a year |
| 500 | 36 % | 19 GB a year |
| 1,000 | 73 % | 38 GB a year |

* A miner gives attestations at most three quarters of its block (`create_candidate`; not a consensus rule), about 1,000 of
  them, in an order that changes with every block. Beyond that number validators miss blocks, and from about 1,250 they fall
  under the 80 % uptime an epoch's reward needs. Blocks and payments go on.
* `ilock_attest` evidence lists at most `ILOCK_PROOF_MAX_SIGS` = 256 other validators. With equal weights, 2/3 of the lock
  weight can be shown that way for up to 385 validators; above that this one kind of evidence may be impossible to give. The
  other two kinds (two attestations at one height, two ilocks for one nonce) need no list and always work.
* The entry cost slows the growth: 20 ArtNFTs (10 burned, 10 locked) at one new ArtNFT per block leaves room for at most
  about 2,600 validators in the first year, if nobody used an ArtNFT for anything else.

**Plan.** A compact attestation: one record per block with the height and hash once, then a registry index and a signature per
validator, about 140 bytes instead of 700 (blocks are JSON). The same format raises the limit of the evidence list. It changes
the consensus rules, so it needs an activation height:

1. specification, Python and Rust code with common test vectors, soon after the mainnet launch;
2. at least two weeks on the public testnet;
3. activation on mainnet around block 10,000, announced with its release well before, and in any case before 200 validators
   are active.

Should the number go far beyond 1,000, a committee drawn at random for each epoch would attest instead of everybody.
