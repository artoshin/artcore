"""NOTE: a testnet database must be audited under the TESTNET profile (`from artcoin.core.testnet import TestnetConfig; TestnetConfig.apply()`)
and the genesis tag it was written with; mainnet constants make a valid testnet chain look invalid (a mistake made once, see docs/16).

Audit a Python-node database through the CURRENT Python rules, accepting each block's own difficulty.
usage: python3 tools/audit_db.py chain.db out.json [INITIAL_DIFFICULTY=26] [check_every=1000]
Counterpart: artcoin-rs/store/examples/audit_db.rs (same checkpoints, same stop at the first rejected block)."""
import sys, os, json, time, sqlite3
os.environ["ARTCOIN_NO_RUST"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from artcoin.core import constants as C
C.INITIAL_DIFFICULTY = int(sys.argv[3]) if len(sys.argv) > 3 else C.INITIAL_DIFFICULTY
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block
from artcoin.core.state_hash import state_hash
every = int(sys.argv[4]) if len(sys.argv) > 4 else 1000
db = sqlite3.connect(sys.argv[1]); bc = Blockchain(testnet=True)
out = {"checkpoints": {}, "failure": None}; t0 = time.time()
for h, (d,) in enumerate(db.execute("select data from blocks where height>0 order by height"), start=1):
    b = Block.from_dict(json.loads(d))
    bc.required_difficulty = (lambda ts, dd=b.difficulty: dd)
    ok, msg = bc.submit_block(b)
    if not ok:
        out["failure"] = {"height": h, "message": msg}; break
    if h % every == 0: out["checkpoints"][str(h)] = state_hash(bc)
out["checkpoints"][str(bc.height)] = state_hash(bc); out["height"] = bc.height; out["tip"] = bc.chain[-1].hash
out["seconds"] = round(time.time() - t0, 1); json.dump(out, open(sys.argv[2], "w"), indent=1)
print("python:", bc.height, out["failure"])
