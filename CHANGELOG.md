# Changelog

Versions are numbered v1.0, v1.01, v1.02, ... Every release lists what changed and whether it changes consensus.

## v1.01

Consensus parameters change (new `CHAINLOCK_DEPTH`, so the parameter hash changes): upgrade every node, seeds included, at the
same time. Block validity, the state hash and both chain ids are unchanged, so existing chains continue without a restart.

- **ChainLocks (fork choice).** Fixes a permanent split seen on the public testnet: a validator holding 99 % of the lock weight
  locked its own node's block during an ordinary mining race, and that node refused the heavier chain from then on.
  - No validator counts for more than 1/3 of the lock weight; a lock needs more than 2/3, so at least three validators.
  - Only attestations included in blocks count, and only for blocks at least 6 blocks below the tip (`CHAINLOCK_DEPTH`).
  - A valid competing branch that carries a lock is followed even if it has less work, so split halves re-join.
  - `GET /chainlock` also reports `depth`. Details: `docs/27-chainlocks.md` section 9.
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
