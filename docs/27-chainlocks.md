# 27 — ChainLocks and equivocation slashing (consensus rules v4)

Status: implemented  (`RULES_VERSION` 4), Python reference and Rust core, same verdicts on every golden vector
(`docs/golden_chain_attest.json` contains a slashing and four refused pieces of evidence; `consensus/tests/forks.rs` and
`test_chainlock.py` cover the lock rule). Not externally audited yet: the lock rule, the slashing evidence and the ring
signature are the scope of the planned audit.

## 1. Why

Before v4 validators did not take part in consensus: an attestation only decided who was paid. Security therefore rested on
proof of work alone, and the PoW (single SHA-256 of a JSON header) runs on CPUs and GPUs that can be rented. Someone renting
more hash power than the network could rewrite any block younger than the finality depth (144 blocks, about a day) and
double-spend. ChainLocks make the validators' attestations binding: once validators holding at least two thirds of the lock
weight have attested a block, no node replaces it, however much work the other branch carries. A rented-hash attacker then
needs the validators too.

## 2. Lock set and weight

* The lock set is the set of validators that are **active at the node's tip** (`registry.get_active(height)`: registered,
  not exited, past `MIN_ACTIVE_BLOCKS`), not slashed, with a bonded stake > 0.
* Lock weight of a validator = `(100 + nft_boost) × bonded stake in artoshi` (own + delegated; `nft_boost` is the sum of the
  boosts of its 10 locked NFTs). Integers only; Python `Blockchain.lock_weights()`, Rust `ForkChain::lock_weights()`.
* **Minimum size:** with fewer than `CHAINLOCK_MIN_VALIDATORS` validators in the set (mainnet 7, testnet 3) there are no
  locks at all and the chain is plain proof of work. A tiny or single-owner validator set must not be able to steer the chain.
  Locks also do not exist before `VALIDATOR_PHASE_START`.

## 3. When a block is locked

A block B at height h of the node's main chain is locked when

    3 × Σ weight(v) ≥ 2 × total weight,   v ∈ validators whose attestation of (h, B.hash) the node holds

"Holds" = the attestation is included in a block of the main chain (`attest_book[h]`) or waits, validated, in the attestation
pool (gossiped over P2P as before). Every attestation is fully checked when it enters the pool or a block (signature, active
validator, block hash = the main-chain block at that height, inside the attestation window).

The node keeps `locked_height` = the highest locked block. It only ever moves up. It is node-local fork-choice state, not part
of the consensus state hash (like the set of side blocks), and it is saved in the node's snapshot so a restart keeps it.
Locks are re-evaluated whenever an attestation is accepted and whenever a block is appended (the last `ATTEST_WINDOW + 2`
blocks are examined). Endpoint: `GET /chainlock` → `{enabled, locked_height, locked_hash, validators, min_validators, total_weight}`.

## 4. Fork choice with locks

Unchanged: the branch with more cumulative work wins, never deeper than `MAX_REORG_DEPTH`, never across a hardcoded checkpoint.
New: **a branch whose fork point is at or below `locked_height` is never adopted** (`fork_at <= locked_height` → refused),
both for side branches arriving block by block (`_consider_side_branch` / `consider_side_branch`) and for whole chains
(`try_replace_chain`, also with the operator's `force_deep`).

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
| `CHAINLOCK_MIN_VALIDATORS` | 7 | 3 | 7 |
| `SLASH_BPS` | 1000 (10 %) | 1000 | 1000 |
| `RULES_VERSION` | 4 | 4 | 4 |

## 8. Known limits (for the audit)

* The lock set is evaluated on the node's current tip. Two nodes a block apart may disagree on whether a lock already exists;
  that only delays a lock, it cannot create conflicting locks unless validators with more than 1/3 of the weight double-sign,
  which is slashable.
* A node that never saw a lock (offline, or syncing from scratch) learns locks only from attestations included in blocks. A
  new node fed a heavier chain by an attacker before it sees the honest one can still be misled, as with plain PoW: use
  several seeds (M1 hardening) and compare with a trusted explorer.
* Validators holding ≥ 2/3 of the weight can lock a branch of their choice; holding > 1/3 they can prevent locks (the chain
  then falls back to proof of work). This is why locks start only at `CHAINLOCK_MIN_VALIDATORS`.
* InstantLock (locking single transactions before they are mined) is designed (`(sender, nonce) → tx_hash`, a block that
  contradicts a locked transaction is invalid) but not implemented; it is planned for a later fork after ChainLocks have run
  for several months.
