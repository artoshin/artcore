# 25 — Post-quantum risk, decisions and migration plan

Status: current. Written from a read of the code (Python + Rust). It is not an external audit. No cryptographically relevant
quantum computer (CRQC) exists today; the point of this document is what is cheap to decide **before genesis** and what must
be ready later. Dates and qubit estimates change; re-check them before relying on any timeline.

## 1. Where ArtCoin is exposed

| Component | Primitive | Quantum attack | Exposure |
|---|---|---|---|
| Transaction signatures | ECDSA / secp256k1 | Shor: private key from public key | Public key is revealed by the first spend (`tx.public_key`) |
| Address (ART1) | SHA-256(tag ‖ ecdsa_pk ‖ rescue commitment) + 4-byte checksum | Grover on a 256-bit hash | Low (see §3.2, docs/29-address-v1.md) |
| Shield pool (`shield_deposit`/`withdraw`) | secp256k1 notes, LSAG ring signatures | Shor | **High.** Note keys are public on chain from the deposit; unspent notes can be stolen, past withdrawals de-anonymised |
| Stealth addresses | secp256k1 ECDH | Shor | **High.** The meta-address (A, B) is public by design; every payment to it can be found and spent |
| P2P authentication | secp256k1 | Shor | Low: handshake impersonation only, traffic is not encrypted so nothing secret leaks |
| Wallet file | AES-256-GCM + scrypt | Grover (quadratic) | Fine |
| Seed phrase | 128-bit (12 words) / 256-bit (24 words) | Grover | 12 words: ~2^64 quantum work, impractical today; 24 words removes the question |
| PoW / PoAW / block hashes | SHA-256 | Grover (quadratic, poorly parallel) | Fine |

The two High rows are specific to ArtCoin. Bitcoin-style hash-hiding does not apply to them: the public keys are on chain
the moment the note or meta-address exists. Because the data is permanent and public, an attacker can record it now and
break it later ("harvest now, decrypt later"). Shield/stealth privacy and the custody of unspent shield notes should
therefore be described, everywhere, as **classical-only**.

## 2. Changes made

1. **Signature-scheme dispatch (`artcoin/core/sigscheme.py`, `artcoin-crypto::scheme`).** The scheme that may spend from an
   address is named by its prefix: `ART1` = ECDSA/secp256k1 (active), `ART2` = reserved for a post-quantum scheme (rejected
   with "Signature scheme of this address type is not active on this network"). All consensus paths (Python block/mempool/
   tx checks, Rust chain/fork/pool, node request auth) call one `verify_sender`. The scheme is *not* a new transaction field:
   `sender` is already inside the signed payload (`artcoin-tx-v2`), so every transaction hash, golden chain and wire vector
   is unchanged and the Python and Rust cores agree (`test_rust_parity.py::test_verify_sender_agrees_with_python`).
   `is_valid_address` still accepts ART1 only, so nobody can send coins to an ART2 address before it is activated.
2. **24-word seeds** (`cli.py wallet --words 24`, web wallet "Seed phrase length"). 12 words stays the default; old phrases
   restore exactly as before.
3. **Account derivation and `cli.py rotate`.** Further accounts of one seed (`Wallet.derive_account(n)`, restored by the
   phrase alone) and a command that moves the whole balance to the next account. See §4.
4. **Disclosure** in the web wallet (Privacy tab), `shield.py` and `stealth.py`, and a deposit needs the person's acknowledgement
   (web wallet checkbox, shield CLI prompt). Wording: `docs/26-privacy-quantum-warning.md`.
5. **Consensus rules v3 (`RULES_VERSION` 3)** — implemented in Python and Rust, same verdicts on every golden vector:
   private-custody cap (3.3), shield withdrawal ring = min(16, notes) (3.5), private-staking share price 0.01 ART (3.6).
   Mainnet `chain_id` is unchanged (`e0f2397cb08cmain`, it is the genesis hash); the **parameter hash** changed
   (`e6a069d940731003` -> `33441881d03bc08a`), so nodes refuse peers on older rules at the P2P handshake.
   A testnet that already holds shield or staking activity must be restarted: its history was made under the old rules.
   (An earlier draft of this document said the chain id would change; it does not.)


## 3. Decisions taken before genesis

### 3.1 Signature scheme field — done (§2.1)
Adding a scheme later is: a new entry in `_SCHEMES` (Python) and `scheme.rs` (Rust), `ART2` moved from reserved to active,
`is_valid_address` accepting it from the activation height. That is a hard fork with a fixed activation height; the payload
format does not change.

### 3.2 Address hash length and rescue key — CHANGED in v1.01 (address v1)
ART1 is now `"ART1" + hex(SHA-256("artcoin-addr-v1" || ecdsa_pk || rescue_commitment))` + 4-byte checksum, 76 characters.
The earlier draft kept a 128-bit ART1 hash and left the wider hash to ART2; that was reversed before mainnet:
* the hash is 256 bits, so a second-preimage attack on an address needs about 2^128 Grover iterations;
* every seed-derived address also commits to a hash-based one-time rescue key (LM-OTS, RFC 8554). If ECDSA is broken, a later
  fork can switch ECDSA off and let each owner move the balance once with the rescue key, without anyone having had to move
  coins to a new address type first.
Full specification: `docs/29-address-v1.md`. `ART2` stays reserved for a future signature scheme (§3.1).

### 3.3 Private-custody caps — CHANGED  (consensus rules v4)

**v4 change:** two separate caps instead of one shared cap, and the staking cap counts rewards.
* `SHIELD_CAP_BPS = 500` (5 %) for the unspent shield notes and `SPOOL_CAP_BPS = 500` (5 %) for the private staking pools
  (10 % together, never above 2.1 M ART). With one shared cap the reward-paying staking pools would fill it and lock the shield
  pool out; one holder with ~1 M ART could even do that on purpose while earning staking rewards.
* The staking cap counts principal + rewards already streamed in (`r:V`, paid out minted on withdrawal) + rewards still
  streaming (`t:V`). An earlier design counted the principal only, so the amount exposed to a quantum attacker could grow past the cap.
* Messages: "Shield custody cap reached: ..." / "Private staking custody cap reached: ...". `/shield/pool` reports
  `caps {shield, spool}` (and `private_cap` = the shield cap for older clients), `/spool/pools` reports `cap`.
* v5 (docs/28-governance.md): shield pool and private staking switch on only after a governance vote, never before `SHIELD_ACTIVATION_HEIGHT` / `SPOOL_ACTIVATION_HEIGHT` = 210,000 on mainnet (v4 had them at 52,560 unconditionally;
  testnet: vote from block 1,000): early pools are too small for a useful anonymity set, and small-ring exits there would weaken
  every later ring.

The text below describes the earlier design; the schedule is the same, the percentage is now per product.

Goal: bound what a future quantum attacker can take from the shield pool and the private staking pools. It does not remove the
weakness, it limits the loss.

**Schedule (a function of height only, so every node computes the same value and no state is needed):**
`cap(h) = 10 % of the supply that exists at the END of the halving cycle h is in`, never above 2,100,000 ART.

| Halving cycle (≈4 years each) | Supply at end of cycle | Cap (10 %) |
|---|---|---|
| 1 (years 0–4) | 10.5 M | 1.05 M |
| 2 (years 4–8) | 15.75 M | 1.575 M |
| 3 (years 8–12) | 18.375 M | 1.8375 M |
| 4 | 19.6875 M | 1.96875 M |
| … | → 21 M | → 2.1 M (never exceeded) |

The 2.1 M ceiling is automatic: 10 % of a supply that can never exceed 21 M can never exceed 2.1 M, so the explicit
`min(…, 2_100_000 ART)` is only a safety belt. Early on the pool can never be fuller than the coins that exist, so the cap
only starts to bind once real usage grows.

**What is counted** ("private custody"): unspent shield notes (`sum(denom × (c − s))` over the 5 denominations; both counters
already exist in the shield table, so *no new state is needed* — an earlier draft of this section wrongly said a new
counter was required) plus the principal custody of all private staking pools (`sum a:V`). Deposits (`shield_deposit`,
`spool_deposit`) that would push the total above the cap are rejected with a clear message; **withdrawals are never
blocked**, so the cap can never trap anyone.

**Implementation:** `artcoin/core/private_cap.py` and `artcoin-rs/consensus/src/assets/cap.rs` (schedule, custody sum), checked in
`shield_deposit` and `spool_deposit` (message: "Private custody cap reached: ..."). One new consensus constant, `PRIVATE_CAP_BPS = 1000`
(10 %; regtest 0 = no cap). Golden vectors: `deposit_over_cap` in the shield chain (the last deposit lands exactly on the cap and is accepted,
the next is refused) and in the staking chain. The explorer's `/shield/pool` reports `private_cap {cap, held, room}` and the web wallet shows it.
**Raising or lowering the percentage later is a hard fork.**

### 3.5 Exit without waiting for 16 deposits — IMPLEMENTED 
Before, a shield withdrawal needed a ring of exactly 16 notes, so a depositor in a pool holding fewer than 16 notes of that denomination had
to wait for others. Now the ring is **min(16, notes ever deposited in that denomination)** (private staking already worked this way). The ring is
fixed by the pool state, never by the sender, so the choice cannot fingerprint anyone.
* Safety: no theft risk (a valid signature is still required); nobody can be trapped in a quiet pool, in particular not in a quantum emergency.
* Privacy: the ring is the anonymity set. A ring of 1 links the withdrawal to the deposit. Therefore the **wallets refuse a ring below 16 unless
  the person asks for it**: `shield.build_withdraw(..., allow_small_ring=True)`, `shield_cli.py withdraw --exit-now`, the web wallet's
  "Exit now (no privacy)" checkbox. The explorer reports `anonymity_set` per denomination (`min(16, deposited - withdrawn)`: notes still in the pool); `can_withdraw` = unspent > 0.
  Even with 16 members the set is only as good as the number of *honest* notes in it (an attacker can deposit 15 notes of his own).
* Golden vectors: a ring too short / too long / with an unknown note in a 2-note pool is refused, the 2-note pool is emptied with a ring of both
  notes, an empty pool is refused.

### 3.6 Private-staking share price — 0.01 ART
The price of a share only rises (rewards stream into the pool; withdrawals remove principal and reward in proportion), so with a 1 ART start the
smallest note (1 share) would price small holders out for good; a testnet pool reached 779 ART per share within days because few shares shared the
rewards. `SPOOL_INITIAL_PRICE` is now 1,000,000 artoshi (0.01 ART): the note sizes (1 ... 10,000 shares) start at 0.01 ... 100 ART and the range
scales up with the price. The price is consensus (hash-committed), so it is fixed before genesis.

### 3.4 Algorithm choice for ART2
Standards: ML-DSA (FIPS 204) and SLH-DSA (FIPS 205) are final; FN-DSA (Falcon, FIPS 206) was a draft when this was written, so check
its status. Transactions are hex-encoded JSON, so every byte counts twice. Measured with the current transaction format
(`size_bytes()` of a plain transfer; block limit 1 MB, 600 s blocks):

| Scheme | public key | signature | tx size | vs now | tx / block | tx / s |
|---|---|---|---|---|---|---|
| secp256k1 (now) | 64 | ~71 | 335 B | 1.0× | 2985 | 5.0 |
| Falcon-512 | 897 | 666 | 3.2 kB | 9.5× | 313 | 0.5 |
| ML-DSA-44 | 1312 | 2420 | 7.5 kB | 22× | 132 | 0.2 |
| ML-DSA-65 | 1952 | 3309 | 10.6 kB | 32× | 94 | 0.2 |
| SLH-DSA-128s | 32 | 7856 | 15.8 kB | 47× | 63 | 0.1 |

Recommendation: **ML-DSA-44** as the primary ART2 scheme (final standard, simple, constant-time implementations),
with a binary tx encoding or a raised block limit to recover capacity; **SLH-DSA** is the conservative fallback (hash-based,
smallest trust assumptions, largest signatures); Falcon is smallest but needs floating-point-safe implementations. Note
that a hash-committed public key (reveal only at spend) does not shrink the spend transaction, it only delays exposure.
The shield pool has no small PQ ring-signature equivalent today; its PQ version is a new design (hash/lattice/STARK based),
not a drop-in swap. Plan for it to be a separate, later fork.

## 4. Operating rules for holders and miners (apply today)

An ART1 address keeps its public key off chain until the first spend. After a spend the remaining balance on that address
is protected by ECDSA alone. The account model has no change output, so:
1. Keep long-term holdings on an address that has **never sent**. Receive-only is safe against a future quantum attacker
   (only the hash is public).
2. When you must spend from an address, spend what you need and then **rotate**:
   `python3 cli.py rotate --wallet my.json --node http://host:port` moves the whole balance to the next account of the same seed
   (`my.acct1.json`, written before the transaction is sent) and prints the new address. Do not receive on the old one again.
   It refuses seedless wallets and registered validators (`--force` overrides the latter; a validator's identity stays on the old address).
3. **Miner payouts:** use a payout address you rotate: after you spend from it, run `rotate` and change the miner's payout address.
4. Create new wallets with `--words 24` for anything long-term.
5. Do not use stealth meta-addresses, the shield pool or private staking for amounts you could not accept losing in a quantum break. The wallet, the shield CLI and the web wallet all show the warning in `docs/26-privacy-quantum-warning.md` and a deposit needs the person's acknowledgement.

## 5. Migration plan (to be finalised before mainnet, executed only if a CRQC becomes plausible)

1. **Signal.** Governance / release notes announce a target date. ART2 code ships first, inactive (`RULES_VERSION` bump).
2. **Activation height H.** At H, `is_valid_address` accepts ART2, `_SCHEMES[2]` is live, wallets create ART2 addresses.
3. **Migration window** (proposal: at least 12 months): holders move funds ART1 → ART2 with ordinary transfers (the ART1
   signature authorises it). Priority is for addresses whose public key is already on chain.
4. **Sunset height S > H — policy for coins not moved (decided before genesis, published in the whitepaper §17).**
   After S, ECDSA signatures no longer authorise any spend. Coins left on ART1 addresses are **neither burned nor
   confiscated**: the owner can move the whole balance to an ART2 address **at any time, with no deadline**, by signing once
   with the address's rescue key (LM-OTS, `docs/29-address-v1.md`). Why this is safe after a quantum break: the rescue key uses
   SHA-256 only, and its public key stays hidden behind the address hash until that one spend. Rules of the rescue spend:
   * it reveals the ECDSA public key, the rescue public key and the LM-OTS signature; the address must equal their hash;
   * it moves the **entire** balance, to an **ART2** address only (the key is one-time: a second signature would let others
     forge), and the address can never spend again;
   * nothing else: no ECDSA signature is required or accepted.
   Not recoverable, therefore **frozen (not burned)** after S: addresses whose commitment is `NO_RESCUE` (keys imported
   without their seed phrase, stealth one-time keys) and unwithdrawn shield / private-staking notes. Freezing rather than
   burning keeps the door open should a sound quantum-safe ownership proof for them ever exist (it would need its own fork).
   Wallets warn whenever they create or import an address without a rescue key.
5. **Emergency path.** If a CRQC appears without warning there is no time for a migration window: one fork sets H = S, i.e.
   activates ART2, switches ECDSA spending off for every ART1 address (also those that never spent: spending one with ECDSA
   would reveal its public key in the mempool, where a quantum attacker could race the owner) and opens the rescue spend of
   step 4 at once. It needs the ART2 and rescue code to exist already, which is why §3.1 matters now.
5a. **What else the emergency fork must switch off.**
   Validator keys sign every block, so their public keys are on chain from the first attestation. A quantum attacker who has
   them can forge attestations (a ChainLock outranks proof of work: a forged lock would let it rewrite the chain with little
   hash power), forge ilocks, and forge `validator_slash` evidence against honest validators. At S the fork therefore also
   switches off ChainLocks, InstantLocks and every slashing kind (fork choice falls back to most work) until validators sign
   with an ART2 scheme. P2P authentication (secp256k1) only names a peer; it is replaced in the same release, not by the fork.
5b. **What a rescue spend moves.** "The entire balance" must mean everything the address controls, not only its UTXOs: its
   tokens, ArtNFTs (locked ones included), ArtNames, its own and delegated stake, unbonding entries, unclaimed rewards, open
   listings / orders / auction bids, AMM shares, and its rights in vaults (multisig ownership, lock and HTLC beneficiary). Each
   of those is today released only by an ECDSA-signed action; after S such an action is impossible, so whatever the rescue spend
   does not carry over is frozen. A multisig whose owners rescue to ART2 addresses needs a rule that maps the old owner to the
   new one. Decide this before
   the first vault is created (block 52,500), even if the code comes later.
5c. **Reorganisations around S.** An ECDSA spend mined just below S and undone by a reorg cannot be mined again after S; a
   receiver should wait for a ChainLock (or more confirmations) near S, and nodes must drop such transactions from the mempool.
6. **Shield/stealth.** Shield withdrawals and stealth sends are disabled at S unless the PQ pool exists; pool balances must be
   withdrawn to ART2 before S.
7. **Dual implementation.** Python and Rust must change together; add the PQ vectors to the golden chains and extend
   `test_verify_sender_agrees_with_python` before activating.

## 6. Tests added
`test_sigscheme.py`, `test_wallet_accounts.py`, `test_private_cap.py`, `test_quantum_warning.py`, `test_rust_parity.py::test_verify_sender_agrees_with_python`, 24-word cases in
`tools/wallet/gen_cases.py` (JS wallet == Python), `crypto::scheme` unit test in Rust.
