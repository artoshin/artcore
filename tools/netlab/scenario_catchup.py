import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from netlab import *
wipe(); stop_all()
start(2, mine=True); start(3, peers=["localhost:5102"], mine=True); time.sleep(40)
report("network built a chain (n2,n3)", [2,3])
print("--- A: brand-new node 1 (empty DB, NOT mining) joins ---", flush=True)
start(1, peers=["localhost:5102"], mine=False)
for i in range(8): time.sleep(5); report(f"A: n1 catching up (t={5*(i+1)}s)", [1,2,3])
stop_all()
