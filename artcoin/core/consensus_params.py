"""The consensus parameters of this node as one dict (the JSON the Rust core is given) and their hash.

Two nodes whose parameters differ do not share a consensus: they would silently fork (a different LAUNCH_TIMESTAMP means a different
difficulty schedule, a different activation height a different rule set). `params_hash()` goes into the P2P handshake next to
`chain_id`, and a peer whose hash differs is refused with a clear message instead of being followed into a fork.
"""
import hashlib
import json
import sys

from . import constants as C

# Every uppercase constant in constants.py must be classified (test_consensus_params.py):
#   exported (consensus)  = a key of consensus_params(): sent to the Rust node and part of the hash;
#   LOCAL_ONLY            = node policy that may differ between nodes without forking (mempool, ports, caches, ...);
#   DERIVED               = a convenience form of something that IS exported (the *_BPS integers, the ART-denominated lists) or
#                           of the genesis block (which chain_id already covers).
LOCAL_ONLY = (
    "MAX_SIDE_BLOCKS", "MAX_ORPHANS", "BLOCK_BASE_BYTES", "DEFAULT_PORT", "DEFAULT_PRUNE_BLOCKS", "MAX_MEMPOOL_SIZE",
    "MAX_PENDING_PER_SENDER", "ACTION_FAIL_LIMIT", "MAX_RESYNC_BYTES", "MAX_SIDE_BLOCK_TXS", "MINING_POOL_ENABLED",
    "SNAPSHOT_INTERVAL", "TESTNET_PORT",
)
DERIVED = ("SHIELD_DENOMS", "SHIELD_DENOMS_ART", "SPOOL_DENOMS", "STAKE_CAP_PCT", "UPTIME_THRESHOLD", "VALIDATOR_SHARE", "TESTNET_GENESIS_MEMO", "MAINNET_GENESIS_MEMO",
           "GRANTS_ADDRESS")   # GRANTS_ADDRESS: exported as GRANTS_ADDR_0..5
# consensus constants that the Rust core has compiled in (it does not read them) but that must still be part of the hash
EXTRA_CONSENSUS = (
    "RULES_VERSION", "ADDRESS_VERSION", "COINBASE_MATURITY", "UNSHIELD_DELAY", "SPOOL_INITIAL_PRICE", "SPOOL_BUDGET_MAX", "ARTOSHI", "MAX_BLOCK_BYTES", "AMM_FEE_BPS", "AMM_MINIMUM_LIQUIDITY", "MARKET_FEE_BPS", "ORDERBOOK_FEE_BPS",
    "AUCTION_EXTENSION_BLOCKS", "MIN_AUCTION_BLOCKS", "MAX_AUCTION_BLOCKS", "COLLECTION_CREATE_FEE", "ITEM_MINT_FEE", "TOKEN_CREATE_FEE",
    "MAX_COLLECTIONS_PER_CREATOR", "MAX_COLLECTION_SUPPLY", "MAX_FILLS_PER_ORDER", "MAX_LISTINGS_PER_ADDRESS", "MAX_LISTING_BLOCKS",
    "MAX_ORDERS_PER_ADDRESS", "MAX_PRICE", "MAX_ROYALTY_BPS", "MAX_TOKENS_PER_CREATOR", "MAX_TOKEN_DECIMALS", "MAX_TOKEN_SUPPLY",
    "MIN_FILL_QUOTE", "NAME_MAX", "SYMBOL_MAX", "URI_MAX", "VALIDATOR_NFT_MIN", "SHIELD_RING_SIZE",
    "MAX_BATCH_ITEMS", "MAX_BATCH_MEMO", "MAX_MINT_PER_TX",
    "ARTNAME_MIN_LEN", "ARTNAME_MAX_LEN", "ARTNAME_YEAR_BLOCKS", "ARTNAME_GRACE_BLOCKS", "ARTNAME_MAX_YEARS",
    "ARTNAME_PRICE_3", "ARTNAME_PRICE_4", "ARTNAME_PRICE_5", "ARTNAME_PRICE_6",
    "NAME_FEE_MINERS_BPS", "NAME_FEE_GRANTS_BPS", "NAME_FEE_WINDOW", "MAX_ALLOWLIST_PROOF",
    "MSIG_MAX_OWNERS", "MSIG_MAX_PROPOSALS", "MAX_LOCK_BLOCKS", "MAX_VAULTS_PER_ADDRESS",
)


def grants_address_ints(addr: str) -> dict:
    """The Community Grants address as six integers (parameter files hold integers that fit 64 bits): the 72 hex digits
    after "ART1" in six parts of 12 digits; all zero = no grants address."""
    if not addr:
        return {f"GRANTS_ADDR_{i}": 0 for i in range(6)}
    h = addr[4:]
    if not (addr.startswith("ART1") and len(h) == 72 and all(c in "0123456789abcdef" for c in h)):
        raise ValueError("GRANTS_ADDRESS must be ART1 + 72 lower-case hex digits")
    return {f"GRANTS_ADDR_{i}": int(h[12 * i:12 * (i + 1)], 16) for i in range(6)}


def consensus_params() -> dict:
    from ..validator import registry as registry_mod
    from .fixed import to_sat, to_bps
    return {k: getattr(C, k) for k in (
        "BLOCK_REWARD", "HALVING_INTERVAL", "MAX_SUPPLY", "INITIAL_DIFFICULTY", "MIN_DIFFICULTY_BITS",
        "BLOCK_TIME", "ASERT_HALFLIFE", "STALL_THRESHOLD", "STALL_STEP", "MAX_FUTURE_DRIFT",
        "MIN_TX_FEE", "FEE_PER_BYTE", "MIN_TX_AMOUNT", "VALIDATOR_PHASE_START", "ATTEST_WINDOW")} | {
        "VALIDATOR_SHARE_BPS": int(round(C.VALIDATOR_SHARE * 10_000)),
        "VALIDATOR_BURN": C.VALIDATOR_BURN, "VALIDATOR_STAKE_MIN": C.VALIDATOR_STAKE_MIN,
        "VALIDATOR_NFT_BURN": C.VALIDATOR_NFT_BURN, "VALIDATOR_NFT_LOCK": C.VALIDATOR_NFT_LOCK,
        "DELEGATOR_MIN_STAKE": C.DELEGATOR_MIN_STAKE, "STAKE_CAP_BPS": int(round(C.STAKE_CAP_PCT * 10_000)),
        "STAKE_CAP_MIN_VALIDATORS": C.STAKE_CAP_MIN_VALIDATORS, "EPOCH_BLOCKS": C.EPOCH_BLOCKS,
        "UPTIME_BPS": int(round(C.UPTIME_THRESHOLD * 10_000)), "VALIDATOR_UNBONDING": C.VALIDATOR_UNBONDING,
        "MIN_ACTIVE_BLOCKS": registry_mod.MIN_ACTIVE_BLOCKS,
        "GOVERNANCE_ENABLED": int(C.GOVERNANCE_ENABLED), "FEATURE_GOVERNANCE": int(C.FEATURE_GOVERNANCE),
        "GOV_START_HEIGHT": C.GOV_START_HEIGHT, "GOV_DEPOSIT": C.GOV_DEPOSIT, "GOV_VOTING_PERIOD": C.GOV_VOTING_PERIOD,
        "GOV_SIGNAL_WINDOW": C.GOV_SIGNAL_WINDOW, "GOV_SIGNAL_BPS": C.GOV_SIGNAL_BPS, "GOV_ENACT_DELAY": C.GOV_ENACT_DELAY,
        "GOV_QUORUM_BPS": C.GOV_QUORUM_BPS, "GOV_MIN_VALIDATORS": C.GOV_MIN_VALIDATORS, "GOV_COOLDOWN": C.GOV_COOLDOWN,
        "GOV_MAX_OPEN": C.GOV_MAX_OPEN,
        "MAX_REORG_DEPTH": C.MAX_REORG_DEPTH, "MAX_SIDE_BLOCKS": C.MAX_SIDE_BLOCKS,
        "MAX_ORPHANS": sys.modules["artcoin.core.blockchain"].MAX_ORPHANS,
        "ASSETS_ACTIVATION_HEIGHT": C.ASSETS_ACTIVATION_HEIGHT,
        "ARTNAMES_ACTIVATION_HEIGHT": C.ARTNAMES_ACTIVATION_HEIGHT, "ARTNFT_TRANSFER_HEIGHT": C.ARTNFT_TRANSFER_HEIGHT,
        "FAIR_MINT_ACTIVATION_HEIGHT": C.FAIR_MINT_ACTIVATION_HEIGHT, "APP_FEE_ACTIVATION_HEIGHT": C.APP_FEE_ACTIVATION_HEIGHT, "ILOCK_ACTIVATION_HEIGHT": C.ILOCK_ACTIVATION_HEIGHT, "ILOCK_PROOF_HEIGHT": C.ILOCK_PROOF_HEIGHT, "ILOCK_PROOF_MAX_SIGS": C.ILOCK_PROOF_MAX_SIGS, "ART_SEED_HEIGHT": C.ART_SEED_HEIGHT, "EPOCH_LOW_HEIGHT": C.EPOCH_LOW_HEIGHT, "RULES_V16_HEIGHT": C.RULES_V16_HEIGHT, "RULES_V17_HEIGHT": C.RULES_V17_HEIGHT, "FAIR_MAX_MINTS": C.FAIR_MAX_MINTS,
        "FAIR_MAX_PER_TX": C.FAIR_MAX_PER_TX, "FAIR_MAX_PER_BLOCK": C.FAIR_MAX_PER_BLOCK,
        "FAIR_MAX_CREATOR_BPS": C.FAIR_MAX_CREATOR_BPS, "FAIR_FEE_BPS": C.FAIR_FEE_BPS, "APP_FEE_MAX": C.APP_FEE_MAX,
        **grants_address_ints(C.GRANTS_ADDRESS),
        "SHIELD_ACTIVATION_HEIGHT": C.SHIELD_ACTIVATION_HEIGHT, "SPOOL_ACTIVATION_HEIGHT": C.SPOOL_ACTIVATION_HEIGHT,
        "SHIELD_CAP_BPS": C.SHIELD_CAP_BPS, "SPOOL_CAP_BPS": C.SPOOL_CAP_BPS,
        "CHAINLOCK_MIN_VALIDATORS": C.CHAINLOCK_MIN_VALIDATORS, "CHAINLOCK_DEPTH": C.CHAINLOCK_DEPTH, "SLASH_BPS": C.SLASH_BPS,
        "LAUNCH_TIMESTAMP": C.LAUNCH_TIMESTAMP,
        "LAUNCH_WINDOW": C.LAUNCH_WINDOW} | {k: getattr(C, k) for k in EXTRA_CONSENSUS} | {
        # the note sizes of the shield pool (a tuple in constants.py), one integer each
        f"SHIELD_DENOM_ART_{i}": d for i, d in enumerate(C.SHIELD_DENOMS_ART)} | {
        f"SPOOL_DENOM_{i}": d for i, d in enumerate(C.SPOOL_DENOMS)}


def export_dict() -> dict:
    """consensus_params() as the JSON the Rust node reads: integers that do not fit 64 bits (MAX_TOKEN_SUPPLY) are written as decimal
    strings, because JSON readers turn them into floats."""
    return {k: (str(v) if isinstance(v, int) and abs(v) >= 2 ** 63 else v) for k, v in consensus_params().items()}



def canonical_text(params: dict) -> str:
    """The text that is hashed: the consensus keys, sorted, compact, integers only (the Rust node builds the same string)."""
    items = {k: int(v) for k, v in params.items() if k not in LOCAL_ONLY}      # (digits only: the Rust node builds the same text)
    return json.dumps(items, sort_keys=True, separators=(",", ":"))


def params_hash(params: dict = None) -> str:
    return hashlib.sha256(canonical_text(params or consensus_params()).encode()).hexdigest()[:16]
