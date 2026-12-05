"""Writes docs/poaw_vectors.json -- the reference test vectors for the integer PoAW score.

Any other implementation (the planned Rust core) must reproduce EVERY value bit for bit.
Usage: python3 tools/gen_poaw_vectors.py [out.json]"""
import hashlib, json, os, random, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from artcoin.core import poaw as P

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "poaw_vectors.json")


def build() -> dict:
    cells, pairs = P._CELLS, P._NEIGHBOUR_PAIRS
    rnd = random.Random(20260101)
    totals = []
    for _ in range(2000):
        s, e, b, h = (rnd.randrange(0, 10001) for _ in range(4))
        totals.append([s, e, b, h, P.total_q(s, e, b, h)])
    boundary = []
    for thr, name, boost in P.RARITY_TABLE_Q[:-1]:
        for era in range(0, 6):
            for t in (thr - era * P.ERA_BOOST_Q - 1, thr - era * P.ERA_BOOST_Q):
                if t >= 0:
                    boundary.append([t, era, *P.nft_rarity_q(t, era)])
    hashes = []
    for i in range(1000):
        h = hashlib.sha256(b"poaw-vector-%d" % i).hexdigest()
        hashes.append([h, *P.aesthetic_score_q(h)])
    return {
        "spec": "docs/15-consensus-math-spec.md. All scores are integers in ten-thousandths; "
                "round_div(num, den) = (2*num + den) // (2*den).",
        "scale": P.SCORE_SCALE, "grid_size": P.GRID_SIZE,
        "rarity_table_q": P.RARITY_TABLE_Q, "era_boost_q": P.ERA_BOOST_Q,
        # index = number of equal mirror pairs (0..256)
        "symmetry_by_hits": [P.round_div(k * P.SCORE_SCALE, cells) for k in range(2 * cells // 2 + 1)],
        # index = number of distinct values present (0..16)
        "entropy_by_distinct": [u * P.SCORE_SCALE // 16 for u in range(17)],
        # index = sum of all 256 cells (0..3840)
        "balance_by_sum": [P.round_div((15 * cells - abs(2 * S - 15 * cells)) * P.SCORE_SCALE, 15 * cells)
                           for S in range(15 * cells + 1)],
        # index = sum of the 480 neighbour differences (0..7200)
        "harmony_by_diffsum": [P.round_div((15 * pairs - D) * P.SCORE_SCALE, 15 * pairs)
                               for D in range(15 * pairs + 1)],
        "total_cases": totals,                # [sym, ent, bal, har, total]
        "rarity_boundary_cases": boundary,    # [total_q, era, rarity, boost]
        "hash_cases": hashes,                 # [hash, sym, ent, bal, har, total]
    }


if __name__ == "__main__":
    with open(OUT, "w") as f:
        json.dump(build(), f, separators=(",", ":"))
    print("wrote", OUT, os.path.getsize(OUT), "bytes")
