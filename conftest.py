"""
Configuration shared across all pytest tests.

RegtestConfig/TestnetConfig.apply() mutate the `artcoin.core.constants`
module's attributes AT THE PROCESS LEVEL (needed so testnet overrides
actually propagate -- the Step 1 fix). But that means if one test file
changes the constants, another file's test running later in the same
pytest process would see "contaminated" (mutated) values -- exactly the
kind of test isolation Bitcoin Core's own test requirements insist on.
This autouse fixture fully restores the constants to a fresh, clean
module before/after every test, so the result is identical no matter
what order tests run in or how many times.
"""
import sys
import importlib
import pytest


@pytest.fixture(autouse=True)
def _isolate_constants_module():
    import artcoin.core.constants as constants_mod
    import artcoin.validator.registry as registry_mod
    original = dict(vars(constants_mod))
    import artcoin.governance.proposals as gov_mod
    import artcoin.core.blockchain as bc_mod_
    max_orphans = bc_mod_.MAX_ORPHANS
    gov_saved = gov_mod.PROPOSAL_COST
    min_active = registry_mod.MIN_ACTIVE_BLOCKS          # a module-level consensus constant that tests may patch
    # The mainnet default (26 bits of work for the first block) is meant for
    # real miners; unit tests mine for real, so give them a tiny difficulty.
    # Tests that want another value set it themselves.
    constants_mod.INITIAL_DIFFICULTY = 4
    # governance is ON (docs/28-governance.md); kept explicit so tests that switch it off are restored
    constants_mod.GOVERNANCE_ENABLED = True
    # the local mining pool is OFF by default (audit #12); the tests that exercise its bookkeeping need it on
    constants_mod.MINING_POOL_ENABLED = True
    # mainnet's LAUNCH_TIMESTAMP is in the future: tests mine block 1 "now". The tests of the rule itself set it explicitly.
    constants_mod.LAUNCH_TIMESTAMP = 0
    # most tests spend a coinbase right after mining it; the maturity rule has its own tests (they set this value themselves)
    constants_mod.COINBASE_MATURITY = 1
    yield
    registry_mod.MIN_ACTIVE_BLOCKS = min_active
    bc_mod_.MAX_ORPHANS = max_orphans
    gov_mod.PROPOSAL_COST = gov_saved
    # Restore EXACTLY as it was after the test (any mutation
    # RegtestConfig/TestnetConfig.apply() made never leaks into the next test).
    for k in list(vars(constants_mod).keys()):
        if k.startswith("__"):
            continue
        if k in original:
            setattr(constants_mod, k, original[k])
        else:
            delattr(constants_mod, k)
