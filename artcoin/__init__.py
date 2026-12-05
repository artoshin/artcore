import sys as _sys

# Consensus rules use `assert`; `python -O` would silently delete them and let the node accept invalid blocks.
if not __debug__:
    raise RuntimeError("ArtCoin must not run with python -O / PYTHONOPTIMIZE: consensus checks would be removed")

from .core.blockchain import Blockchain
from .wallet.wallet import Wallet
from .miner.miner import ArtMiner
