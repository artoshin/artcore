"""Re-measure the score distribution and print RARITY_TABLE_Q thresholds (ten-thousandths).
Usage: python3 tools/calibrate_rarity.py [samples]"""
import os, sys, hashlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from artcoin.core.poaw import aesthetic_score_q
N = int(sys.argv[1]) if len(sys.argv) > 1 else 200000
S = sorted(aesthetic_score_q(hashlib.sha256(os.urandom(16)).hexdigest())[4] for _ in range(N))
print(f"min {S[0]}  max {S[-1]}  mean {sum(S)/N/10000:.4f}   (ten-thousandths)")
for name, q in [("Uncommon",.50),("Rare",.80),("Epic",.94),("Legendary",.99),("Mythic",.999)]:
    print(f'    ({S[int(q*N)]}, "{name}", ...),   # top {100*(1-q):.1f}%')
