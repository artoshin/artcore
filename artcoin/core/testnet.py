"""ArtCoin — Testnet configuration

BLOCK_REWARD/VALIDATOR_STAKE_MIN are now expressed in int artoshi
(ARTOSHI scale), matching the mainnet integer-only convention.

#2 (important): apply() mutates *attributes on the constants module
object* (`_c.BLOCK_REWARD = ...`). This only works because every consumer
(blockchain.py, validator/registry.py) now reads constants as `C.NAME` at
call time instead of doing `from .constants import NAME` at import time.
A bare-name import freezes the value the moment the importing module is
first loaded -- since `cli.py` imports `artcoin` (which imports
`core.blockchain`) *before* calling TestnetConfig.apply(), a bare-name
import would have silently kept every mainnet constant even in --testnet
mode. This was a real bug in the original code and is fixed as part of the
determinism work.
"""

from . import constants as _c
from .units import ARTOSHI


class TestnetConfig:
    """
    Configures testnet so mining is fast and rewards/thresholds are low.
    apply() is called once -- it directly mutates the module-level constants.
    """

    @staticmethod
    def apply():
        # Scaled-down copy of the mainnet difficulty rules (A6): every time
        # constant is mainnet / 20, so the real mainnet dynamics (ASERT drift
        # correction, stall rule after a 99% hashrate loss, ...) can be
        # exercised in minutes instead of days.
        #                            mainnet   testnet
        _c.BLOCK_TIME            = 30        #   600 s     30 s   (10 s until testnet 3: 8,640 blocks a day outgrew a 1 GB server)
        _c.ASERT_HALFLIFE        = 2_160     # 43200 s     36 min
        _c.STALL_THRESHOLD       = 360       #  7200 s      6 min
        _c.STALL_STEP            = 90        #  1800 s     90 s
        _c.MAX_FUTURE_DRIFT      = 15        #   300 s     15 s
        _c.INITIAL_DIFFICULTY    = 25        #  30 bits    25 bits (~1 core: 10-30 s/block)
        # (tokenomics parity) BLOCK_REWARD / HALVING_INTERVAL /
        # VALIDATOR_PHASE_START are NO LONGER overridden here — testnet now
        # uses the exact same values as constants.py (mainnet):
        #   BLOCK_REWARD = 50 ART, HALVING_INTERVAL = 210,000 blocks,
        #   VALIDATOR_PHASE_START = 1,000 blocks, VALIDATOR_SHARE = 0.50.
        # Previously this set BLOCK_REWARD=100 ART with HALVING_INTERVAL=
        # 50,000 — double the mainnet reward on a much shorter halving
        # schedule, so testnet minted its entire 21M-ART MAX_SUPPLY by
        # block 210,000 (100 ART x 210,000 = 21,000,000) and every block
        # after that was rejected as a supply-cap violation. Testnet must
        # mirror mainnet's tokenomics exactly, so these three lines are
        # simply removed; only non-consensus, testnet-convenience settings
        # (difficulty, block time, min stake, mempool size)
        # stay overridden below.
        _c.VALIDATOR_STAKE_MIN   = 10 * ARTOSHI        # Low stake, int artoshi
        # VALIDATOR_UNBONDING is NOT overridden: testnet uses the mainnet value (10 blocks); UNSHIELD_DELAY likewise (10 blocks)
        _c.MAX_MEMPOOL_SIZE      = 500
        _c.COINBASE_MATURITY     = 5       # testnet: blocks come every 30 s, so 5 blocks = 2.5 minutes
        _c.SPOOL_ACTIVATION_HEIGHT = 1000
        # set ARTCOIN_LAUNCH_TIMESTAMP (UTC seconds, the moment this testnet starts) on every node: block 1 may not be older
        import os as _os
        _c.LAUNCH_TIMESTAMP      = int(_os.environ.get("ARTCOIN_LAUNCH_TIMESTAMP", "0"))
        # Native assets go live shortly after the validator phase so they can be exercised early (mainnet: block 105,000)
        _c.ASSETS_ACTIVATION_HEIGHT = 1_100      # (mainnet 52,500)
        _c.ARTNAMES_ACTIVATION_HEIGHT = 330      # (mainnet 3,282)
        _c.ARTNFT_TRANSFER_HEIGHT = 660          # (mainnet 6,562)
        # InstantLock, its slashing proof and the art seed: from the genesis, like mainnet (testnet 3 switched them on later)
        # rules v15 on the running testnet 4: every node must run this release BEFORE this block (mainnet: from the genesis)
        _c.EPOCH_LOW_HEIGHT = 5_000
        _c.RULES_V16_HEIGHT = 8_000                  # rules v16 on testnet 4 (mainnet: from the genesis)
        _c.RULES_V17_HEIGHT = 8_000                  # rules v17, the same block
        _c.FAIR_MINT_ACTIVATION_HEIGHT = 1_100   # fair mint + app_fee, with the assets (mainnet 52,500)
        # testnet Community Grants address (the testnet operator's third wallet)
        _c.GRANTS_ADDRESS = "ART121fe1a36241f6308331ac8d621c924adad74343e503b3842411871d2f5a3b8fb300245c2"
        _c.SHIELD_ACTIVATION_HEIGHT = 1000    # earliest height (mainnet: 210,000); the pool is switched on by a governance vote
        _c.CHAINLOCK_MIN_VALIDATORS = 3      # testnet: locks with 3+ validators (mainnet: 4)
        # v5 governance, short periods so a whole proposal (vote -> signal -> switch) runs in minutes (mainnet values in brackets)
        _c.GOV_VOTING_PERIOD     = 50       # (4,032)
        _c.GOV_SIGNAL_WINDOW     = 20       # (2,016)
        _c.GOV_ENACT_DELAY       = 30       # (4,320)
        _c.GOV_MIN_VALIDATORS    = 3        # (21)
        _c.GOV_COOLDOWN          = 100      # (26,280)
        _c.MAX_AUCTION_BLOCKS    = 20_160
        print("  [TESTNET] Config applied (tokenomics = same as mainnet)")
