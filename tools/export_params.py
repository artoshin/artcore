"""Write the Python consensus constants as JSON for the Rust tools.

  python3 tools/export_params.py out.json [INITIAL_DIFFICULTY] [--profile mainnet|testnet|regtest]

--profile testnet applies artcoin.core.testnet.TestnetConfig first (what `cli.py node --testnet` runs under: 10 s blocks,
20-bit start difficulty, 10 ART validator stake, ...). A Rust node of a testnet MUST be given these, not the mainnet constants
(auditing a testnet database with mainnet constants is what produced a wrong finding once, see docs/16-rust-core.md).
"""
import sys, os, json, argparse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("ARTCOIN_NO_RUST", "1")

ap = argparse.ArgumentParser()
ap.add_argument("out"); ap.add_argument("initial_difficulty", nargs="?", type=int)
ap.add_argument("--profile", choices=["mainnet", "testnet", "regtest"], default="mainnet")
ap.add_argument("--governance", action="store_true", help="force GOVERNANCE_ENABLED=1 (tests of the dormant feature only)")
a = ap.parse_args()
if a.profile == "testnet":
    from artcoin.core.testnet import TestnetConfig
    TestnetConfig.apply()
elif a.profile == "regtest":
    from artcoin.core.regtest import RegtestConfig
    RegtestConfig.apply()
from artcoin.core import constants as C
shipped_governance = C.GOVERNANCE_ENABLED          # gen_golden_chain switches governance ON for the vectors; a real node must not
import gen_golden_chain as g
C.GOVERNANCE_ENABLED = True if a.governance else shipped_governance
from artcoin.core.consensus_params import export_dict
p = export_dict()
if a.initial_difficulty is not None:
    p["INITIAL_DIFFICULTY"] = a.initial_difficulty
json.dump(p, open(a.out, "w"), indent=1)
print(f"wrote {a.out} (profile {a.profile}, INITIAL_DIFFICULTY {p['INITIAL_DIFFICULTY']}, BLOCK_TIME {p['BLOCK_TIME']}, GOVERNANCE_ENABLED {p.get('GOVERNANCE_ENABLED')})")
