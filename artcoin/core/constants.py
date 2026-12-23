"""ArtCoin — Global constants

Consensus-critical constants: — ALL monetary amounts are now plain
integers counted in "artoshi" (1 ART = 100,000,000 artoshi), the same
integer-only model Bitcoin uses for satoshis. This removes floating-point
non-determinism from block validation across different machines/platforms.
See core/units.py for the human-ART <-> artoshi conversion helpers.
"""

from .units import ARTOSHI

# -- Block reward & halving ------------------------------------------------
BLOCK_REWARD      = 50 * ARTOSHI     # Genesis reward: 50 ART (int artoshi)
HALVING_INTERVAL  = 210_000          # same as Bitcoin
MAX_SUPPLY        = 21_000_000 * ARTOSHI   # 21M ART hard cap (int artoshi)

# -- Difficulty (ASERT -- see core/difficulty.py and docs/11-difficulty-mainnet.md)
INITIAL_DIFFICULTY  = 30          # bits of work for the first mined block (0 = PoW disabled, regtest)
MIN_DIFFICULTY_BITS = 1           # easiest allowed target (hard floor; stall rule stops here)
BLOCK_TIME          = 600         # target seconds per block (10 min = 144 blocks/day)
ASERT_HALFLIFE      = 43_200      # 12 h: target changes 2x per 12 h of schedule drift
STALL_THRESHOLD     = 7_200       # 2 h without a block => stall rule starts easing
STALL_STEP          = 1_800       # ...by 1 bit (2x) per 30 min after that
# No block may carry a timestamp earlier than this (consensus). ASERT is anchored on block 1's timestamp: without a floor a
# miner could stamp block 1 with ts=1 and the difficulty would fall from its initial value to 1 bit for millions of blocks (audit #1).
# MUST be set to the real launch time (UTC seconds) BEFORE mainnet starts; 0 disables the rule (regtest / testnet profiles).
# Mainnet launch: 2027-01-05 14:38:00 UTC.
# Block 1 can be found from that second on. Keep artcoin-rs params.rs in step (tools/release_check.py checks it).
LAUNCH_TIMESTAMP    = 1_799_159_880   # 2027-01-05 14:38:00 UTC; block 1 may not be stamped earlier
# The local mining pool is bookkeeping only and cannot verify share proof-of-work (audit #12): off unless an operator
# explicitly turns it on (ARTCOIN_UNSAFE_POOL=1).
MINING_POOL_ENABLED = __import__("os").environ.get("ARTCOIN_UNSAFE_POOL") == "1"
# Block 1 must be stamped within LAUNCH_TIMESTAMP .. LAUNCH_TIMESTAMP + LAUNCH_WINDOW. The ASERT schedule starts at the launch time, so a
# late block 1 would make the network look "behind schedule" and let the first miners mine a backlog at a collapsed difficulty (7 days late =
# ~1000 near-free blocks): a missed launch must be an explicit "cannot start, move LAUNCH_TIMESTAMP", never a silent discount.
LAUNCH_WINDOW       = 6 * 3600
# Integer that names the consensus RULES the code implements. Bump it whenever a change to the code (not to a constant) changes what
# is valid. It is part of the parameter hash (core/consensus_params.py), so nodes on different rule sets refuse each other instead
# of forking silently, and a Rust binary refuses a parameter file written for another rule set.
ADDRESS_VERSION     = 1          # address v1 (docs/29-address-v1.md): ART1 + SHA-256 of the ECDSA key and the rescue-key commitment.
                                 #     Part of the parameter hash, so nodes using the earlier 128-bit address refuse these at the handshake.
RULES_VERSION       = 12         # v12: InstantLock (ilock slashing evidence, docs/31-instant-lock.md). v11: fair mint (token_fair_*) and app_fee. v10: per-feature activation heights, ArtName prices and fee split, allowlist mints.
                                 # v9: vaults (vaults.py): multisig, time locks / vesting, HTLC.
                                 # v8: ArtNames (names.py) and name listings / auctions.
                                 # v7: ArtNFTs in fixed-price listings and auctions (market.py).
                                 # v6: public mint, batch mint, batch item transfer, token multisend (docs/21-assets.md section 5-6).
                                 # v5: feature-switch governance (docs/28-governance.md): shield / private staking switched on by vote,
                                 #     earliest block 210,000; native assets at block 105,000. v4: ChainLocks + equivocation slashing, separate shield / staking custody caps counting rewards,
                                 #     shield + private staking from SHIELD/SPOOL_ACTIVATION_HEIGHT (docs/27-chainlocks.md); ring = min(16, notes)
# Money that is MINTED (a block's coinbase, a validator `claim`) cannot be spent until COINBASE_MATURITY blocks later: a reorg removes
# such money for good, and every payment built on it would be void for the people who were paid. 100 blocks = the Bitcoin value (~16.7 h);
# the deepest reorg this chain accepts is MAX_REORG_DEPTH. 1 = spendable in the next block (regtest). Testnet uses a short value.
COINBASE_MATURITY   = 100
# Money that leaves a shield pool or a shielded staking pool (`shield_withdraw`, `spool_withdraw`: the "unshield" payout, relayer fee
# included) joins the recipient's balance only UNSHIELD_DELAY blocks later (~1h40m on mainnet). 1 = spendable in the next block (regtest).
# `unstake` has the same 10-block wait: VALIDATOR_UNBONDING.
UNSHIELD_DELAY      = 10
MAX_FUTURE_DRIFT    = 300         # block timestamps may be at most 5 min ahead of node time

# -- Block size & mempool ------------------------------------------------------
MAX_BLOCK_BYTES   = 1_000_000     # 1 MB
BLOCK_BASE_BYTES  = 4_096         # room kept for the header, the coinbase and the display data of a block (candidate packing)
MAX_MEMPOOL_SIZE  = 5_000         # tx count

# -- Transaction fees (int artoshi) --------------------------------------------
MIN_TX_FEE        = 1_000         # 0.00001 ART
FEE_PER_BYTE      = 10            # 0.0000001 ART per byte
MIN_TX_AMOUNT     = 10_000        # 0.0001 ART -- dust attack protection

# -- Validator phase -----------------------------------------------------------
VALIDATOR_PHASE_START = 1_000                # block height from which validators activate
VALIDATOR_SHARE       = 0.50                 # validator's share of the block reward (a weight, not a money amount)
VALIDATOR_BURN        = 10 * ARTOSHI         # validator registration burn: 10 ART
VALIDATOR_STAKE_MIN   = 1_024 * ARTOSHI      # era 0's minimum stake: 1,024 ART
VALIDATOR_NFT_MIN     = 1                    # (legacy, unused)
# Entry into the validator set (the SAME in every era -- it used to grow with
# each halving cycle): 10 NFTs are burned for good, 10 more are LOCKED while the
# validator runs (they give the boost) and are released when it exits.
VALIDATOR_NFT_BURN    = 10
VALIDATOR_NFT_LOCK    = 10
DELEGATOR_MIN_STAKE   = 1 * ARTOSHI          # smallest delegation: 1 ART
# One validator may hold at most this share of ALL bonded stake; beyond it no
# NEW stake is accepted (its rewards keep flowing). The cap only applies once
# there are at least STAKE_CAP_MIN_VALIDATORS validators (with fewer, 15% is
# arithmetically impossible: a lone validator always holds 100%).
STAKE_CAP_PCT            = 0.15
STAKE_CAP_MIN_VALIDATORS = 7
# Validator rewards are settled once per epoch from the on-chain attestations:
# a validator must have attested at least UPTIME_THRESHOLD of the epoch's blocks
# (116 of 144) to be paid; the shares of those below it go to the others.
EPOCH_BLOCKS          = 144                  # ~1 day
UPTIME_THRESHOLD      = 0.80
VALIDATOR_UNBONDING   = 10                   # unstake waiting period (blocks)
# A validator earns its share of block N's validator pool only if its signed
# attestation of block N is included in one of the next ATTEST_WINDOW blocks
# (see Blockchain.add_attestation and docs/12-validator-nodes.md).
ATTEST_WINDOW         = 3

# -- ChainLocks (v4, docs/27-chainlocks.md) ---------------------------------------------
# A block is LOCKED when validators holding MORE than 2/3 of the lock weight have attested it in blocks of the chain and it is at
# least CHAINLOCK_DEPTH blocks deep; a node never reorganises below its highest locked block, so a miner with more hash power than
# everyone else cannot rewrite a locked block, and a node that sees a valid branch carrying a lock follows it even if that branch
# has less work. Lock weight of a validator = (100 + nft_boost) x bonded stake (own + delegated, artoshi), capped so that no single
# validator counts for more than 30 % of the total (RULES_V17_HEIGHT; 1/3 before it, and with three validators): whichever one is
# offline, the others still hold more than 2/3. Locks only exist while at least CHAINLOCK_MIN_VALIDATORS validators are active:
# with fewer, the chain is plain proof of work (a lone or tiny validator set must not be able to steer the chain).
# 4, not 3: three validators must ALL sign (2/3 is not "more than 2/3"), so one of them offline stops
# every lock (testnet); with four, any three lock. 4, not 7: proof of work is cheapest to attack in the first months, and
# the project's own validators protect the chain from the start (said openly: whitepaper section 11.1) until others join.
CHAINLOCK_MIN_VALIDATORS = 4
# The depth lets proof of work settle an ordinary race (two miners finding a block at the same time) before anything is locked.
CHAINLOCK_DEPTH          = 6
# A validator that signs two different blocks at the same height (provable from the two signed attestations) is slashed by a
# `validator_slash` transaction: SLASH_BPS of its own stake is locked for ever (burned), the rest of its stake and its delegators' stake
# unbond as on an exit, its 10 locked NFTs are burned, its unclaimed rewards go to whoever submitted the evidence, and the address can
# never register again.
SLASH_BPS                = 1_000

# -- Finality ----------------------------------------------------------------------
# ONE finality rule: a fork whose common ancestor is deeper than MAX_REORG_DEPTH blocks below the tip is never
# accepted. 144 blocks = one epoch (EPOCH_BLOCKS) = ~1 day on mainnet (10 min blocks). The only checkpoint is the genesis
# block; release checkpoints (CheckpointManager.HARDCODED) may be added by maintainers for deep history. The old
# "dynamic" checkpoints (one per CHECKPOINT_INTERVAL blocks) never rejected anything - a checkpoint was only created for a
# block already in the chain - and were removed.
MAX_REORG_DEPTH       = 144       # finality depth: a fork older than this is never accepted
MAX_SIDE_BLOCKS       = 2048      # bounded cache of competing-branch blocks
MAX_RESYNC_BYTES      = 512 * 1024 ** 2   # most data Blockchain.resync() will download from one peer (Python objects take several times this in RAM)
MAX_SIDE_BLOCK_TXS    = 200_000   # ... and of the transactions in them (~120 MB), whichever limit is hit first
MAX_PENDING_PER_SENDER = 25        # chained unconfirmed transfers one address may queue
# Rejected action-transactions per sender per minute before the node stops
# dry-running them (a failed action costs the sender nothing but costs us CPU).
ACTION_FAIL_LIMIT     = 10

# -- Persistence -------------------------------------------------------------------
# The chainstate snapshot (UTXO + NFT + registry...) grows with every block, so
# writing it after EVERY block is O(state) per block. Blocks are appended one at
# a time (O(1)); the snapshot is only refreshed every N blocks and on clean
# shutdown. After a crash, the (< N) blocks after the last snapshot are replayed.
SNAPSHOT_INTERVAL     = 100

# -- Chain pruning -----------------------------------------------------------------
DEFAULT_PRUNE_BLOCKS  = 0         # 0 = no pruning (keep everything)

# -- Network ports -----------------------------------------------------------------
DEFAULT_PORT   = 5000
TESTNET_PORT   = 5001

# -- v1 scope decisions (docs/18-v1-decisions.md) ------------------------------------------------------
# Governance (gov_propose / gov_vote) is OFF in v1: transactions of those types are invalid. The code stays for a future
# version (vote weight by spendable balance lets one coin vote repeatedly; the quorum is a % of total supply; passed
# proposals change nothing). Tests that exercise the dormant feature switch it on explicitly.
GOVERNANCE_ENABLED    = True     # feature-switch governance (docs/28-governance.md) replaces the dormant v1 design
# Testnet genesis tag. The genesis block is otherwise identical on every network, so a restarted testnet would share
# the old testnet's chain id (genesis hash prefix + "test") and old transactions could replay. Bump this on every
# testnet reset (docs/19-testnet-restart.md); mainnet keeps the empty memo.
TESTNET_GENESIS_MEMO  = "ArtCoin testnet 4"
# The mainnet genesis coinbase carries this message (like the Times headline in Bitcoin's genesis). It is part of the genesis block, so it
# decides the genesis hash, the chain_id and every transaction hash: it can never change after launch. ASCII only (Python/Rust JSON parity).
MAINNET_GENESIS_MEMO  = 'US debt to the penny, 17/Dec/2026: $40,859,375,553,777.73. That is $119,547 for every person in America. World debt: $372 trillion. A dollar of 1913 buys 3 cents. Their money has no limit. ART has one: 21,000,000. The doors stay narrow. So we build differently: open to everyone, where value returns to those who create it. Work becomes art, art becomes value. Make a Difference. Happy Birthday, Artoshi.'


# -- Feature-switch governance (v5, docs/28-governance.md) --------------------------------------------------------------
# Governance can only switch on (and pause / resume deposits of) the shield pool and the private staking pools, or record a text
# proposal. Votes are weighted by bonded stake (min of the amount bonded at the proposal and at the end of voting); a passed feature
# proposal also needs GOV_SIGNAL_BPS of the next GOV_SIGNAL_WINDOW blocks to signal for it in their coinbase memo.
FEATURE_GOVERNANCE    = True       # shield / spool actions need governance activation (regtest: False = height rule only)
GOV_START_HEIGHT      = 1_000      # first block that may carry a proposal (= the validator phase)
GOV_DEPOSIT           = 100 * ARTOSHI   # burned by gov_propose; refunded (claimable) unless the proposal fails quorum or is vetoed
GOV_VOTING_PERIOD     = 4_032      # ~4 weeks
GOV_SIGNAL_WINDOW     = 2_016      # ~2 weeks of miner signalling after the vote
GOV_SIGNAL_BPS        = 7_500      # 75 % of the window's blocks must signal
GOV_ENACT_DELAY       = 4_320      # ~30 days from the end of voting to the switch (must exceed GOV_SIGNAL_WINDOW)
GOV_QUORUM_BPS        = 4_000      # 40 % of the eligible bonded stake must vote
GOV_MIN_VALIDATORS    = 21         # active validators needed when voting ends
GOV_COOLDOWN          = 26_280     # ~6 months before the same feature + action may be proposed again after a failure
GOV_MAX_OPEN          = 8          # proposals voting / signalling / scheduled at one time

# -- Native assets: tokens, NFT collections, marketplace, auctions, order book, AMM ----------------------------------
# (docs/21-assets.md). Everything is a signed on-chain action (core/actions.py) applied by the block state transition;
# there is no virtual machine and no user code. All money is integer artoshi, all token amounts are integers.
# Activation: block 105,000 on mainnet (set to a low height on testnet / regtest by their config classes).
ASSETS_ACTIVATION_HEIGHT = 52_500           # tokens, NFT collections, market, order book, pools, vaults (~1 year); not governed
ARTNAMES_ACTIVATION_HEIGHT = 3_282          # ArtNames (name_register ... and name listings / auctions)
ARTNFT_TRANSFER_HEIGHT   = 6_562            # ArtNFTs may be sent, listed or auctioned from here on: before it, the early
                                            # miners keep their ArtNFTs, which favours them as the first validators
# art_multisend is live from block 1 (pools pay their members with it)

# -- Native shield pool (docs/22-shield-pool.md) --------------------------------------------------------------------
# Fixed-denomination pool: `shield_deposit` locks one denomination of ART in custody and publishes a one-time public
# key; `shield_withdraw` pays it out to ANY address with a linkable ring signature over SHIELD_RING_SIZE deposits, so
# nobody can tell which deposit was spent. Live on every network from block 1 (raise this value for a coordinated
# upgrade of a chain that is already running: all nodes must agree on it).
# NOT live from block 1 on mainnet. Early on a pool holds few notes, so rings are tiny and the anonymity they give is close to none
# (a ring of 1 links a withdrawal to its deposit and weakens every later ring that uses that note as a decoy). ~1 year of blocks first.
SHIELD_ACTIVATION_HEIGHT = 210_000   # EARLIEST height; the pool also needs a passed governance proposal (FEATURE_GOVERNANCE)
# Custody caps (docs/25-post-quantum.md 3.3): each private product has its OWN cap, a share (basis points) of the supply that exists at
# the END of the current halving cycle. Two caps instead of one shared cap: the staking pools pay rewards and the shield pool does not, so
# a shared cap would be filled by staking and lock the shield pool out. 0 = no cap (regtest).
SHIELD_CAP_BPS           = 500                                  # unspent shield notes: at most 5 % (never more than 1.05 M ART)
SPOOL_CAP_BPS            = 500                                  # private staking pools, principal + streamed + still streaming rewards: at most 5 %
SHIELD_DENOMS_ART        = (1, 10, 100, 1_000, 10_000)          # whole ART per note
SHIELD_DENOMS            = tuple(d * ARTOSHI for d in SHIELD_DENOMS_ART)
SHIELD_RING_SIZE         = 16                                   # the ring of a withdrawal is min(SHIELD_RING_SIZE, notes ever deposited in that denomination):
                                                                # never chosen by the sender (a choice would fingerprint it), and a pool with few notes can always be left

# -- Shielded staking pools (docs/24-shielded-staking.md): every validator is also a pool of shielded stake ----------------------------
# A note is worth a fixed number of SHARES (the denominations below); 1 share = 1 ART when a pool is created, and the price of a share
# (artoshi) rises as the pool's rewards stream in over an epoch. `spool_deposit` buys notes at the current price (active at once),
# `spool_withdraw` pays them out to any address (no delay), `spool_transfer` hands a note to someone else inside the pool.
SPOOL_ACTIVATION_HEIGHT  = 210_000                              # EARLIEST height, switched on by governance like the shield pool
SPOOL_DENOMS             = (1, 10, 100, 1_000, 10_000)          # shares per note
SPOOL_INITIAL_PRICE      = 1_000_000                            # artoshi per share in a new pool (= 0.01 ART): the price only rises, so a small start keeps 1 share affordable for decades
# Creating a token / a collection / an item costs ONLY the ordinary transaction fee (paid to the miner, like any other
# transaction): nothing is burned. The three values are the amount such an action must carry, i.e. 0. State growth is
# bounded by the per-creator limits below instead of by a burn.
TOKEN_CREATE_FEE        = 0
COLLECTION_CREATE_FEE   = 0
ITEM_MINT_FEE           = 0
# Protocol fees on trades are paid in ART, always taken from the SELLER's proceeds, and go to the validator pool of the
# block (they are burned if no validator is active at that height).
MARKET_FEE_BPS          = 100                     # fixed-price listings and auctions: 1.00 %
ORDERBOOK_FEE_BPS       = 10                      # order book: 0.10 % of the quote value of every fill
AMM_FEE_BPS             = 30                      # constant-product pools: 0.30 %, stays in the pool (liquidity providers)
AMM_MINIMUM_LIQUIDITY   = 1_000                   # LP shares locked forever by the first deposit of every pool
# Fair mint (docs/21-assets.md section 2b): a token that anyone mints in fixed lots, like an inscription token.
ILOCK_ACTIVATION_HEIGHT     = 0           # InstantLock (rules v12, docs/31-instant-lock.md): ilocks + slashing evidence; locks need the ChainLock set
ILOCK_PROOF_MAX_SIGS        = 256         # most ilocks one "lock" proof may list
ILOCK_PROOF_HEIGHT          = 0           # rules v13: "ilock_attest" evidence must prove the lock FORMED (> 2/3 of the lock weight at
                                          # the promise's height); a promise that never became a lock binds nobody (docs/31 section 6)
ART_SEED_HEIGHT             = 0           # rules v14: a block's art (score, rarity, the NFT's pattern) is drawn from sha256(block hash), not
                                          # the block hash: mined hashes start with zeros, which skewed the rarity as the difficulty rose
EPOCH_LOW_HEIGHT            = 0           # rules v15: an epoch pays a delegation (and a staking pool's shares) for the LEAST that was bonded at any
                                          # moment of it, not for the smaller of its two ends: from this block on every unstake is remembered until the epoch ends
RULES_V16_HEIGHT            = 0           # rules v16: a private staking deposit becomes active at the next epoch settlement, at a price that
                                          # includes every reward the pool still has to stream; the ring leaves out the notes of a pool that was
                                          # emptied (shield and staking); a name left in an unsold listing past its grace period can be registered
RULES_V17_HEIGHT            = 0           # rules v17: with four or more validators no one counts for more than 30 % of the lock weight (1/3 before): at
                                          # exactly 1/3 the others hold exactly 2/3, not more, so one large validator offline stopped every lock
SPOOL_BUDGET_MAX            = 10          # rules v16: a staking deposit may carry up to 10x the price of its shares now (the rest comes back)
FAIR_MINT_ACTIVATION_HEIGHT = 52_500      # token_fair_* and app_fee: with the assets on mainnet (testnet / regtest lower)
FAIR_MAX_MINTS              = 10_000_000  # most lots one fair token may offer
FAIR_MAX_PER_TX             = 20          # most lots one token_fair_mint may take (the token may set fewer)
FAIR_MAX_PER_BLOCK          = 1_000       # most lots of one token all blocks' mints together may take (the token sets 1..this)
FAIR_MAX_CREATOR_BPS        = 5_000       # premine + pool reserve: at most 50 % of the token's total supply
FAIR_FEE_BPS                = 100         # 1 % of every paid mint goes to the validator pool, the rest to the creator / pool
# app_fee: an optional payment to the app (website, wallet, bot) that built the action, carried in the same transaction
APP_FEE_MAX                 = 1_000 * 100_000_000      # at most 1,000 ART per action
# Limits (state growth, DoS). Every limit is consensus: all nodes must agree.
MAX_BATCH_ITEMS             = 100                 # entries of one item_mint_batch / item_transfer_batch / token_multisend
MAX_BATCH_MEMO              = 32_768              # memo characters of those three batch actions (other actions: 4,096)
MAX_MINT_PER_TX             = 20                  # most items one public_mint may take (a collection may set fewer)
# ArtNames (rules v8, names.py): rented for 1..ARTNAME_MAX_YEARS years, the yearly price depends on the length
ARTNAME_MIN_LEN             = 3
ARTNAME_MAX_LEN             = 32
ARTNAME_YEAR_BLOCKS         = 52_560              # one year of 10-minute blocks (the same number on testnet)
ARTNAME_GRACE_BLOCKS        = 12_960              # 90 days after expiry: only a renewal is possible
ARTNAME_MAX_YEARS           = 10
ARTNAME_PRICE_3             = 10 * ARTOSHI        # per year, 3 characters
ARTNAME_PRICE_4             = 7 * ARTOSHI         # per year, 4 characters
ARTNAME_PRICE_5             = 5 * ARTOSHI         # per year, 5 characters
ARTNAME_PRICE_6             = 3 * ARTOSHI         # per year, 6 characters or more
# where an ArtName payment goes (rules v10): miners of the last NAME_FEE_WINDOW blocks by blocks found, the Community
# Grants address, the rest to the validator pool (also the miners' and grants' part when there are none)
NAME_FEE_MINERS_BPS         = 5_000
NAME_FEE_GRANTS_BPS         = 1_200
NAME_FEE_WINDOW             = 100
GRANTS_ADDRESS              = "ART1f3639e10bcbce059a12c46f6f56f1033d161319d56993af09805092215f4d50c1275d012"   # Community Grants address (consensus: a change needs a new release on every node)
MAX_ALLOWLIST_PROOF         = 24                  # sibling hashes in a public_mint allowlist proof (2^24 addresses)
# Vaults (rules v9, vaults.py)
MSIG_MAX_OWNERS             = 20
MSIG_MAX_PROPOSALS          = 50                  # open payment proposals per multisig
MAX_LOCK_BLOCKS             = 525_600             # a lock / HTLC ends at most ~10 years (of 10-minute blocks) ahead
MAX_VAULTS_PER_ADDRESS      = 200                 # multisigs, locks and HTLCs one address created and that are still open
MAX_TOKEN_DECIMALS          = 18
MAX_TOKEN_SUPPLY            = 10 ** 30            # smallest token units
MAX_COLLECTION_SUPPLY       = 100_000
MAX_ROYALTY_BPS             = 1_000               # 10 %
MAX_TOKENS_PER_CREATOR      = 20
MAX_COLLECTIONS_PER_CREATOR = 20
MAX_LISTINGS_PER_ADDRESS    = 200
MAX_ORDERS_PER_ADDRESS      = 50
MAX_FILLS_PER_ORDER         = 20                  # a taker order that would need more fills is rejected (split it)
MIN_FILL_QUOTE              = 1_000               # smallest ART value of one order book fill / minimum order value
MAX_PRICE                   = 10 ** 15            # artoshi per WHOLE token (10^decimals units)
MIN_AUCTION_BLOCKS          = 6
MAX_AUCTION_BLOCKS          = 20_160              # 140 days at 10-minute blocks
AUCTION_EXTENSION_BLOCKS    = 6                   # a bid in the last N blocks pushes the end out to N blocks from now
MAX_LISTING_BLOCKS          = 100_000             # a listing / order expiry may be at most this far ahead (0 = none)
NAME_MAX                    = 32
SYMBOL_MAX                  = 8
URI_MAX                     = 128
