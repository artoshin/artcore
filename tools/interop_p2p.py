"""Interop: the Rust node (artcoin-rs-node) and the Python node talk over REAL localhost TCP.

  A. Python node (regtest, N mined blocks) is dialled by an EMPTY Rust node: the Rust node syncs every block
     (handshake, getblocks/inv/getdata, block validation) and must end on the same tip AND state_hash.
  B. Live relay: the Rust node stays connected, Python mines more blocks and broadcasts them (unsolicited `block`).
  C. Rust serves: a fresh Python node dials the Rust node (which loads its persisted DB) and syncs from it:
     Python must accept every block as the Rust node serialises it, ending on the same tip / state_hash.
usage: python3 tools/interop_p2p.py [path/to/artcoin-rs-node]"""
import sys, os, json, time, socket, subprocess, tempfile, contextlib
os.environ["ARTCOIN_NO_RUST"] = "1"
ASSETS = "--assets" in sys.argv          # real PoW chain exercising every native asset action (docs/golden_chain_assets.json)
GOLDEN = "--golden" in sys.argv or ASSETS   # real PoW chain with transfers, NFTs, validators, attestations (docs/golden_chain_a.json)
sys.argv = [a for a in sys.argv if a not in ("--golden", "--assets")]
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core import constants as C
if ASSETS:                                # the constants gen_asset_golden.build() runs under
    C.INITIAL_DIFFICULTY = 4; C.MAX_FUTURE_DRIFT = 10 ** 9; C.LAUNCH_TIMESTAMP = 0; C.COINBASE_MATURITY = 1; C.ASSETS_ACTIVATION_HEIGHT = 6; C.MIN_AUCTION_BLOCKS = 6
    C.ARTNAMES_ACTIVATION_HEIGHT = 5; C.ARTNFT_TRANSFER_HEIGHT = 5
    from gen_asset_golden import wallet as _golden_wallet
    C.GRANTS_ADDRESS = _golden_wallet("dave").address
elif GOLDEN:                                # the constants gen_golden_chain.main() runs under
    from artcoin.validator import registry as registry_mod
    from artcoin.governance import proposals as gov_mod
    C.GOVERNANCE_ENABLED = True
    C.INITIAL_DIFFICULTY = 4; C.MAX_FUTURE_DRIFT = 10 ** 9; C.LAUNCH_TIMESTAMP = 1_699_999_000; C.COINBASE_MATURITY = 1; C.VALIDATOR_PHASE_START = 10
    C.VALIDATOR_STAKE_MIN = 100 * 10 ** 8; C.STAKE_CAP_PCT = 0.5; C.STAKE_CAP_MIN_VALIDATORS = 3
    C.EPOCH_BLOCKS = 12; C.VALIDATOR_UNBONDING = 8
    C.ARTNAMES_ACTIVATION_HEIGHT = 1; C.ARTNFT_TRANSFER_HEIGHT = 1
    registry_mod.MIN_ACTIVE_BLOCKS = 10
    # v5 governance, exactly as gen_golden_chain.main() sets it (the old v1 VOTING_PERIOD no longer exists)
    C.FEATURE_GOVERNANCE = True; C.GOV_START_HEIGHT = 10; C.GOV_VOTING_PERIOD = 24; C.GOV_SIGNAL_WINDOW = 8
    C.GOV_ENACT_DELAY = 12; C.GOV_MIN_VALIDATORS = 2; C.GOV_COOLDOWN = 40; C.GOV_MAX_OPEN = 4
    C.SHIELD_ACTIVATION_HEIGHT = 60; C.SPOOL_ACTIVATION_HEIGHT = 60
else:
    RegtestConfig.apply()
if GOLDEN:                                 # the committed golden chains predate rules v14 (their art is the block hash)
    C.ART_SEED_HEIGHT = 10 ** 18
from artcoin.core.blockchain import Blockchain
from artcoin.core.state_hash import state_hash
from artcoin.network.p2p import P2PNetwork
from artcoin.network import p2p as P
from artcoin.wallet.wallet import Wallet
from artcoin.core.models import Block
import gen_golden_chain as G

BIN = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "artcoin-rs/target/release/artcoin-rs-node")
P.MAINTAIN_SECS = 0.5
GOLD = json.load(open(os.path.join(ROOT, "docs", "golden_chain_assets.json" if ASSETS else "golden_chain_a.json"))) if GOLDEN else None
N0, N1 = (len(GOLD["blocks"]), 0) if GOLDEN else (40, 6)
tmp = tempfile.mkdtemp(prefix="interop_")
params = os.path.join(tmp, "params.json"); from artcoin.core.consensus_params import export_dict; json.dump(export_dict(), open(params, "w"))


def free_port():
    with contextlib.closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def wait(pred, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred(): return True
        time.sleep(0.05)
    return pred()


class PyNode:
    def __init__(self, port=None):
        self.bc = Blockchain(testnet=True); self.port = port or free_port(); self.w = Wallet("interop")
        self.net = P2PNetwork("127.0.0.1", self.port, chain_ref=[self.bc], testnet=True)
        self.net.start_server()
    def load_golden(self):
        for d in GOLD["blocks"]:
            ok, msg = self.bc.submit_block(Block.from_dict(d["block"])); assert ok, msg
        assert state_hash(self.bc) == GOLD["final_state_hash"]
    def mine(self, n, broadcast=False):
        for _ in range(n):
            b = mine_instant(self.bc, self.w.address); ok, msg = self.bc.submit_block(b); assert ok, msg
            if broadcast: self.net.broadcast("block", {"block": b.to_dict()})
    def stop(self): self.net.stop_server()


def rust(args, **kw):
    return subprocess.Popen([BIN, "--params", params] + args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)


def result(proc, timeout=60):
    out, err = proc.communicate(timeout=timeout)
    line = [l for l in out.splitlines() if l.startswith("{")][-1]
    return json.loads(line), proc.returncode, err


fails = []
def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else "")); 
    if not cond: fails.append(name)

# ── A + B ───────────────────────────────────────────────────────────────────────────────────────────────────────
db = os.path.join(tmp, "rust.db")
py = PyNode()
if GOLDEN: py.load_golden()
else: py.mine(N0)
r = rust(["--db", db, "--testnet", "--peer", f"127.0.0.1:{py.port}", "--exit-at-height", str(N0 + N1), "--timeout", "60"])
check("A: Python node has the blocks", py.bc.height == N0)
# wait until the Rust node has synced the first N0 blocks, then relay live
check("A: link is up", wait(lambda: any(i["handshaked"] if "handshaked" in i else i["connected"] for i in py.net.get_peer_info())))
time.sleep(3)
if N1: py.mine(N1, broadcast=True)                                    # B: live relay, one block at a time
res, rc, err = result(r)
check("A+B: Rust node reached the Python height", res["height"] == py.bc.height, f"{res} py={py.bc.height} {err[-300:]}")
check("A+B: same tip hash", res["tip"] == py.bc.last_block.hash)
check("A+B: same state_hash", res["state_hash"] == state_hash(py.bc), f"{res['state_hash'][:16]} vs {state_hash(py.bc)[:16]}")
tip, sh, height = py.bc.last_block.hash, state_hash(py.bc), py.bc.height
py.stop()

# ── C: Rust serves a fresh Python node (the Rust node reloads the database written above) ────────────────────────
rport = free_port()
rs = rust(["--db", db, "--testnet", "--listen", f"127.0.0.1:{rport}", "--timeout", "40"])
first = rs.stdout.readline()
check("C: Rust node listens", first.startswith("LISTENING"), first)
py2 = PyNode()
py2.net.connect("127.0.0.1", rport)
ok = wait(lambda: py2.bc.height == height, 30)
check("C: Python synced everything from the Rust node", ok, f"python height {py2.bc.height}/{height}")
check("C: same tip hash", py2.bc.last_block.hash == tip)
check("C: same state_hash", state_hash(py2.bc) == sh)
py2.stop(); rs.kill()
# ── D: transaction relay + the Rust node MINES a block that contains it (Python verifies and adopts it) ────────────
if not GOLDEN:
    py3 = PyNode(); py3.mine(12)
    miner_addr = Wallet("rustminer").address; payee = Wallet("payee").address
    db3 = os.path.join(tmp, "rust3.db")
    r3 = rust(["--db", db3, "--testnet", "--peer", f"127.0.0.1:{py3.port}", "--mine", miner_addr, "--mine-only-with-tx",
               "--exit-at-height", "13", "--timeout", "60"])
    check("D: link is up", wait(lambda: any(i.get("handshaked", i.get("connected")) for i in py3.net.get_peer_info())))
    time.sleep(3)                                              # let the Rust node finish syncing the 12 blocks
    tx = G.transfer(py3.w, payee, 10 ** 8, 5000, py3.bc.next_nonce(py3.w.address), int(time.time()), py3.bc.chain_id, "", "transfer")
    ok, msg = py3.bc.add_transaction(tx)
    check("D: Python accepts its own transaction", ok, msg)
    py3.net.broadcast("tx", {"tx": tx.to_dict()})
    res3, rc3, err3 = result(r3)
    check("D: Rust mined a block on top of the Python chain", res3["height"] == 13, f"{res3} {err3[-300:]}")
    check("D: Python adopted the Rust-mined block", wait(lambda: py3.bc.height == 13, 15), f"python height {py3.bc.height}")
    blk = py3.bc.chain[-1] if py3.bc.height == 13 else None
    check("D: the block pays the Rust miner and carries the relayed transaction",
          blk is not None and blk.miner == miner_addr and any(t.tx_hash() == tx.tx_hash() for t in blk.transactions))
    check("D: the payee got the money (Python state)", py3.bc.get_balance(payee) == 10 ** 8)
    check("D: same tip and state_hash", blk is not None and res3["tip"] == blk.hash and res3["state_hash"] == state_hash(py3.bc))
    py3.stop()

# ── E: peer discovery, redial and persistence (the Rust node is given ONE seed) ──────────────────────────────────────
if not GOLDEN:
    pa, pb = PyNode(), PyNode()
    pa.net.known_peers.add(f"127.0.0.1:{pb.port}")             # only A has ever heard of B
    peers_file = os.path.join(tmp, "peers.json")
    # the Rust node's identity is fixed in advance (same JSON file the Python node uses): its node id = hash of the key (protocol v3)
    import json as _json
    from artcoin.network.auth import NodeIdentity
    _ident = NodeIdentity(bytes([0x5a]) * 32)
    _idfile = os.path.join(tmp, "rust4.nodekey")
    _json.dump({"secret": (bytes([0x5a]) * 32).hex(), "pubkey": _ident.pubkey, "node_id": _ident.node_id}, open(_idfile, "w"))
    r4 = rust(["--db", os.path.join(tmp, "rust4.db"), "--testnet", "--seed", f"127.0.0.1:{pa.port}", "--peers-file", peers_file,
               "--maintain-secs", "1", "--target-outbound", "4", "--timeout", "60", "--identity", _idfile])
    # the Rust node specifically (Python's A dials B on its own, so "has a peer" would prove nothing)
    linked = lambda n: any(i["handshaked"] and i["node_id"] == _ident.node_id for i in n.net.get_peer_info())
    check("E: Rust dials its seed", wait(lambda: linked(pa), 20))
    check("E: Rust learns B from A (getpeers) and dials it", wait(lambda: linked(pb), 20))
    def known_in_file():
        try: return f"127.0.0.1:{pb.port}" in json.load(open(peers_file))["known"]
        except Exception: return False
    check("E: the learned address is saved to the peers file", wait(known_in_file, 10))
    port_a = pa.port; pa.stop()                                # the seed goes away ...
    pa2 = PyNode(port=port_a)                                  # ... and comes back on the same address
    check("E: Rust redials the seed after it restarted", wait(lambda: linked(pa2), 40))
    r4.kill(); pa2.stop(); pb.stop()

print("\nINTEROP: " + ("ALL PASSED" if not fails else f"FAILED {fails}"), flush=True)   # one write: P2P log lines interleave
sys.exit(1 if fails else 0)
