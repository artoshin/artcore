import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["NODE_LAUNCHER"] = "_lab_node.py"; os.environ["ARTCOIN_BLOCK_RATE"] = "1000 per minute"
from netlab import *
import json
P = PROJECT
wipe(); stop_all()
for f in ("m.json","v.json","miner.log","attest.log","reg.log"):
    try: os.remove(f"{BASE}/{f}")
    except FileNotFoundError: pass
# three nodes, star around n1, none of them mines: the standalone miner is the only block producer
start(1, mine=False); time.sleep(2)
start(2, peers=["localhost:5101"], mine=False); start(3, peers=["localhost:5101"], mine=False); time.sleep(3)
NODES = "http://localhost:5101,http://localhost:5102,http://localhost:5103"
# a wallet that is both a miner and (later) a validator
run_tool(["artcoin/miner/standalone.py","--new","--wallet",f"{BASE}/m.json","--node",NODES], "miner")
t0=time.time()
while time.time()-t0 < 60 and (tip(1) or (0,))[0] < 40: time.sleep(1)
report("miner has produced blocks", [1,2,3])
# register the validator (burns NFTs, locks stake) -- through the failover list too
r = run_tool(["artcoin/validator/standalone.py","register","--wallet",f"{BASE}/m.json","--node",NODES,"--name","ValidatorOne"], "reg", stdin="y\n")
time.sleep(12); print(open(f"{BASE}/reg.log",errors='replace').read()[-400:].encode('ascii','replace').decode(), flush=True)
a = get(1, "/validators") or {}
print("validators on n1:", [(v.get('name'), v.get('address','')[:12]) for v in a.get('validators',[])], flush=True)
t0=time.time()
while time.time()-t0 < 150 and (tip(1) or (0,))[0] < 60: time.sleep(2)
report("past the activation delay", [1,2,3])
run_tool(["artcoin/validator/standalone.py","attest","--wallet",f"{BASE}/m.json","--node",NODES,"--interval","1"], "attest")
time.sleep(15); report("validator attesting", [1,2,3])
def attest_count(n):
    c = get(n, "/chain?size=300") or {}
    blocks = c.get("blocks") or c.get("chain") or []
    return sum(1 for b in blocks for t in b.get("transactions", []) if t.get("tx_type") == "attestation"), (blocks[-1]["index"] if blocks else 0)
print(f"attestations on chain (n2) before the crash: {attest_count(2)}", flush=True)
print("=========== CRASH node 1 (the node both miner and validator were configured with FIRST) ===========", flush=True)
kill(1)
before = tip(2)[0]; ab, _ = attest_count(2)
for i in range(6): time.sleep(5); report(f"node 1 DOWN (t={5*(i+1)}s)", [1,2,3])
after = tip(2)[0]; aa, _ = attest_count(2)
print(f"blocks produced while node 1 was down: {after-before}  | new attestations included while node 1 was down: {aa-ab}", flush=True)
print("miner log tail:", open(f"{BASE}/miner.log",errors='replace').read()[-300:].replace('\n',' | ').encode('ascii','replace').decode(), flush=True)
print("=========== CRASH node 2 as well (only node 3 left) ===========", flush=True)
kill(2); before = tip(3)[0]; ab, _ = attest_count(3)
for i in range(4): time.sleep(5); report(f"n1+n2 DOWN (t={5*(i+1)}s)", [1,2,3])
print(f"blocks produced with ONLY node 3 alive: {tip(3)[0]-before} | new attestations: {attest_count(3)[0]-ab}", flush=True)
print("=========== node 1 and 2 return (no --peer given) ===========", flush=True)
start(1, mine=False); start(2, mine=False); time.sleep(5)
for i in range(3): time.sleep(5); report(f"all back (t={5*(i+1)}s)", [1,2,3])
stop_all()
