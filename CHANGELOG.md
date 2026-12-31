# Changelog

Versions are numbered v1.0, v1.01, v1.02, ... Every release lists what changed and whether it changes consensus.

## v1.01

**The mainnet genesis is final** and the public testnet starts again from block 0.

- Mainnet chain id `450d862697b3main`; its genesis carries the US debt to the penny of 28 December 2026. Testnet 5, chain id
  `1720a5e4344ftest`, has every rule of the mainnet from its first block (testnet 4 switched v15 to v17 on while it ran); coins and
  names of testnet 4 do not carry over. `tools/set_genesis_memo.py` no longer reads cached bytecode: it could keep the old chain id.
- **The version is shown:** the node and the miner start with `ArtCoin 1.01 · mainnet · block N`; `/stats` has `version`
  and `chain_id`.
- **Release notice:** once a day the node and the miner read `https://artcoin.network/version.json` and say when a newer version is
  out; a required one is a red line that names the block, repeated every hour. Only numbers are taken from the file, nothing is
  installed or sent, and `ARTCOIN_NO_UPDATE_CHECK=1` switches it off.
- **Before the launch time a miner waits** (`mining opens in …`) instead of searching for a block 1 that every node refuses.
- A node started with `--no-mine` prints `Syncing: block N of M` and `Synced: block M`.
- `/network/map` answers only `{"few": true}` until participants from 5 countries and 20 in all are on it: with a handful of them a
  country points at a person. The operator of a node sees it with `?key=` (`ARTCOIN_MAP_KEY`).
- **Server scripts:** `deploy/server_public.sh` (a mainnet and a testnet node side by side, no keys), `deploy/server_private.sh` with
  `artcoin-admin` (private node, miner in its own process, validators with encrypted wallets whose passphrase stays in memory) and
  `deploy/mine_plan.py` (the miner works through a list of addresses).
- **Hardening before the mainnet** (update every node):
  - Consensus: a memo in which any string holds a lone UTF-16 surrogate is invalid, also when a later key of the same name replaces
    that value. The Rust core already worked this way.
  - A request body is read before the chain lock is taken, and the server scripts give a body 30 seconds.
  - A peer that announces a height and sends no blocks holds mining back for a few minutes at most, once in half an hour, also
    at the launch. The peers a node was started with are still waited for.
  - Blocks are sent to a peer only as fast as it takes them, address lists are limited to 10 a minute, and `/ilock/todo` lets 16
    requests wait at the same time, 5 from one address. The server scripts run 32 threads.
  - `ARTCOIN_PRIVATE_NODE=1` (set by `deploy/server_private.sh`): the node does not tell its peers where it listens. Country codes
    between peers follow the rule of `/network/map`, which names a country from three participants on.
  - The Rust core refuses a `token_mint` amount near the 128-bit limit instead of stopping.
  - The explorer cannot be shown inside another site's frame. Build actions are pinned to commits.
- The release also carries `artcoin_core-*.whl`, the compiled search for Linux x86-64. New mainnet nodes start from
  `node1.artcoin.network`.

`test_version_notice.py`, `test_mine_plan.py`, `test_mining_gate.py`, `test_node_hardening.py`.

**App fees start with ArtNames, at block 3,282** (consensus change, made before the mainnet starts). `app_fee` was tied to the fair mint
height, 52,500, so a site that registers, renews or sells ArtNames could not take its fee on chain for the first year. It has its own
height now, `APP_FEE_ACTIVATION_HEIGHT` (testnet 330). Every action still starts at its own block: tokens, fair mints, collections, the
market, the order book and the pools at 52,500, ArtNFT sales at 6,562. The height is part of the parameter hash: a node without this
change does not connect to one with it.

**The miner searches all the time, checks who gets paid and uses the compiled search** (miner only, no consensus change).

- It stopped after 5 million hashes per worker, waited a second and asked for a new block; asking the node for its tip also held up the
  search. One worker searched 71 % of the time, two 58 %. Now a template is searched for 30 seconds and the tip is watched beside it.
- Before the search it checks that the reward and the ArtNFT go to your address and that the header commits to the transactions shown. A
  node that sends anything else is named in red and skipped for the next one in `--node`. The old local fallback template, which no node
  would have accepted, is gone.
- With `artcoin_core` installed (`artcoin-rs/py`) it uses the compiled parallel search: about three times
  the speed on a processor with SHA instructions, about a third more without.
- A node reached over plain `http://` across the internet is pointed out; the examples use `https://`.

`test_miner_payout_check.py`.

**Wallet 1.0.5: a sent payment leaves the balance at once.** The wallet showed the old balance until the block, and `Max` filled in more than
the node lets the address spend. Total, Available, `Max` and staking now leave out what waits for a block; the line under the balance
names it (`sending`, `receiving`). The web wallet's dashboard does the same.

**A double spend could stop the miners** (node policy, no consensus change; update every mining node). When two transactions for one nonce
were sent to two nodes at once and the validators locked one, the other stayed in the mempool of the node that had taken it. That node
put it into every block it built and then refused its own blocks, because they went against the InstantLock. On testnet 4 (25 December,
`stress_spam.py --doublespend`) both mining nodes held such a transaction and the chain stood still at block 8,616. Now:

- when a lock forms, a different transaction for the same nonce leaves the mempool, with what its sender queued behind it; `/tx/<hash>`
  answers `dropped` and says why;
- the node asks its peers for the locked transaction, so every miner can put it into a block;
- a block template never holds a transaction that goes against a lock;
- a peer that sends a block against a lock is no longer penalised: its miner may not have seen the lock yet.

`test_instantlock.py`: the case itself, and double spends over two mining nodes for twelve rounds. `test_race_two_nodes.py`: the same over
real sockets with four validators; `tools/ilock_check.py --tests race` runs it against a live network.

**A locked payment survives a restart** (node policy, no consensus change). The mempool lives in memory. When the nodes that held a payment
restarted together, the payment was gone although it had an InstantLock, and its sender could not pay with that nonce for 144 blocks.
Waiting payments that hold a lock are now kept in `locked_txs.json` next to the chain and wait again after the start; a node that knows a
lock but not its payment asks the peers for it; and a locked payment gets into a busy or full mempool.

**A full mempool no longer gives up payments that validators are locking** (node policy, no consensus change). Under spam the mempool dropped
a payment for a better-paying one while the validators were signing it. The lock formed on a payment no node had any more: its sender
could not use the nonce for 144 blocks, and when the nonce was used again the validators stayed out of ChainLock (testnet 4: 23 blocks).

- A payment that a validator has signed, or was shown in the last 10 seconds, is not evicted. Validators get nothing new to lock while
  90 % of the mempool is held this way, so that the last tenth stays open to whoever pays more.
- A node that learns of a lock on a payment it gave up takes it back; if it never had it, it asks its peers.

`test_race_two_nodes.py` runs `stress_spam.py` on two nodes with a small mempool: every locked payment is mined and ChainLock keeps up.

**Load tests**: `stress_assets.py` keeps to half of the node's mempool and waits while the node is busy; `stress_fair.py` sends again what
was turned away with `Network busy`, and its report has one line per kind of answer.

**Room for transactions with very many validators** (miner side, no consensus change). A block candidate took every attestation it knew
without looking at the size. From about 1,400 active validators every block found would have been larger than a block may be, refused
by all nodes, and the chain would have stopped. Attestations now get at most three quarters of a block, in an order that changes with
every block. `test_many_validators.py`; the limits and the plan are in docs/27-chainlocks.md.

**ChainLock goes on whichever validator is offline: rules v17** (consensus; mainnet from the genesis, testnet 4 from block 8,000, together
with v16). The parameter hash changes, so update all testnet nodes together: a node with the old rules refuses the new ones.

- The lock weight of one validator is capped at 30 % of the total, not 1/3. A validator that reached 1/3 stopped every ChainLock and
  InstantLock while it was offline, because the others then had exactly 2/3 and a lock needs more. With four or more validators
  any single one can now be offline. Two or more that hold 1/3 together still stop the locks; blocks and payments go on.
- `golden_chain_ilock_v17.json`: the cap also decides whether a block with InstantLock slashing evidence is valid; Python and Rust
  replay the same evidence below and above the height (`gen_ilock_golden.py --v17`).
- `GET /chainlock` has `eligible_validators`: the active validators, also while there are too few of them for locks. `validators`
  keeps its meaning (the lock set in force) and is 0 then, which looked like a failed registration (issue 4).

**Python and Rust agree on integers beyond 128 bits** (consensus; no new height and no new parameter hash, but update every node, Python
and Rust): a fair mint with `"end": 10^40` was valid for the Python node and invalid for the Rust node, so one ordinary transaction split
the network. A memo with an integer outside -2^127 .. 2^127-1, at any depth, is now invalid on both. The wide fuzz
(`gen_asset_fuzz_golden.py ... wide`) goes to the limits of every number and also offers staking, governance and pool actions with
random memos. `test_big_ints.py`.

Wallet extension, small web wallet and Android app (no consensus change, extension 1.0.4):

- **A validator can unstake its own later stake in the wallet.** It was only part of a total, without a button, under the line "You are not
  staking yet". The registration stake is named separately: it returns when the validator exits. `test_wallet_own_stake_e2e.py`.

Mining pool server and wallet extension (no consensus change, extension 1.0.3):

- **Pool: a found block is paid by what the chain says, not by the node's answer.** When the node took a block but its answer timed out, or
  a second node of the list already had it, the block was forgotten: the reward stayed in the pool wallet and no member was paid.
- **Pool: a line without an end could fill the server's memory** (200 MB in seconds, from anyone, before logging in). At most 4,096 bytes.
- **Pool: the PPLNS window has a running total** (one share cost 27 ms with a million shares kept, under the lock everybody waits for) and
  is saved every minute, so a crash no longer forgets the shares since the last block. A second user name on a connection gets new jobs.
- **Extension: the approval window shows everything a site asks for.** A memo with a space in front was executed by the node but not read by
  the window, so the receiver and the look-alike warning were missing; batches showed "3 entries" instead of the receivers; a multisig
  approval showed only the proposal's id. Now: such a memo is read, one that is no JSON object is refused, every entry is listed and
  checked, and the proposal's amount and receiver come from the wallet's own node.

Private staking, the rings and the native assets (consensus, rules v16: `RULES_V16_HEIGHT`, mainnet from the genesis, testnet 4 from
block 8,000). A node with other parameters is refused at the P2P handshake: **update ALL nodes of a network at the same time**, not one by
one before the height. A network that runs in two halves for more than 144 blocks does not come together again by itself.

- **A private staking deposit joins the pool at the settlement of the epoch it was made in**, at a price that includes every reward the
  pool still has to stream. Whoever bought shares right after a settlement used to take most of the reward others had earned
  (10 shares kept 0.91 of their 10 ART when 100 shares came in). The deposit carries a budget (up to 10x the price now), so it no
  longer fails because the price moved by a block; what is not needed comes back, all of it if the price rose above the budget or
  the validator left. `GET /spool/waiting`; wallet and `spool_cli` show the block a deposit joins in.
- **The stream of a pool nobody is in any more goes back to the validator pool.** One share bought into it used to receive all of it.
- **A ring uses only notes from after the pool was last empty** (shield and private staking). Older ones are all known to be spent.
- **ArtNames: an expired name in an unsold listing can be registered** after the grace period. The seller used to keep it from everybody
  without paying for another year.
- **One id, one record.** Ids are 64 bits of the transaction hash and every table looked only at itself, so for about 2^32 hashes a
  multisig could be given the id, and with it the custody account, of a fair mint: its owner could take the locked premine and the
  pool reserve. An id used in any table is now refused. `test_custody_ids.py`.
- **Multisig: each owner has his own share of the 50 proposal slots.** One owner could fill all of them and never cancel, which froze
  the money of the others for ever.
- Tests: `gen_spool_queue_golden.py`, `gen_asset_fuzz_golden.py ... wide` (vaults, fair mints, names, batches, app fees), both replayed by
  Rust (`ARTCOIN_EXTRA_VECTORS` for more seeds); `test_spool_queue.py`, `test_market_economics.py`.

Review of release78, staking and the private pools:

- **Consensus, rules v15 (`EPOCH_LOW_HEIGHT`: mainnet from the genesis, testnet 4 from block 5,000).** An epoch pays a delegation,
  and a staking pool's shares, for the least that was bonded at ANY moment of the epoch. It was the smaller of the two ends: a
  delegator who unstaked right after an epoch began and staked again just before it ended was paid the whole epoch for 6 of 148
  blocks, at the cost of the others; a pool emptied and refilled at a reset price was still weighed at its old price. Python and
  Rust; golden vectors regenerated. **Update every testnet node, miner and validator at the same time:** the height is part of the
  parameter hash, so nodes with and without it do not connect at all, and two halves apart for more than 144 blocks do not merge
  again by themselves. `test_epoch_low.py`.
- **The anonymity set shown and enforced by wallets counts notes still IN the pool**, not every note ever deposited (20 in, 20 out,
  1 in was reported as "private, ring of 16" while 15 of the 16 were provably spent). API, web wallet, both CLIs.
- **The web wallet no longer asks the node about its own key images** (that told the node operator which future withdrawal is
  whose). It reads the list of all spent images (new: `GET /shield/spent`, `GET /spool/spent`) and compares at home.
- The web wallet asks for the address of a withdrawal (an empty field silently meant the user's own address) and says before every
  withdrawal what links it to its owner. Private staking: withdrawals and transfers from a pool of fewer than 16 notes need
  "Exit now" / `--exit-now` like the shield pool, and `spool_cli deposit` shows the quantum warning. `test_pool_privacy.py`.

Review of release77 (consensus: block validity is unchanged for every honest block; Python and Rust change together):

- **A copy of a block with another body no longer blacklists the real block.** The block hash covers the transactions only
  through the merkle root, and a block that did not extend the tip entered the side-block cache after its signatures were
  checked but before its merkle root was. Anyone, with no proof of work, could send a copy of a competing block with a different
  transaction list: the branch failed with "Invalid merkle root" and the REAL block's hash was blacklisted, so the node stayed on
  its own fork for good (every ordinary 1-block race was enough). Now the merkle root, a repeated transaction (CVE-2012-2459)
  and the minimum fee (which depends on the signature's encoding) are checked before any cache. Python and Rust.
- **The block size limit no longer depends on display data.** It counted `art_score` and `nft`, which a node adds after
  accepting a block: a block of exactly 1,000,000 bytes was accepted when mined and then refused by every node that synced or
  replayed it (sync stopped there for every new node; a node restarting from a snapshot older than that block cut its own chain).
  The limit is on `Block.consensus_size()` / `codec::consensus_size`, the same number on every node.
- **Header and transaction integers must be integers** (i128). Python accepted `nonce: "x"`, `1.5`, `null`, `true`, where the
  Rust node refused the block (a Python/Rust chain split by one block), and `index: 4.0` stopped half-way through applying the
  block. An unexpected error after the block's checks now restores the state like any other internal error.
- **Rust P2P: no ban for "Attestation does not match the block at that height".** Python stopped penalising this ordinary fork
  disagreement on 6 December; the Rust engine still did and would ban honest peers for 24 h. Protocol vectors regenerated.
- **The coinbase carries no signature and no public key.** Nothing covers these two fields, so anyone could fill them in a copy of
  a real block with up to 1 MB of junk, without proof of work, and nodes stored and relayed that copy. Python and Rust.
- **Signatures and public keys have one spelling: lower-case hex without spaces** (a signature at most 144 digits). The hex reader
  skips spaces, so the same padding was possible in a signed transaction, e.g. an attestation, which pays no fee by size.
- Blocks, transactions and attestations are relayed as the node parsed them, not as the bytes the peer sent.
- Rescue key: the LM-OTS randomizer is derived from the key and the message (a second signature of the same message revealed
  more of the one-time key). The double-signing guard keeps "void" ilock promises across restarts.
- docs/25 section 5a-5c: what the quantum emergency fork must also switch off (ChainLock, InstantLock, slashing) and what a
  rescue spend must carry (tokens, NFTs, names, stake, vault rights). `test_block_binding.py`.

ArtCoin Wallet for Android, and payment links that work wherever they are pasted (no consensus change):

- **`apps/android`: the wallet as an Android app** with the mainnet and the testnet: QR scanner (addresses, ArtNames, payment
  requests), fingerprint unlock, sharing of addresses and payment links, a check that the recovery phrase was written down,
  `artcoin:` links from other apps, back button, no screenshots of secrets, keys encrypted in the app's private
  storage. Built with `build.sh`, signed with a key made by `new_key.sh`.
- **Payment links are understood with text around them**: a sentence, quotes or a full stop after the link, `&amp;`, a missing
  `https://`, an explorer address page, an address broken over two lines. The full web wallet did not know payment links at
  all and answered "Invalid address"; it now fills in the address, the amount and the invoice. The token and ArtNFT forms
  take a request without an amount and explain why they refuse one with it. The explorer's search opens a payment link.
- Two different addresses or requests in one text are refused, never guessed.
- The wallets ask the network's public node directly (`seed1`, on the mainnet `node1`) instead of an explorer's address.
- An open web wallet or app locks after the chosen time without use, not only when it is opened again.
- `Max` no longer changes the amount fixed by a payment request.
- A new wallet starts on the mainnet; the network button at the top switches to the testnet. Before the launch it says that the
  mainnet has not started. A wallet page opened on the testnet explorer or on a local node still starts on the testnet.

InstantLock (consensus: rules v13 from `ILOCK_PROOF_HEIGHT`, testnet block 45,000; mainnet from genesis):

- **A double spend no longer stops the ChainLock for 144 blocks.** Testnet 3, 19 December, during the spam test: two
  transactions for one sender and nonce reached two nodes; the validators split, no lock formed, a miner took one, and
  every validator that had promised the other refused every block until the conflicting one left the 144-block window
  (they would have been slashed: an `ilock_attest` needed only their own promise). Now the evidence must show that the
  lock formed -- it carries the other validators' ilocks (`lock`), which with the accused held more than 2/3 of the
  lock weight at the promise's height -- and a validator attests again once the other side's ilocks hold at least 1/3
  (the promised transaction can then never have been locked). Safety is unchanged: a lock and a conflicting ChainLock
  still need more than 1/3 of the weight to sign both. Nodes keep the lock weights of the last 288 blocks (in the
  snapshot); `GET /ilock/votes/<sender>/<nonce>?h=` shows a validator the weights; contested nonces are kept until they
  leave that window. Rust core and a new golden vector (`golden_chain_ilock_proof.json`, 8 refused variants) included.
  **Every node must run this release before block 44,712 (288 blocks before the activation).**
- **Validators lock many payments without rewriting their guard file for each.** Under the spam a validator rewrote
  (and fsync'd) the whole double-signing guard for every ilock, so almost no payment got locked; the promises of one
  round are now recorded in one write (`standalone.py`, the node's ilock loop).
- `tools/ilock_check.py` pays what a busy node asks; `tools/stress_spam.py --doublespend N` sends two transactions with
  one nonce to two nodes every N seconds and checks that the ChainLock keeps up; it no longer makes double spends by
  accident (a request that timed out is sent again unchanged, to the same node).
- **Android app (testnet preview).** `apps/android`: the browser wallet packed as an APK, with its own storage, no
  screenshots of a recovery phrase and no code from the network.
- **Mainnet parameters.** Launch time 2027-01-05 14:38:00 UTC, initial difficulty 30 bits (was 26: the first day would have
  had about 490 blocks instead of 144 with one CPU core), Community Grants address, seed `seed1.artcoin.network:5000`.
  The genesis message is provisional: it gets the latest figure, and so a new chain id, before the launch
  (`tools/set_genesis_memo.py`, `tools/release_check.py`). The Rust defaults follow (ChainLock minimum 4 included).
- **Testnet 4.** One block every 30 s (testnet 3: 10 s), a third of the blocks to store; InstantLock and the art seed from
  the genesis, like mainnet. New chain id `547dae78dc7dtest`: testnet 3's chain, coins and names do not carry over, its
  database is refused, the token registry starts empty. Wallets need 0.8.1.
- `tools/regen_vectors.sh` regenerates every golden vector in the right order.
- **Standard keys from the seed phrase (BIP39 / BIP32 / BIP44).** New wallets derive their key at
  `m/44'/4280916'/0'/0/0` and the rescue key on a hardened branch of its own, so that hardware wallets and other wallets can
  support ART with their existing code (docs/33-seed-derivation.md, with vectors from an independent library). Python wallet,
  miner, web wallet, extension (0.8.0) and SDK. Existing wallets and wallet files keep working. A phrase made earlier still
  opens its address: the wallet asks the node which one was used; elsewhere pass the scheme "v2". No consensus change.
- **Wallet 0.7.11: a stored old default node is replaced.** Wallets installed earlier had saved the explorer's first
  address (or the seed's IP address) as their node, for mainnet too, and an update did not change it. The wallet now
  replaces those two addresses with each network's own (testnet-explorer / explorer.artcoin.network). A node you entered
  yourself stays.
- **Domain names instead of an IP address.** The testnet node is `https://seed1.artcoin.network` (REST) and
  `seed1.artcoin.network:5001` (`--peer`), the testnet explorer `https://testnet-explorer.artcoin.network`. The wallet
  (0.7.10), the SDK, the tools, the explorer and the website use them; the old addresses keep working. The wallet links
  to the explorer of the selected network (mainnet: `explorer.artcoin.network`, which opens with mainnet).
- **A seed known by name and by IP address is one node.** A node linked to a seed by its name also learned the seed's IP
  address from its peers, dialed it, dropped one of the two links as a duplicate, and started again without a pause. It
  now remembers which node answered at an address and does not dial another address of a node it is linked to (Python
  and Rust). Update before using a name with `--peer`.
- **Important notice, security policy, privacy policy.** `DISCLAIMER.md` (no promise of value, no token sale, unaudited
  software, self-custody, early validators run by contributors, sanctions and the law where you are, services run by
  contributors, limitation of liability) and `SECURITY.md` (report privately through GitHub's private vulnerability
  reporting; response times; scope; safe harbor), linked from the README. The website gets /disclaimer and
  /privacy-policy (rendered from the same text) and a Legal column in its footer; the explorer footer links them; the
  wallet's welcome screen carries a one-line notice (0.7.9); the white paper opens with an important notice.
- **The DEAD address** `ART1dead00000000000000000000000000000000000000000000000000000000ad569634dead`: a valid address
  nobody can spend from (its payload is hand-picked by a published rule, `security.dead_address()`: "dead" + zeros +
  the smallest n whose checksum ends in "dead", n = 44374; no key hashes to it). ART, NFTs and tokens sent to it are
  locked for ever and stay visible; unlike a burn to `"0"*64` they remain counted in the supply. `/address/<it>` answers
  `"dead_address": true`; the explorer labels it (DEAD, unspendable) with a notice on its page; wallet 0.7.8 shows a red
  warning before sending to it. docs/29-address-v1.md and whitepaper 3.2. `test_dead_address.py`.
- **Review of release68.** `docs/32-release-signing.md` was listed but missing (the file was never written): added.
  The wallet's "fee much higher than the network asks" warning no longer moves past 20x the minimum with the node's busy
  figure (it could reach 100x); wallet 0.7.7. `test_chainlock.py` covers the mainnet minimum of four: each one offline in
  turn, the other three lock; three validators lock nothing. constants.py now points at whitepaper section 11.1.
- **Mainnet ChainLock minimum 7 -> 4 (consensus parameter, before genesis).** With the 1/3 cap, three validators must
  all sign, so one offline stops every lock; with four, any three lock. Proof of work is cheapest to attack in the first
  months: the project's own validators protect the young chain from the start, said openly in the whitepaper (11.1),
  and their share falls as independent validators join. Testnet stays at 3. Rust default follows.
- **Admin routes need the admin token** (review of release67). `/node/*` checked only that a request was local (loopback
  socket, no X-Forwarded-For, loopback Host); nginx in its default setup forwards internet requests exactly like that.
  They now also need `X-Admin-Token`, read from `<data dir>/admin.token` (created 0600 at first start) or
  ARTCOIN_ADMIN_TOKEN, like Bitcoin Core's cookie. `/node/stats` no longer fails on a node started without a miner.
- **Wallet 0.7.6: the approval window shows whole addresses and warns about look-alikes.** It showed the first 10 and last
  6 characters, which a vanity address can match (address poisoning). Every address is now shown in full, in groups of
  4; an address that starts and ends like a contact, a recent recipient or one of the wallet's own is a red DANGER
  warning, and one never paid before says so. The node's "busy network" fee multiplier is capped at 10x (popup and
  approval): a hostile node or a MITM on HTTP could raise every default fee and the "10x" warning with it. (An empty
  or unexpected chain id was already refused: `assertPinnedChain`.)
- **Replay guard keyed by signer + message hash**, not by the signature's bytes: a captured signed request re-sent with
  the same signature in its other encoding (DER / raw r||s, both valid) passed as new within the 10-minute window.
- **The REST mining pool never starts on mainnet** (it cannot check share proof of work; off by default since audit
  #12, now refused on mainnet even with ARTCOIN_UNSAFE_POOL=1). The Stratum pool is the one to run.
- **Release signing on the first install too:** `vps_setup.sh` verifies `<zip>.minisig` against
  ARTCOIN_RELEASE_PUBKEY (downloaded from the website and GitHub, compared) and installs that key as
  `deploy/release.pub` for `update.sh`. `docs/32-release-signing.md`: create the key once, sign every release.
  The mainnet service file no longer calls the node "central": it is one public node (seed + API) of the network.
- **Pool payout: no second payment when the payout is mined between two questions** (review of release66). After `/tx`
  answered "not found", a payout mined before `/address` was asked (or known to one node of a failover list and not yet
  to the other) looked like "nonce used by another transaction": the balances came back and were paid again. A used
  nonce is now only noted; the balances come back after 3 more blocks in which `/tx` still does not know the payout,
  and `/tx` is asked once more just before. The pool's write timeout is now SO_SNDTIMEO (sends only): a socket timeout
  set around a write also cut the read the handler thread was blocked in, disconnecting a miner quiet for 10 s.
- **P2P: legacy IP spellings and names that lead to local addresses are not dialed.** `127.1`, `2130706433` or
  `0x7f.0.0.1` passed the gossip check (the resolver still dials loopback), and a name can resolve to a private address
  (`router.lan`, `127.0.0.1.nip.io`). Learned addresses are now resolved before they are dialed and refused if they lead
  into a local network, unless the node itself listens on a local address or all its seeds are local (test networks,
  LANs). Seeds and `--peer` addresses stay the operator's choice. Rust node: the same check in its dial loop.
- **Mining pool: one solution counts once, a payout is never lost or paid twice** (review, 21 December). Duplicate
  shares were checked per connection by (job id, nonce): every connection of one address hashes the same header, so one
  solution sent through 20 connections (or under several job ids) was credited 20 times and took the other members'
  rewards. Shares are now deduplicated by their hash, pool-wide, per tip. Payouts deducted the balances once the node
  had put the transaction in its mempool (lost if it was dropped later) and signed a new one with a new nonce when the
  node's answer timed out (paid twice). Now one payout is in flight at a time: signed, written to the state with the
  balances moved into it (fsync) and only then sent; re-sent unchanged until it is 3 blocks deep; its balances come back
  only if its nonce was used by another transaction. The state file is written with fsync and keeps the PPLNS window
  across restarts. At most 2,000 connections (64 per IP); a miner that does not read a job within 10 s is disconnected,
  and jobs are sent on separate threads (one slow miner held up every job). `--new` writes the pool wallet encrypted
  and the pool asks for its passphrase once at start. `test_pool.py`.
- **`seed.artcoin.org` removed from the DNS seeds**: the domain is not the project's, and whoever registers it would
  point every new mainnet node at hosts of their choice.
- **P2P: a public peer can no longer plant private addresses.** Gossiped 10.x / 172.16-31.x / 192.168.x, loopback,
  link-local, unspecified, multicast and 240/4 addresses (and localhost / .local names) are ignored unless the peer that
  sends them is itself on a local network; each counted as its own netgroup, so the table could be filled with them and
  the node made to dial them. Same rule in the Rust node (`is_local_host`).
- **Wallet files written by the stand-alone miner are mode 0600** (they hold the seed phrase; they were world-readable).
- **Signing refuses the pure-Python `ecdsa` fallback** in the validator / pool signer unless ARTCOIN_ALLOW_PURE_ECDSA=1:
  it is not constant-time (Minerva) and a validator signs thousands of messages with one key. coincurve is required.
- **Deploy: the code belongs to root, only the data to `artcoin`.** `update.sh` gave the whole /opt/artcoin to the
  service account and then ran its scripts and pip as root (a compromised service account could become root at the
  next update). `vps_setup.sh` likewise. The ARTCOIN_TRUST_PROXY comment no longer says the compose file sets it: that
  file publishes the node port directly and must not.
- **Old blocks no longer stay whole in memory (cold blocks, no consensus change).** Every block of the chain used to be
  held with all its transactions, art score and NFT: on testnet (60,000 blocks, 199 MB of json) about 300 MB of a 1 GB
  seed, growing with every block. Blocks deeper than `HOT_BLOCKS` (2,000; `ARTCOIN_HOT_BLOCKS`) now keep only their
  header (`models.ColdBlock`, ~400 bytes); the body is read back from the database on use through a 512-block cache.
  Startup indexes each block as it is read and never holds the whole chain. Request paths do not read cold blocks:
  `/stats` keeps running totals of the cold part (counted as blocks cool, below any possible reorg); the address index
  stores each entry's kind (bits 16-18 of the ref), so an address page counts and filters without reading blocks and
  reads only the rows it shows; a tx-hash prefix search uses the hash index instead of walking the chain. On a
  5,000-block regtest chain: blocks in memory 31.5 MB -> 4.9 MB (hot window 500), every endpoint as fast as before.
  `test_cold_blocks.py`; the whole suite also passes with a 10-block hot window.
- **Smaller chainstate in memory and on disk (no consensus change).** After release63 the testnet seed still held a
  73 MB chainstate and three 69 MB anchors: the unspent outputs are real (every coinbase a miner never spends stays an
  output) and the NFTs are real. Now: the snapshot stores outputs and NFTs as rows under one field list instead of one
  json object each (-44% on a busy regtest chain); `UTXO` and `ArtNFT` use `__slots__` and share one string per address
  (-30% memory for 60,000 NFTs and 150,000 outputs); a restart reads only the anchors' heights and hashes, and an
  anchor's state is checked against its MAC when a reorganisation reads it (the three were read in full at every start).
  Older snapshots (objects) are still read; a node downgraded to an older release cannot read the new form and rebuilds
  its state from its blocks.
- **Chainstate no longer grows with every output ever created.** Spent outputs were only marked spent and kept for
  good: on testnet (block 59,634) they were 57 MB of a 99 MB chainstate, written into every snapshot and every reorg
  anchor. They are now deleted when spent and skipped when an older snapshot is loaded. Nothing read them (balances,
  FIFO order, the state hash and the Rust node use unspent outputs; change keys never depend on the set's size; a reorg
  rebuilds from an anchor plus replay); the old and the new code reach the same state hash on the same blocks. The
  explorer's "Claimed" amount of a claim older than release58 is no longer shown once its payout has been spent.
- **Reorg anchors stay on disk.** A node with a database keeps only each anchor's height and hash in memory and reads
  its state back when a reorganisation needs it (three 94 MB copies stayed in memory on the 1 GB testnet seed).
  On a busy regtest chain of 1,500 blocks: snapshot 4.2 MB -> 1.3 MB, UTXO set 6.3 MB -> 1.9 MB, anchors 11.7 MB -> 0.
  `test_state_size.py`.
- **A node that is far behind no longer mines its own branch when its peer is slow** (testnet, 21 December, block
  52671). The seed ran out of memory (31 MB free, 1.2 GB swap) and sent nothing for minutes; a node that had been off
  overnight hit the mining gate's stall fallback and, at ASERT's eased difficulty, mined 5,900 blocks of its own -- past
  the finality depth. The fallback now applies only when the peer is at most `FALLBACK_GAP` (6) blocks ahead or our own
  tip is recent (`OLD_TIP_BLOCKS` = 30 block times); otherwise the node keeps asking for the peer's branch and waits.
- **P2P block handler: `sync_until` read once.** Another thread could clear it while `submit_block()` ran and the handler
  failed with `TypeError: '>=' not supported between 'int' and 'NoneType'` (seed log, same day).
- `tools/interop_p2p.py` prints its verdict in one write (a P2P log line could split it and fail the test).
- **Wallet 0.7.5: no more empty screen while the node is slow.** Every node request has an 8 s deadline (tried once more
  on a timeout or network error); the balance shows as soon as `/address` answers instead of waiting for the activity
  list too; and the last balance and activity seen are shown the moment the popup opens ("Updating…"), replaced when the
  node answers, or marked "Last known balance · the node is not answering". Before, one stalled request held the whole
  screen on its placeholders (testnet, 20 December). `test_wallet_slow_node_e2e.py`: the real extension behind a proxy
  that stalls chosen paths.
- **Quantum sunset policy decided** (docs/25 §5.4, whitepaper §17): after the sunset height ECDSA no longer authorises
  spends, but ART1 coins are neither burned nor confiscated -- the owner moves the whole balance to ART2, with no deadline,
  by signing once with the address's rescue key. Addresses without a rescue key and unwithdrawn shield / private-staking
  notes are frozen, not burned. Wallets warn when an address without a rescue key is created or imported.
- The white paper's source document (`docs/whitepaper/artcoin.docx`) is no longer in the repository; only `artcoin.pdf` is published.
- **REST rate limiter store** (node policy). limits' in-memory store started a 0.01 s timer thread after nearly every
  request to sweep expired keys (the seed's threads were numbered past 12,000) and the sweep raced with the requests
  (`KeyError: 'LIMITER/...'` in the seed's log, 19-20 December). `artcoin/network/ratelimit_storage.py` ("artmem://")
  keeps the same counters, sweeps from one daemon thread every second and removes keys under their lock.
- **A clean stop writes the chainstate snapshot** (`systemctl stop/restart`, Ctrl+C): the next start replays no blocks
  (the snapshot is otherwise written every 100 blocks). It waits at most 20 s for the chain lock.
- **What a claim paid is shown** (node-local, wallet 0.7.3). A `claim` transaction carries no amount -- it pays the
  rewards owed when it is mined -- so the explorer showed ₳0 although the wallet received the rewards. The node records
  each claim's payout (kept in the chainstate snapshot; a claim from before is found from its payout while unspent):
  `GET /tx/<hash>` and `/address/<a>/txs` give `claimed_amount` (artoshi). The explorer shows "Claimed ₳X" and the
  claimer as the recipient; the wallet's activity shows "+₳X".
- **A double spend no longer stalls ChainLock for MAX_REORG_DEPTH blocks** (node and validator policy). 19 December
  spam test: three validators (exactly 2/3 of the lock weight) signed one payment of a double spend, the seed's
  validator -- too busy -- signed neither, and the other payment was mined. The three could not show that their promise
  never became a lock, and ChainLock waited 144 blocks: 24 hours with mainnet's 10-minute blocks, and anyone could do it
  again with a cheap double spend. Now a validator that signed neither payment is offered the mined one
  (`/ilock/todo`, `"mined": true`) and signs it, so the mined side carries everyone who did not sign the other side and
  reaches 1/3 unless the other side really held > 2/3; a validator offered a payment for a nonce it already promised
  sends that promise again instead (its ilock was lost), and never signs the other; `standalone.py attest
  --extra-node URL` asks more nodes for the votes. `ilock_status` (every `/tx` lookup) no longer walks the ilock store.
- Wallet 0.7.2: when the network gets busier between the review and the send, the review shows the fee it now asks
  and the user presses Send again (it used to fail with "Network busy"). Nothing is paid without asking.
- `tools/stress_spam.py`: "the nodes stayed together" now means never more than 10 blocks apart and together at the
  end; a node that did not answer within 10 s is reported, not counted as a split.
- **A busy peer keeps its link** (node policy). Testnet 3, 19 December spam test: each peer had a hard limit of 1,000
  messages a minute, and the seed dropped the Ubuntu node's link -- silently -- when thousands of relayed transactions
  and ilocks (and the ilock pool sent again on every reconnect) went past it; the two halves mined apart for minutes. Now
  a peer past its handshake keeps its link: its relay messages (tx, inv, ilock, attest, peers) past 20,000 a minute are
  ignored for the rest of the minute (logged once; blocks always pass), and only past 100,000 a minute is the link
  dropped. Before the handshake the limit stays 1,000. Every lost link is logged with its reason (`[P2P] disconnected
  from ...: nothing received for 190 s`, `closed by the peer`, `too slow`, ...), every new one with both heights, and a
  lost seed is redialled at once.
- **ilocks survive a restart and a lost link** (node policy). The node saves its ilocks to `ilocks.json` (every 30 s
  when they changed, and on a clean stop) and reads them back at start (each one checked again); on a new link it sends
  its ilocks contested pairs first; and a mined (sender, nonce) keeps its ilocks for MAX_REORG_DEPTH blocks. On 19
  December the only proof that three validators' promises never became a lock (the seed validator's ilocks for the
  other payment) was lost -- pruned once mined, gone in the seed's restart -- and ChainLock waited 144 blocks.
- **Dropped transactions are reported** (node policy, wallet 0.7.1). A transaction a full mempool gives up for a
  better-paying one is remembered (the last 20,000), and `GET /tx/<hash>` answers `"status": "dropped"` with the reason.
  The wallet app shows "Not sent" with a "Send again with a higher fee" button (same recipient and amount, the High fee);
  the explorer shows "Not sent". It used to stay "pending" for ever.
- Validators say when they will attest again after a conflicting block ("attesting again from block #N at the latest").
- `tools/stress_spam.py`: watches ChainLock and the nodes' tips for `--settle-minutes` (15) after the drain, compares
  the tips of every `--spam-nodes` node (new check "the nodes stayed together"), and sends the ordinary payments every
  `--user-every` seconds without waiting for the last one (it sent 2 in 10 minutes), counting dropped ones.
- `gunicorn.conf.py`: no gunicorn control socket (gunicorn 27 put it in the service user's home, which does not exist:
  "Control server error: Permission denied: '/home/artcoin'" at every start).
- **Rules v14: the art no longer drifts with the difficulty** (consensus; testnet from block 47,000, mainnet from its
  genesis; reported in issue #2). A block's art -- its aesthetic score, its ArtNFT's rarity and pattern -- is drawn from
  `sha256(block hash bytes)` (`poaw.art_seed`, `C.ART_SEED_HEIGHT`) instead of the block hash. A mined hash starts with
  as many zero digits as the difficulty demands, and those zeros became the top rows of the grid: with 16 leading zeros
  a Mythic was ~14x more common than the table intends, with today's testnet 6-8 a little rarer. A second SHA-256 is
  uniform at every difficulty. The ArtNFT's `art_hash` is the seed (its id is unchanged), and a block's `art_score`
  carries `art_hash` too, so explorers and wallets draw the picture the score was computed from. Rust:
  `poaw::art_seed`, `Params::art_seed_height` (a params file without the key = never: the committed golden chains are
  unchanged). The consensus parameters hash changes: every node must run this release before block 47,000.
- **JavaScript SDK fixes** (issue #3): a non-2xx reply now always throws `NodeError` with the node's status and
  message -- a busy node's 429 used to be returned as data, so `balance()` read 0 and `nextNonce()` 1; `toArtoshi`
  refuses exponent-form numbers with more than 8 decimals (`1e-9` used to become 0); `verifyTransaction` follows the
  node's signature rule (DER accepted, a raw signature starting with `0x30` refused; new `verifyNodeSignature`);
  `privateKeyFromEntropy`, `rescueCommitment` and `entropyToMnemonic` require 16 or 32 bytes of entropy (an empty
  string gave a key anyone could work out). docs/TX_HASH_SPEC.md documents the `0x30` rule.
- **Two nodes with different views of the InstantLocks no longer split for good** (node policy). Testnet 3, 19 December,
  09:35: double spends sent to two nodes (by the spam tool's retry, now fixed) left each node holding locks the other
  never saw; at block 42,004 both mined a block, and the seed refused the other side's heavier branch because it
  contradicted a lock -- silently, and for ever, since no side could get a ChainLock. After 144 blocks the halves could
  not re-join. A branch that contradicts a lock this node holds is now refused only while it leads by up to 12 blocks of
  work (`ILOCK_FORKCHOICE_GRACE`) and carries no ChainLock; beyond that the node follows it and says so. A node that
  does not follow a heavier branch now logs why (InstantLock, ChainLock, finality depth, checkpoint).
- `tools/rollback_chain.py`: rolls a stopped node's chain back to a block (from the newest reorg anchor, seconds; a copy
  of the database is kept first), so it can follow a branch that forked deeper than the finality depth.
- Explorer, network page: the ChainLock shows in red with how far it trails the tip when more than 20 blocks behind.

Mempool (node policy, no consensus change):

- **A busy mempool asks for a higher fee.** Up to 59 % full the normal minimum; from 60 % it doubles for every further
  10 % (2x, 4x, 8x, 16x) and stops at 32x when full. It falls back as soon as the mempool drains. A spam of cheap
  transactions from many addresses is refused (`Network busy: fee too low (...)`) before it fills the mempool, and one
  that pays has to pay more the fuller it gets; the cap keeps ordinary fees from running away. Blocks are not affected.
  `GET /fee` reports `min_multiplier`, `min_fee` and `busy`, and never quotes a tier below what the node asks; the
  extension (send, tokens, NFTs, staking, dApp requests) pays it. A transaction coming back from a block a reorg undid
  is not refused for its fee.
- **An empty network quotes the minimum fee.** `/fee` averaged what the last ten blocks with user transactions paid,
  and a block without any never moved that average: after the stress tests an empty testnet went on quoting "medium"
  at 122 artoshi/vB, 12x the minimum. A block without user transactions now counts as the minimum rate, and while
  everything waiting fits in half a block every tier is the minimum ("high" twice that).
- **The mempool is indexed.** The node looked up every incoming transaction by walking the whole mempool under the
  chain lock (the duplicate check hashed every pending transaction; RBF, the nonce chain and the InstantLock work list
  scanned it): with 5,000 pending transactions under a flood, the kind of lock hold that stopped nodes on testnet 3.
  These lookups are now dictionary reads (`core/mempool.py`).
- `tools/stress_spam.py`: many addresses flood the mempool while an ordinary payment is made at the quoted fee; checks
  that the node keeps answering, the fee stays within 32x, the payment gets in, and the mempool drains afterwards
  (docs/developers/stress-test.md).

Wallets (no consensus change):

- **The web wallet's script did not run at all.** Its send function declared `timestamp` twice, a syntax error that
  stopped the whole page (the extension's "full wallet" is built from it). Fixed; a test now parses every script of
  the web wallet and the extension with `node --check`.
- **Switching wallets no longer asks for the password every time.** One unlock opens every wallet that uses the same
  password; a wallet with another password asks for it once per session. A wallet added while one is open takes its
  password. Auto-lock after 5 minutes, 15 minutes, 1 hour or 4 hours (Settings).
- **The wallet app is lighter on the node.** It asks `/chainlock` every 4 seconds and reloads the address only when a
  block arrives, while a transaction is pending, or once a minute (it reloaded everything every 15 seconds, NFTs
  included, and redrew the page); nothing is polled in the background. Activity and NFTs load a page at a time.
- **Extension 0.7.0**: a wallet switcher with balances; activity grouped by day with pending and Instant-locked
  transactions on top and a detail screen per transaction (status up to "Final (ChainLocked)", explorer link); after a
  send, its progress live (sent, Instant lock, block, ChainLock); an address book and recent recipients in Send; a
  warning when a recipient looks like a known address but is not one (address poisoning), and when it is new.
- **The explorer's `/wallet` is now the same app as the extension**, as a web page (`apps/wallet-extension/build_web.py`);
  the previous page, with backups, validator tools, private notes and the marketplace, is `/wallet-full`. The session
  survives a reload of the tab.
- `/chainlock` answers cross-origin requests (CORS), like the other read endpoints.

Node (no consensus change):

- **A node stopped answering for minutes after a restart: its first reorg replayed the whole chain from genesis.** Seen
  on testnet 3 during the stress test of 18 December, at block 34,99x: node1 (restarted 20 minutes earlier) lost a
  one-block race to the seed and spent minutes at 90% CPU under the chain lock. A reorg starts from the newest reorg
  anchor (a state copy taken every 72 blocks) below the fork, but anchors lived only in memory, so for 72 blocks after
  every restart (12 hours on mainnet) there was none and the reorg re-validated every block since genesis. Anchors are
  now stored in the chain database (authenticated like the chainstate snapshot) and read back at start; a database
  without them uses its loaded snapshot as the first anchor. A reorg also no longer rebuilds the address index from
  every block of the chain: it keeps the node's own index and corrects only the blocks that left or joined the main
  chain. A replay from genesis (`--verify-db`, a damaged snapshot) no longer serialises the state every 72 blocks.

P2P (no consensus change):

- **A node stopped answering under a flood: a send to a peer blocked while it held the chain lock.** Seen on testnet 3
  during the stress test of 18 December: node1's log stopped, CPU idle, 169 KB stuck in the send queue of its link to
  the seed. A REST request that relays an ilock or an attestation (and the miner announcing a block) holds the chain
  lock and called `sendall()` on the peer's socket, which has no timeout on outbound links; when the peer did not read
  (it was itself waiting for its chain lock, behind its own send to us), both nodes waited for ever. Now each peer has
  an outbound queue and a writer thread: sending only queues, so no lock holder waits for the network. A peer that
  lets more than 64 MB pile up is dropped.

Validators (no consensus change):

- **A validator stopped attesting for good after one contradicted InstantLock promise, and slowed every node it used.**
  Seen on testnet 3 after the block 25,000 tests: the seed's validator refused every block from #25,027 on ("contradicts
  a payment this validator locked"), and each round it, and every validator holding promises, re-read every block since
  its oldest promise (600+ requests every 5 seconds). The nodes answered with 429 and timeouts, attestations arrived
  late ("outside the window") and the ChainLock stopped at #25,167. Now the check is exactly what the slashing rule
  (`ilock_attest`) counts: user transactions only (an attestation's nonce is a block height), at or after the promise's
  height, and at most `MAX_REORG_DEPTH` blocks below the attested block, so a validator attests again once the block is
  deeper. The stand-alone validator caches the blocks it read and walks back by previous hash: one request per new block.
  A failed request is reported as such, no longer as a contradiction.
- **What stopped the seed's validator at #25,027 was its own node's rate limit, not a conflict.** Block #25,027 holds
  only its coinbase. The validator re-read every block since its oldest promise each round; at #25,027 that passed
  the node's per-address read limit (200 a minute), the node answered 429, and the old check treated an unanswered
  request as "cannot check: do not sign" and printed it as a contradiction. From then on every round failed the same
  way. Now a node does not rate-limit programs on its own machine: a loopback request that no reverse proxy forwarded
  and no browser sent (no `Origin`) is exempt. Visitors through nginx/Caddy and web pages are limited as before;
  `ARTCOIN_LIMIT_LOCAL=1` turns the exemption off.

Node memory (no consensus change):

- **The address index keeps one int per entry and leaves attestations out.** Every validator signs every block, so
  attestations were 61% of all transactions on testnet 3 and most of the address index; each entry was a dict of eight
  fields. An entry is now `(height << 20) | position`, and the fields are read from the block when a page is shown.
  Measured on testnet 3 at block 9,837: the index held 29,354 entries in 10.3 MB; without attestations about 12,000
  ints remain (under 1 MB). API answers are unchanged, except that validators' `tx_count` no longer counts their
  attestations.
- **`/tx/<hash>` no longer scans the whole chain for a hash it does not know.** It looks through the last 2,000 blocks
  (recent attestations, a moment after a reorg) and stops; before, any unknown hash made the node hash every
  transaction ever.
- **`tools/mem_report.py`**: loads a copy of a node's `chain.db` and shows what holds its memory (blocks, indexes,
  UTXO set, NFTs, assets) and how many KB each block adds.

Payments (no consensus change):

- **Pay to an ArtName in the wallet extension.** Send, token send and NFT send take `name.art`: the wallet shows
  `name.art → ART1…` as you type, shows both on the review screen, and resolves the name again right before signing; if
  it moved to another address in between, nothing is sent.
- **Payment requests: `artcoin:` URIs, QR codes and `/pay` links** (`docs/developers/payment-requests.md`). Fields:
  address, amount, label, message, invoice, expiry, network, ArtName. The payment is an ordinary transfer whose memo is
  the invoice reference. A wallet refuses an expired request, a request for the other network, and one whose ArtName no
  longer points to its address. One parser, `apps/wallet-extension/popup/payuri.js`, serves the extension and the
  explorer.
- **Extension: Receive → Request a payment.** Amount, label, what for, invoice reference (made for you), validity;
  shows the QR code, copies the `artcoin:` URI or the pay link, and watches for the payment: *Payment seen* in the
  mempool, *Paid (Instant) ✓* once an InstantLock holds it, *Paid ✓* in a block. Recent requests are kept with their
  state. Paste a request into Send → To to pay it (the amount is filled and locked).
- **Extension: `art_pay`.** A website (the explorer's `/pay` page, a shop) asks the wallet to pay a request; it needs
  no connection, and the approval window shows who is paid, for what, the invoice and the expiry.
- **`/address/<addr>/txs` returns the memo of transfers** (in confirmed rows and in `pending`), so a receiver matches an
  invoice before the block.

Explorer (no consensus change):

- **`/address/<addr>/txs`: an address' whole history, a page at a time and by kind.** `?type=all|art|token|nft|names|
  validator|mining|other`, `?limit=1..100` (default 25), `?offset=N`; newest first. It answers the total of the chosen
  kind, the count of every kind, the direction of each row (in / out / self), the action's payload when it is small,
  and the address' transactions still in the mempool (marked when an InstantLock holds them). `/address` still
  returns only the last 20.
- **Receivers of token, NFT item, ArtName and multisend transfers see them in their history.** Those actions name
  the receiver in their payload (`"to"`), not in the recipient field, so they were indexed only under the sender. A
  transaction to oneself is listed once (it was listed twice), and actions are no longer collected under the zero
  address.
- **`/address/<addr>/nfts`: the NFT gallery a page at a time.** `?rarity=Mythic|...|Common|locked`, `?limit=1..96`
  (default 24), `?offset=N`; rarest first. Answers the count of every rarity and of the NFTs locked by a validator.
- **`/address/<addr>/validator`: the staking section of an address.** The validator it runs (status, the block it
  becomes active, share of the active validators' weight, own and delegated stake, locked NFTs, uptime in the current
  epoch against the 80% reward threshold, delegators), the validators it stakes to, and its unbonding stake.

Fix:

- **A wallet file of an older stand-alone miner (`public_key` / `private_key`) loads in every tool.** The testnet
  seed's mining wallet could not be merged (`nft_merge_up.py`) or registered as a validator (`KeyError:
  'public_key_hex'`).

Testnet reset (testnet only):

- **`TESTNET_GENESIS_MEMO` = "ArtCoin testnet 3"**, new testnet chain id `f685ca41cb85test` (was `0c0426626109test`):
  transactions of the previous testnet cannot be replayed on the new one. Pinned in the web wallet, the SDK and the
  wallet-connect docs. The consensus vectors (built on the testnet genesis) are regenerated; their generators no
  longer depend on which token ids a public mint happens to give, nor the fork tests on the exact lock height.
  Mainnet is unchanged (`e0f2397cb08cmain`).

Tools:

- Stress tests are lighter by default (2,500 wallets, a 1,000-transaction flood): every wallet stays in the chain
  state, and three 10,000-wallet runs pushed the 1 GB testnet seed into swap.

Tools:

- **`tools/ilock_check.py`**: InstantLock checks on a live node -- a locked payment cannot be double-spent (same nonce,
  twice the fee, other recipient: refused by the node and by `--compare`; the block carries the locked payment), and
  the time from sending to the lock for `--count` payments (run it with a validator stopped or during a flood).

Speed (REST, no consensus change):

- **`/stats` no longer re-hashes the whole chain on every call.** It re-verified every block and transaction hash
  (`is_valid`) and summed every block, under the chain lock -- 3.8 s on the testnet seed, so every other request
  waited behind it (`/mempool` 1.4 s, `/assets/stats` 1.5 s). The totals now grow block by block (recomputed only
  after a reorg), and only blocks added after start-up are re-hashed: the first call re-hashing the whole chain took
  43 s on the seed.
- **`/tx/<hash>` and `/search` look a full transaction hash up in an index** instead of hashing every transaction of
  the chain; an address search no longer scans transaction hashes at all.
- **`/address/<addr>?nft_limit=N`** (and `/search?nft_limit=N`): a wallet with thousands of NFTs answered 4.5 MB.
  The wallet extension asks for 120 (and for 1 when it only needs the nonce), the explorer for 24.
- `/holders` is computed once per block.

Fix (display only):

- **Wallet extension: a validator's extra stake on itself showed as "Unbonding".** Stake a validator adds to itself
  after registering is kept with its delegations (staker == validator); the extension hid those entries from the
  delegation list but subtracted only the registration stake, so the rest appeared as unbonding. It now counts them as
  own validator stake, and `/address` reports `breakdown.unbonding` (ART leaving a stake) directly.

Fix (mempool policy, no consensus change; Python and Rust):

- **A full mempool no longer drops accepted transactions in bulk.** At 95 % fill the node evicted every transaction
  below a fee threshold -- after it had answered them "ok" -- and a full mempool refused even a better-paying newcomer.
  In the testnet stress test 805 of 5000 accepted flood transactions (all at the lowest fees) were never mined. Now a
  full mempool gives a newcomer the place of the single transaction with the lowest fee rate (the last queued one of
  another sender, never one holding an InstantLock) if the newcomer pays a higher rate, and otherwise answers
  `Mempool full (min fee rate N artoshi/vB)` -- decided before the transaction is validated, so a flood against a
  full mempool is answered at once. Replace-by-fee works in a full mempool too; the same transaction sent twice is
  answered `Duplicate transaction` (it was `RBF fee insufficient`). Pool vectors regenerated.
- Stress tools: wait for a restarting node instead of crashing; the flood phase sends replaced transactions again.

Fix (no consensus change):

- **P2P: a short fork no longer gets the seed banned.** A node penalized a peer for relaying an attestation of a
  block it did not have at that height ("does not match the block at that height"). During a short fork that is
  every attestation of the other branch, so after three of them a node banned its only seed for 24 hours and stopped
  syncing. Only forged attestations and transactions (bad signature or key) are penalized now.

Tools (no consensus change):

- **`tools/nft_merge_up.py`.** Merges a wallet's ArtNFTs up the rarity ladder until it owns a chosen number of one
  rarity (e.g. ten Mythic NFTs for a validator's maximum boost). It counts what the wallet already owns, shows the
  plan and the merge fees first, merges the lowest-scored NFTs, never touches NFTs locked by a validator, and sends
  up to 25 merges per block until the goal is reached. `--yes` carries it out.

Apps for developers (no consensus change):

- **JavaScript SDK (`apps/sdk`, npm package `artcoin-sdk`).** Seed phrases and accounts, addresses, transaction hashing
  and signing, the minimum fee, builders for every transaction type a wallet can send (ART, ArtNFTs, validators,
  staking, governance, ArtNames, tokens, collections, marketplace, auctions, order book, AMM, vaults), a node client
  that reads prices and decimals for you, checks the chain id, sends up to 25 transactions back to back and waits for
  confirmations, and message signing for logins. Checked against the Python wallet and the golden vectors, and against
  a live node with every common action. TypeScript types included; `dist/artcoin-sdk.js` is a single-file browser build.
- **Wallet connect.** The Chrome extension (0.3.0) gives web pages `window.artcoin`: a site asks to connect, then asks
  the wallet to send a transaction or sign a message. Each request opens an approval window that shows the site, what
  the transaction does and what it costs; nothing is signed without the user's click, a locked wallet asks for its
  password there, and keys never leave the extension. Connected sites are listed in Settings and can be disconnected.
  Example dApp: `apps/sdk/examples/demo-dapp`. Docs: `docs/developers/sdk.md`, `docs/developers/wallet-connect.md`.
- **Wallets: 1 transaction in 256 was refused as "Invalid signature".** Nodes read a signature whose first byte is
  0x30 as DER; the web wallet and the extension send raw r||s signatures, and a raw one that happened to start with
  0x30 was refused. The wallets now sign such a transaction again one second later. The node rule is unchanged.
- Node: the ArtName, vault and governance endpoints allow cross-origin reads (CORS), so dApps can call them.
- **Wallet extension 0.4.0.**
  - **Staking in the popup:** stake, unstake and claim. Validators are listed in random order with their commission and
    share of all stake; full ones (at the 15% cap) cannot be picked. The amount is checked against the minimum
    (1 ART), the room left before the cap and what must stay staked (nothing or at least 1 ART).
  - **Assets tab:** ArtCoin first (available, staked, to claim), then every native token the address holds, valued in
    ART at its AMM pool price ("no market" without a pool). Tokens can be sent from their page.
  - **Total value** at the top, in ART or USD (tap to switch). USD needs a price source, set in Settings; ART has no
    market price yet, so none is built in.
  - The approval window for websites shows stake and unstake amounts in ART and the validator's name.
- **Fair mint and app fees (rules v11, consensus change).** Active on testnet from block 20,000 and on mainnet with the
  other assets (block 52,500); nodes refuse peers of the old rules, so every node must update.
  - `token_fair_create` / `token_fair_mint` / `token_fair_close` / `token_fair_unlock`: a token that anyone mints in
    fixed lots, like an inscription token. Free or paid (the creator is paid, 1 % to the validator pool); limits per
    transaction, per block (spreads a mint over blocks against bots) and per address; an optional premine (with the pool
    reserve at most 50 % of the supply) that can be locked until a height; an optional pool reserve that opens an AMM
    pool with locked liquidity when the mint ends.
  - `app_fee`: apps (launchpads, marketplaces, bots, wallets) can take a fee on the actions they build, paid by the user
    in the same transaction: deploys, mints, listings, purchases, bids, orders, swaps, pools and ArtNames.
  - REST `GET /fairs`, `GET /fair/<id>`, `GET /fair/<id>/minted/<addr>`; SDK `actions.fairCreate / fairMint / fairClose /
    fairUnlock`, `withAppFee`, `client.fair / fairs`; CLI `fair-create`, `fair-mint`, `fair-close`, `fair-unlock`, `fairs`,
    `fair` and `--app-fee`. Wallet extension 0.5.1 shows fair-mint actions and app fees in its approval window.
  - Python and Rust cores agree on a new golden chain (29 blocks, 22 refused variants). Guide: `docs/developers/fair-mint.md`.
- **Fix: `/ilock/todo` stalled the node.** The InstantLock feed for validators waited up to 10 s for a payment while
  holding the lock every REST request takes, so every other request (explorers, `/stats`, attestations) waited behind
  it. It now waits without the lock and answers at once while InstantLock is not active; the validator then looks
  again a minute later.
- **`GET /names/primaries`**: every address's active primary ArtName in one request, so explorers can show names
  next to addresses (no consensus change).
- **InstantLock (rules v12, consensus change): payments final in seconds.** Validators lock a payment within seconds of
  it entering the mempool (more than 2/3 of the capped ChainLock weight, the ChainLock validator set); from then on no
  other transaction of that sender with that nonce enters any mempool, a block that contradicts the lock does not become
  a node's tip (unless its branch is ChainLocked) and validators never attest one. Breaking a lock is slashable: two new
  kinds of `validator_slash` evidence ("ilock", "ilock_attest"). Locks cover `transfer`, `art_multisend`,
  `token_transfer` and `token_multisend`; money received is shown as paid at once and spendable after its block. No
  extra fee. Testnet from block 25,000; mainnet from its genesis (locks start with the validators at block 1,000).
  REST `GET /ilock/<txid>`, `GET /ilock/todo/<validator>`, `POST /ilock`, `instant` in `GET /tx/<txid>`; SDK
  `waitInstant`, `instantStatus`. The unused `pre_confirm` code is removed. Spec: `docs/31-instant-lock.md`.
- **Fair-mint stress test: `tools/stress_fair.py`.** Funds up to 10,000 throw-away wallets and runs eight fair-mint
  scenarios (free, paid, pool reserve, locked premine, closed after its end, app fees, a pool the creator makes by hand,
  a burn during the mint), trades on the pools and the order book with app fees, sends transactions that must be
  refused, then floods the node (5,000 transactions by default) and reports what it accepted or turned away and why,
  the fee it recommended while the mempool filled, transactions and bytes per block, and the time to confirm by fee.
  Every check is compared with a second node. Guide: `docs/developers/stress-test.md`.
- **Node operators can raise the API limits of their own node:** `ARTCOIN_TX_RATE` (POST /tx/receive, default
  "100 per minute" per IP) and `ARTCOIN_READ_RATE` (other requests, default "200 per minute").
- **`GET /fee` measured the mempool against 5,000 slots on testnet too** (testnet holds 500), so its fill percentage
  and fee rose ten times too slowly there. It now uses the network's own size and reports `mempool_size` and
  `mempool_max`.
- **The assets CLI and the validator CLI open encrypted wallet files** (what `cli.py wallet` writes by default):
  the passphrase comes from `ARTCOIN_PASSPHRASE` or is asked for. Before, they stopped with `KeyError: private_key_hex`.
- **Tokens by holders, liquidity and market cap.** `GET /tokens?sort=holders|liquidity|market_cap|newest`; every
  token now carries its holder count, pool liquidity, pool price, market cap (only when the pool holds at least
  100 ART) and how many other tokens share its symbol. The default order is unchanged.
- **Verified assets registry (`registry/`).** A token or collection gets a ✓ in the explorer when its creator signs an
  entry with `tools/registry_sign.mjs`, lists the id on their website at `/.well-known/artcoin.json`, and the entry is
  merged after the `registry` check (`tools/registry_check.mjs`: signature, chain, website) passes. One symbol can be
  verified once per network. Docs: `docs/developers/token-registry.md`.
- **Mining with no key on the machine:** `miner.py --address ART1…` (also `--payout`, the node's name for it) mines to
  an address whose key stays in your wallet. Nothing secret is written or loaded; the address checksum is checked
  first so a typo cannot send rewards nowhere. Works with `--pool` too. The miner guide now starts with it.
- **Wallet extension 0.5.0.**
  - **Manage wallets:** each wallet in the list has a ⋯ menu to rename it, hide it from the list (shown again from
    the bottom of the list) or remove it from this browser (asks for its password and a confirmation that its seed
    phrase or key is written down).
  - **Privacy & keys** (Settings or the menu): shows the seed phrase or the private key after the wallet's password,
    hidden again after 60 seconds or on leaving the screen. The private key is the 128-character form that restores
    the same address; a wallet imported from a key has no seed phrase and says so.
  - **Explorer** opens this wallet's own page in the explorer.
  - **Mainnet / Testnet**: tap the network badge at the top, or use Settings. Each network keeps its own node URL. A
    node on the other network is reported at the top, and nothing is signed for it (as before).
- Node: `/validators` returns `stake_room`, the artoshi a validator may still take before the 15% cap (null: no cap).

Network fixes (no consensus change), found on the testnet when two miners found the same block height seconds apart:

- **Reorgs work again with real proof-of-work (root cause of the testnet forks).** The in-memory state copy a node keeps
  every 72 blocks (to bound the cost of a reorg) was taken before the difficulty update, so it held the previous
  block's target. A reorg started from it refused the very next block ("Wrong difficulty"), blacklisted the heavier
  branch and the node stayed on its own fork until it was restarted. The copy is now taken after the update. Regtest
  runs with proof-of-work off, which is why no test saw it; a new test mines with real difficulty. The Rust core was
  not affected.
- **A failed reorg is visible:** the node logs `reorg onto a heavier branch ... failed: <reason>` and `GET /node/p2p`
  shows `last_reorg_error`, `side_blocks` and `bad_blocks`. `tools/diagnose_fork.py` replays a peer's branch on a copy
  of the chain database and prints why it is not adopted.
- Validator list: a new validator shows `Warming up (active from block N)` during its first 100 blocks.

- **The seed node now asks its peers for blocks continuously.** The sync loop ran only on nodes started with `--peer`;
  a node without configured peers (the seed) asked once per connection, kept a stale height for its peer and mined
  its own fork while that peer was far ahead.
- **A stalled sync searches for the fork before mining.** When peers announce a higher block but none arrive for
  180 s, the node first asks them for their branch from 480 blocks below its tip and waits 60 s more; the log shows
  the last refusal reason.
- **No more stuck batches.** A block batch whose last block never came blocked every later fork search for that
  peer; it now expires after 60 s.
- **Dead links are dropped.** A peer that sends nothing for 190 s (not even a pong) is disconnected, TCP keepalive is
  on, and a silent peer no longer holds mining back.
- **Test tools:** `tools/artcoin_e2e.sh` (end-to-end check of every feature on a running node, compared with the
  seed) and `tools/stress_assets.py` (load test: 10,000 addresses, every transaction type, verified afterwards).
  `GET /assets/params` lists the v10 parameters (activation heights, name prices, fee split, grants address).

Consensus changes (rules version 10): activation heights, ArtName economics, allowlist mints.

- **Activation per feature.** ArtNames (and name sales) from block 3,282, ArtNFT transfers / sales from 6,562, tokens,
  collections, market, order book, pools and vaults from 52,500 (testnet 330 / 660 / 1,100); `art_multisend` from block 1.
  Until 6,562 miners keep their ArtNFTs, which favours the early miners as the first validators.
- **ArtName prices** per year: 10 / 7 / 5 / 3 ART for 3 / 4 / 5 / 6+ characters (1-10 years as before).
- **ArtName payments are split:** 50 % to the miners of the last 100 blocks by blocks found, 12 % to the Community Grants
  address (`GRANTS_ADDRESS`, exported as `GRANTS_ADDR_0..5`), the rest to the validator pool. The Rust core keeps the last
  100 miners itself; a snapshot resume now needs the last 101 blocks.
- **Allowlist mints:** `collection_sale` takes an optional Merkle root `allowlist`, `public_mint` an optional `proof`;
  `art-assets allowlist FILE`, `sale-open --allowlist`, `public-mint --proofs`.
- Fixed: the REST name endpoints (`/name/<n>`, `/name/resolve/<n>`, `/names`, `/name/primary/<a>`) answered 500.
- The pool miner stops at its share limit (no stray shares after `max_shares`).

Consensus changes (rules version 9): vaults and ART multisend.

- **Multisig** (`msig_create`, `msig_deposit`, `msig_propose`, `msig_approve`, `msig_cancel`): m-of-n accounts with
  2–20 owners holding ART and tokens; a payment leaves when the threshold of owners approved it.
- **Vesting and time locks** (`lock_create`, `lock_claim`): ART or tokens released linearly between two heights after
  an optional cliff, or all at once.
- **HTLC** (`htlc_create`, `htlc_claim`, `htlc_refund`): hash time-locked payments for atomic swaps with other chains.
- **`art_multisend`**: one transaction pays up to 100 addresses.
- New consensus constants `MSIG_MAX_OWNERS`, `MSIG_MAX_PROPOSALS`, `MAX_LOCK_BLOCKS`, `MAX_VAULTS_PER_ADDRESS`. Python and
  Rust agree on the extended golden chain (69 blocks, 79 invalid variants).
- **Mining pool** (not consensus): `GET /mine/candidate` takes `payout`, so a pool keeps the ART reward while each
  block's ArtNFT goes to the member who found it. Reference pool `python -m artcoin.pool.server` (Stratum-style jobs,
  vardiff, PPLNS, payouts with `art_multisend`) and `--pool host:port` in the standalone miner. See
  docs/30-mining-pool.md.
- REST `GET /vault/<id>`, `GET /vaults?address=`; asset command line `msig-*`, `lock-*`, `htlc-*`, `multisend-art`.

Consensus changes (rules version 8): ArtNames.

- **ArtNames (`name_register`, `name_renew`, `name_transfer`, `name_set_primary`).** Names such as `alice.art`
  (3–32 characters a-z 0-9 -) rented for 1–10 years; the yearly price is 100 / 25 / 5 ART for 3 / 4 / 5+ characters and
  goes to the validator pool. Anybody may renew; after expiry the owner has a 90-day grace period, then the name is free.
  An owner may choose a primary name for its address. Names are sold through native listings (`kind` "name") and
  auctions (`name`), held in custody while for sale. New consensus constants `ARTNAME_*`; the parameter hash changes.
- REST: `GET /name/<name>`, `/name/resolve/<name>`, `/names?owner=`, `/name/primary/<addr>`; `GET /address/<addr>`
  reports `primary_name`. The web wallet and `cli.py send` pay to `name.art`; the asset command line has `name`, `names`,
  `name-register`, `name-renew`, `name-transfer`, `name-primary`, `list-name`, `auction-name`, and token / item transfers
  accept a name. Buying and managing names is left to a separate name app; the wallet and explorer have no name shop.
- Python and Rust agree on the extended golden chain (59 blocks, 67 invalid variants).

Consensus changes (rules version 7): ArtNFTs from mining can be sold through native fixed-price listings and auctions.

- **ArtNFT listings and auctions.** `listing_create` takes `kind` "artnft" with `nft` and `price` (optional `expires`);
  `auction_create` takes `nft` instead of `collection` and `token`. While for sale the ArtNFT's owner is the custody holder,
  so it cannot be transferred, merged, used to register a validator or offered twice; ArtNFTs locked by a validator cannot be
  offered. A sale pays 1 % to the validator pool and the rest to the seller (no royalty). Third-party marketplaces can trade
  ArtNFTs without holding funds. Python and Rust agree on the extended golden chain; the asset command line has `list-nft`
  and `auction-nft`, and the web wallet has Sell and Auction buttons on each ArtNFT.

Consensus changes (rules version 6): public mint, batch mint, batch item transfer and token multisend are new actions, and
a collection can carry a provenance hash. Together with the earlier changes below:

- **Public mint (`collection_sale`, `public_mint`).** A collection's creator opens a sale (price, start and end height,
  limit per address, limit per transaction); anyone mints the next items for themselves and pays the creator in the same
  transaction (no protocol fee). Item n gets the uri `base_uri + n + ".json"`; `collection_create` takes an optional
  `provenance` (SHA-256 over the whole metadata set). `GET /collection/<id>` reports `sale_status` and `remaining`,
  `GET /collection/<id>/minted/<addr>` an address's count.
- **Batch actions.** `item_mint_batch` (up to 100 items), `item_transfer_batch` (up to 100 items, all or none) and
  `token_multisend` (up to 100 payments) in one transaction, with memos of up to 32,768 characters. New consensus constants
  `MAX_BATCH_ITEMS`, `MAX_BATCH_MEMO`, `MAX_MINT_PER_TX`; the parameter hash changes, so all nodes must upgrade together.
- **Several waiting actions per address (mempool).** An address may queue up to 25 unconfirmed transactions, actions
  included; each new action is dry-run on the state its earlier waiting transactions leave. (Before, an action needed every
  earlier transaction of the address to be confirmed.)
- Python and Rust implement all of it identically (golden chain `golden_chain_assets.json`, mempool vectors), the web wallet
  builds every new action, and the asset command line has `sale-open`, `sale-close`, `public-mint`, `mint-batch`,
  `transfer-batch`, `multisend` and `collection-create --provenance`.

Consensus changes: a new address format and new consensus parameters (`ADDRESS_VERSION`, `CHAINLOCK_DEPTH`), so the parameter
hash changes. Every address and wallet made with v1.0 is invalid, and a testnet made with v1.0 must be restarted with new
wallets. Both chain ids are unchanged. Upgrade every node, seeds included, at the same time.

- **Address v1 (256-bit, with a rescue key).** An address is now `ART1` + SHA-256 of the 64-byte ECDSA public key and a
  32-byte commitment to a hash-based one-time rescue key (LM-OTS, RFC 8554), plus a 4-byte checksum: 76 characters instead
  of 48. The rescue key comes from the seed phrase; if ECDSA is ever broken, a later fork can let each owner move the balance
  once with it. Transactions carry the 96-byte spend key in `public_key`. Python, Rust, the web wallet and the browser
  extension agree on shared vectors. Details: `docs/29-address-v1.md`.
  - Restore wallets from the seed phrase or the wallet file. A bare private key gets an address without a rescue key unless
    its rescue commitment is given too.
  - Wallets refuse to open a stored record in the v1.0 format; import it again from the seed phrase.

- **ChainLocks (fork choice).** Fixes a permanent split seen on the public testnet: a validator holding 99 % of the lock weight
  locked its own node's block during an ordinary mining race, and that node refused the heavier chain from then on.
  - No validator counts for more than 1/3 of the lock weight; a lock needs more than 2/3, so at least three validators.
  - Only attestations included in blocks count, and only for blocks at least 6 blocks below the tip (`CHAINLOCK_DEPTH`).
  - A valid competing branch that carries a lock is followed even if it has less work, so split halves re-join.
  - `GET /chainlock` also reports `depth`. Details: `docs/27-chainlocks.md` section 9.
- **Network map:** nodes tell their peers the countries of their own peers every 5 minutes (P2P message `peercc`, country
  codes only, never an address); `GET /network/map` adds the reported country pairs as `edges`. Country lookup uses the
  offline `geoip2fast` package (new in requirements, about 35 MB of memory; `ARTCOIN_NO_GEO=1` turns it off). Older nodes
  ignore the message. No consensus change.
- **Node mining waits for sync.** A node started with an empty database (or behind the network) used to start mining half a
  second after it began syncing: from genesis the difficulty is at its floor, so it found hundreds of easy blocks of its own,
  forked deeper than 144 blocks and could never rejoin the real chain (seen on the public testnet). The node's miner and
  `GET /mine/candidate` (external miners) now wait until no connected peer has announced a higher block (`503` with a
  reason meanwhile; the standalone miner waits and retries). A node started with `--peer` or seeds never mines without a
  connected peer; a node started with no peer at all (the first node of a network) mines on its own. A peer that announces
  more but sends nothing for 3 minutes no longer holds mining back. `POST /node/mine/start` now also starts mining on a node
  launched with `--no-mine`. No consensus change.
- **Mempool: impossible actions are dropped.** After every block a node now drops an address's first waiting transaction
  when the new state refuses it (an item another buyer got in that block, a cancelled listing, an ended auction), together
  with that address's later waiting transactions. Before, such a transaction stayed in the mempool for ever and blocked every later
  transaction of its address. Mempool policy, no consensus change.
- **Asset command line:** prints the transaction hash and the id of the token, collection, listing, auction or order it
  creates; `--wait` returns only after the block confirms the transaction (for scripts that send several actions from one wallet).
- **Developer documentation:** `docs/developers/` (tokens, NFT collections, launching and selling, trading, REST API),
  `docs/TX_HASH_SPEC.md` (transaction format, hash, signature, fee, with Python and JavaScript examples checked against a
  node) and `docs/21-assets.md` (consensus rules of every asset action).
- **Tools:** `tools/stress_spread.py` (testnet stress test: many senders pay many recipients in parallel, with a report).
- **Server update script:** `deploy/update.sh` now accepts the release zip `artcore-<ver>.zip` (one top-level folder) and
  refuses a zip without `cli.py` instead of copying it into a subfolder.
- **Repository:** the block explorer pages, ArtStats and the website are no longer part of this repository. The node's `/`
  returns a short JSON description of its API; the REST API and the web wallet at `/wallet` are unchanged.
- **Mainnet launch time** set to 2027-01-03 18:15:05 UTC (`LAUNCH_TIMESTAMP`); the genesis memo is still to be finalised.
- **Miner:** refuses to create a wallet when the `mnemonic` package is missing (it used to write a wallet without a 12-word
  recovery phrase and then crash).
- **Web wallet:** the round section badges are no longer clipped.
- **Tools:** `tools/check_network.py` watches several nodes and reports splits, reorganisations and who mined recent blocks.
- **White paper:** disclaimer and risk factors (section 22), ChainLock section updated, roadmap without an external audit stage.

## v1.0 — first public release

- Proof of work with ASERT difficulty, Proof of Art-Work scoring and ArtNFTs (six rarities).
- Validators with stake, locked ArtNFTs, epochs and uptime, ChainLocks and equivocation slashing.
- Staking, unbonding and reward claims; on-chain governance with stake votes and miner signalling.
- Native assets (tokens, NFT collections, listings, auctions, order book, liquidity pools) from block 105,000.
- Shield pool and private staking, switched on only by governance, never before block 210,000.
- Python node with P2P, REST API and explorer; Rust consensus implementation checked against shared golden vectors.
- Web wallet, Chrome extension, standalone miner and validator tools, public network map (`/network/map`, country level).

Network: mainnet chain id `e0f2397cb08cmain`, consensus `RULES_VERSION` 5.
