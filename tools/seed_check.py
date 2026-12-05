#!/usr/bin/env python3
"""Health check for the mainnet seed nodes: run it from cron / an uptime monitor. Exit code 0 = healthy, 1 = a problem, 2 = usage.

  python3 tools/seed_check.py seed1.example.org:5000 seed2.example.org:5000 seed3.example.org:5000
  python3 tools/seed_check.py --scheme https --max-lag 2          (seeds from ARTCOIN_SEEDS / seeds.txt / the built-in list)

Healthy = at least 2 seeds answer, on the same genesis hash, within --max-lag blocks of each other (deploy/SEEDS.md)."""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from artcoin.network import seeds as S


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("seeds", nargs="*", help="host[:port] (REST); default: the configured seeds")
    ap.add_argument("--testnet", action="store_true")
    ap.add_argument("--scheme", default="http", choices=["http", "https"])
    ap.add_argument("--min", type=int, default=S.MIN_SEEDS, help="seeds that must be up (default %(default)s)")
    ap.add_argument("--max-lag", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    seeds = S.load_seeds(a.testnet, extra=a.seeds) if not a.seeds else [S.normalize(x, 5001 if a.testnet else 5000) for x in a.seeds]
    seeds = [s for s in seeds if s]
    if not seeds:
        print("no seeds given or configured", file=sys.stderr)
        return 2
    results = [S.probe(s, a.scheme) for s in seeds]
    verdict = S.evaluate(results, a.min, a.max_lag)
    if a.json:
        print(json.dumps({"results": results, "verdict": verdict}, indent=2))
    else:
        for r in results:
            print(("UP   " if r["ok"] else "DOWN ") + f"{r['seed']:<40} height={r['height']} genesis={(r['genesis'] or '-')[:12]} {r['error'] or ''}")
        print(("OK: " if verdict["ok"] else "PROBLEM: ") + f"{verdict['healthy']}/{verdict['total']} seeds up" + "".join(f"; {p}" for p in verdict["problems"]))
    return 0 if verdict["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
