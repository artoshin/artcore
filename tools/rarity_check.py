#!/usr/bin/env python3
"""The rarity of every ArtNFT a live chain ever mined: recomputed from the block hashes, and compared with the odds.

    python tools/rarity_check.py --node http://localhost:5001        (read only)

Merged and burned NFTs count as what they were when their block was found. For the first halving era: one ArtNFT per block."""
import argparse, json, math, os, sys, urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from artcoin.core.poaw import aesthetic_score_q, art_seed, nft_rarity_q  # noqa: E402

ODDS = {"Common": .5, "Uncommon": .3, "Rare": .14, "Epic": .05, "Legendary": .009, "Mythic": .001}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", default="http://localhost:5001")
    a = p.parse_args(argv)
    seen, wrong, offset, tip = {}, [], 0, None
    while True:
        with urllib.request.urlopen(f"{a.node.rstrip('/')}/chain?size=100&offset={offset}", timeout=60) as r:
            blocks = json.load(r)["blocks"]
        tip = tip or (blocks[-1]["index"] if blocks else 0)
        for b in blocks:
            n = b.get("nft")
            if not n or b["index"] in seen or b["index"] == 0:
                continue
            seen[b["index"]] = n["rarity"]
            if nft_rarity_q(aesthetic_score_q(art_seed(b["hash"], b["index"]))[4], 0)[0] != n["rarity"]:
                wrong.append(b["index"])
        if not blocks or blocks[0]["index"] <= 0:
            break
        offset += 100
    n, bad = len(seen), 0
    print(f"{n} ArtNFTs, blocks 1 to {tip}")
    for name, q in ODDS.items():
        k = sum(1 for x in seen.values() if x == name)
        z = (k - n * q) / math.sqrt(n * q * (1 - q)) if n else 0
        ok = abs(z) < 4 or n * q < 5         # fewer than 5 expected: a normal curve says nothing (2 Mythics in 130 blocks happen)
        bad += not ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:10} {k:6}  {100 * k / max(n, 1):7.3f} %   expected {100 * q:4.1f} %, off by {z:+.1f} sigma")
    bad += bool(wrong)
    print(f"  [{'FAIL' if wrong else 'PASS'}] every rarity follows from its block hash {wrong[:5] or ''}")
    missing = tip - n
    bad += missing != 0
    print(f"  [{'FAIL' if missing else 'PASS'}] one ArtNFT per block ({missing} missing)")
    print("\nALL PASSED" if not bad else f"\n{bad} FAILED")
    return bad


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
