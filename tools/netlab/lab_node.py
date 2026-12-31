"""LAB ONLY: run `cli.py node` under the regtest constants (no real PoW, validator phase from block 5,
12-block epochs) so a validator scenario takes seconds instead of hours. Same code paths otherwise."""
import sys, os
sys.path.insert(0, os.getcwd())
from artcoin.core.regtest import RegtestConfig
from artcoin.core import testnet as T
T.TestnetConfig.apply = staticmethod(RegtestConfig.apply)       # `--testnet` now means regtest constants
from artcoin.validator import registry as _reg
_reg.MIN_ACTIVE_BLOCKS = 5          # lab: a new validator is active after 5 blocks instead of 100
import cli
sys.argv = ["cli.py"] + sys.argv[1:]
cli.main()
