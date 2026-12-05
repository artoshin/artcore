import sys, os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from netlab import *
mine1 = (sys.argv[1] == "mine")
wipe(); stop_all()
start(1, mine=True); time.sleep(10); report("n1 alone, own chain", [1]); kill(1)         # n1 builds a private fork
start(2, mine=True); start(3, peers=["localhost:5102"], mine=True); time.sleep(35); report("network n2+n3", [2,3])
print(f"--- n1 (own private fork) joins, mining={'ON' if mine1 else 'off'} ---", flush=True)
start(1, peers=["localhost:5102"], mine=mine1)
for i in range(9): time.sleep(5); report(f"n1 joins (t={5*(i+1)}s)", [1,2,3])
stop_all()
