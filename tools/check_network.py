#!/usr/bin/env python3
"""Watch several ArtCoin nodes and report whether they agree on one chain.

Every round it asks each node for its tip, compares the block hash at the highest height
all nodes share, counts who mined the recent blocks and notices reorganisations.
Standard library only.

    python3 tools/check_network.py
    python3 tools/check_network.py --nodes http://localhost:5001,http://localhost:5002,https://seed1.artcoin.network --every 30
"""
import argparse
import collections
import json
import sys
import time
import urllib.request

DEFAULT_NODES = "http://localhost:5001,http://localhost:5002,http://localhost:5003,https://seed1.artcoin.network"


def get(url, timeout=8):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


def short(h):
    return h[:12] if h else "-"


def main():
    ap = argparse.ArgumentParser(description="Check that ArtCoin nodes stay on one chain")
    ap.add_argument("--nodes", default=DEFAULT_NODES, help="comma-separated node URLs")
    ap.add_argument("--every", type=int, default=30, help="seconds between rounds")
    ap.add_argument("--window", type=int, default=100, help="recent blocks used for the miner count (max 100)")
    ap.add_argument("--once", action="store_true", help="run one round and exit")
    args = ap.parse_args()
    nodes = [n.strip().rstrip("/") for n in args.nodes.split(",") if n.strip()]

    seen = {n: {} for n in nodes}          # node -> {height: hash} for recent heights
    reorgs = collections.Counter()
    deepest = collections.Counter()
    splits = 0
    rounds = 0

    while True:
        rounds += 1
        tips = {}
        for n in nodes:
            try:
                d = get(f"{n}/chain?size=1")
                b = d["blocks"][-1]
                tips[n] = (b["index"], b["hash"])
            except Exception as e:
                tips[n] = None
                print(f"  {n}: unreachable ({e.__class__.__name__})")

        live = {n: t for n, t in tips.items() if t}
        stamp = time.strftime("%H:%M:%S")
        if len(live) < 2:
            print(f"[{stamp}] fewer than two nodes answered")
        else:
            common = min(h for h, _ in live.values())
            hashes = {}
            for n in live:
                try:
                    hashes[n] = get(f"{n}/block/{common}")["hash"]
                except Exception:
                    hashes[n] = None
            same = len({h for h in hashes.values() if h}) == 1
            heights = " ".join(f"{n.split('//')[1]}={live[n][0]}" for n in live)
            if same:
                print(f"[{stamp}] OK    one chain at height {common} ({short(next(iter(hashes.values())))})   {heights}")
            else:
                splits += 1
                print(f"[{stamp}] SPLIT different blocks at height {common}:   {heights}")
                for n, h in hashes.items():
                    print(f"         {n}: {short(h)}")

            # reorg detection: a height we saw before now carries another hash
            for n in live:
                try:
                    blocks = get(f"{n}/chain?size=20")["blocks"]
                except Exception:
                    continue
                changed = [b["index"] for b in blocks
                           if b["index"] in seen[n] and seen[n][b["index"]] != b["hash"]]
                if changed:
                    depth = live[n][0] - min(changed) + 1
                    reorgs[n] += 1
                    deepest[n] = max(deepest[n], depth)
                    print(f"         reorg on {n}: {len(changed)} block(s) replaced, depth {depth}")
                for b in blocks:
                    seen[n][b["index"]] = b["hash"]
                for h in [h for h in seen[n] if h < live[n][0] - 200]:
                    del seen[n][h]

        # who mined the recent blocks (asked from the first node that answers)
        if rounds == 1 or rounds % 10 == 0 or args.once:
            for n in live:
                try:
                    blocks = get(f"{n}/chain?size={min(args.window, 100)}")["blocks"]
                    miners = collections.Counter(b["miner"] for b in blocks if b["index"] > 0)
                    total = sum(miners.values())
                    print(f"         last {total} blocks by miner:")
                    for m, c in miners.most_common():
                        print(f"           {m[:20]}...  {c:4d}  ({100 * c / total:.0f}%)")
                    break
                except Exception:
                    continue
            print(f"         summary: {rounds} round(s), {splits} split(s), "
                  f"reorgs {dict(reorgs) or 0}, deepest {dict(deepest) or 0}")

        if args.once:
            return 0 if splits == 0 else 1
        try:
            time.sleep(args.every)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
