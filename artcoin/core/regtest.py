"""ArtCoin -- Regtest mode (Step 5: testability)

Serves the same purpose as Bitcoin Core's `-regtest` mode: sets
difficulty=0 to actually skip the PoAW check, treating any hash as
immediately valid. This lets unit tests generate hundreds of blocks per
second deterministically, with no real mining -- the CI/test suite runs
fast and reliably (no flakiness from timing-dependent things like a real
mining test occasionally taking 1-2 extra seconds).

WARNING: use in test/CI environments only. RegtestConfig.apply() must
never be called on a real (mainnet/testnet) node -- it completely
disables the security checks.
"""

from . import constants as _c
from .units import ARTOSHI


class RegtestConfig:
    @staticmethod
    def apply():
        _c.INITIAL_DIFFICULTY    = 0        # actually disables the PoAW check (and ASERT/stall)
        _c.BLOCK_TIME            = 1          # 1 second (used only in calculations)
        # Instant mining stamps each block +1 s after its parent, so a few
        # hundred instant blocks run far ahead of the wall clock; the
        # production 5-minute bound would reject them.
        _c.MAX_FUTURE_DRIFT      = 10 * 365 * 86_400
        _c.BLOCK_REWARD          = 50 * ARTOSHI
        # leaving mainnet's 210,000 here would mean mining an
        # enormous number of blocks just to observe a halving/NFT-interval
        # change (matters when running an interactive regtest node --
        # a one-off unit test that needs a specific value overrides it
        # directly anyway, so this doesn't affect those).
        _c.HALVING_INTERVAL      = 200
        _c.VALIDATOR_PHASE_START = 5
        _c.VALIDATOR_STAKE_MIN   = 10 * ARTOSHI
        _c.VALIDATOR_UNBONDING   = 5
        _c.EPOCH_BLOCKS          = 12       # short epochs so tests settle quickly
        _c.MAX_MEMPOOL_SIZE      = 5_000
        _c.COINBASE_MATURITY     = 1       # regtest: coinbase spendable in the very next block
        _c.UNSHIELD_DELAY        = 1       # regtest: an unshield payout is spendable in the very next block
        _c.SPOOL_ACTIVATION_HEIGHT = 1
        _c.LAUNCH_TIMESTAMP      = 0       # no launch-time floor on this network
        _c.ASSETS_ACTIVATION_HEIGHT = 1     # native assets are live from the first block
        _c.ARTNAMES_ACTIVATION_HEIGHT = 1
        _c.ARTNFT_TRANSFER_HEIGHT = 1
        _c.ILOCK_ACTIVATION_HEIGHT = 1
        _c.ILOCK_PROOF_HEIGHT = 1
        _c.ART_SEED_HEIGHT = 1
        _c.EPOCH_LOW_HEIGHT = 1
        _c.RULES_V16_HEIGHT = 1
        _c.RULES_V17_HEIGHT = 1
        _c.FAIR_MINT_ACTIVATION_HEIGHT = 1
        _c.APP_FEE_ACTIVATION_HEIGHT = 1
        _c.SHIELD_ACTIVATION_HEIGHT = 1
        _c.SHIELD_CAP_BPS        = 0       # no custody caps (tests that exercise them set them themselves)
        _c.SPOOL_CAP_BPS         = 0
        _c.FEATURE_GOVERNANCE    = False   # shield / staking pools follow the height rule only (governance tests switch it on)
        _c.GOV_START_HEIGHT      = 5       # = VALIDATOR_PHASE_START
        _c.GOV_VOTING_PERIOD     = 10
        _c.GOV_SIGNAL_WINDOW     = 4
        _c.GOV_ENACT_DELAY       = 6
        _c.GOV_MIN_VALIDATORS    = 1
        _c.GOV_COOLDOWN          = 20


def mine_instant(blockchain, miner_address: str, nonce: int = 0):
    """
    "Instant mining" for regtest mode -- with difficulty=0, any nonce is
    valid, so no real hashrate loop (nonce increment) is needed. When
    mining many blocks per second in a row, the timestamp is forced ahead
    of the previous block's by +1 second so it never collides with the
    MTP (median-time-past) timestamp rule.
    """
    cand = blockchain.create_candidate(miner_address)
    cand.timestamp = max(cand.timestamp, blockchain.last_block.timestamp + 1)
    cand.nonce = nonce
    cand.hash  = cand.compute_hash()
    return cand


def attest_tip(blockchain, *validator_wallets) -> int:
    """Test/regtest helper: every given validator wallet signs the blocks it can
    still be paid for and hands the attestations to the node. Returns how many
    were accepted."""
    n = 0
    for w in validator_wallets:
        for item in blockchain.attest_todo(w.address):
            tx = w.create_attestation(blockchain.chain_id, item["height"], item["hash"])
            ok, _ = blockchain.add_attestation(tx)
            n += 1 if ok else 0
    return n


def mine_attested(blockchain, miner_address: str, *validator_wallets, nonce: int = 0):
    """mine_instant() after the given validators attested the recent blocks."""
    attest_tip(blockchain, *validator_wallets)
    return mine_instant(blockchain, miner_address, nonce)


def do_action(blockchain, miner_address: str, tx, *validator_wallets):
    """Test/regtest helper: submit a signed action transaction, mine it into a
    block and return (ok, message). The message is the mempool error if the
    transaction itself was refused."""
    ok, msg = blockchain.add_transaction(tx)
    if not ok:
        return False, msg
    return blockchain.submit_block(mine_attested(blockchain, miner_address, *validator_wallets))
