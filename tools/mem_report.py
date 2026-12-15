#!/usr/bin/env python3
"""What holds a node's memory: load a COPY of a node's chain database and measure each part of the in-memory chain.

    python tools/mem_report.py --db run/node1/testnet_data/chain.db --testnet
    python tools/mem_report.py --db /opt/artcoin/testnet_data/chain.db --testnet      # on a server (copies it first)

The database is copied (SQLite backup API, safe while the node runs) to a temporary file and loaded from there: the
running node is not touched. Loading needs about as much memory as the node itself uses, so on a small server run it
when there is room, or copy chain.db to another machine and run it there.

Sizes are deep sizes in MB. Objects shared between parts (a transaction's address string is held by the block and by
the address index) are counted once, in the first part that holds them, in the order printed."""
import argparse
import gc
import os
import resource
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def deep_size(obj, seen):
    """Bytes of obj and everything it references that `seen` has not counted yet (iterative, cycle-safe)."""
    total, stack = 0, [obj]
    while stack:
        o = stack.pop()
        i = id(o)
        if i in seen:
            continue
        seen.add(i)
        try:
            total += sys.getsizeof(o)
        except TypeError:
            continue
        if isinstance(o, (str, bytes, bytearray, int, float, bool, type(None))):
            continue
        if isinstance(o, dict):
            stack.extend(o.keys()); stack.extend(o.values())
        elif isinstance(o, (list, tuple, set, frozenset)) or type(o).__name__ == "deque":
            stack.extend(o)
        else:
            d = getattr(o, "__dict__", None)
            if d is not None:
                stack.append(d)
            for s in getattr(type(o), "__slots__", ()):
                if hasattr(o, s):
                    stack.append(getattr(o, s))
    return total


def rss_mb():
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", required=True, help="the node's chain.db")
    p.add_argument("--testnet", action="store_true")
    a = p.parse_args(argv)
    if a.testnet:
        from artcoin.core.testnet import TestnetConfig
        TestnetConfig.apply()
    from artcoin.core.blockchain import Blockchain

    tmp = tempfile.mkdtemp(prefix="artmem-")
    try:
        copy = os.path.join(tmp, "chain.db")
        src = sqlite3.connect(f"file:{os.path.abspath(a.db)}?mode=ro", uri=True)
        dst = sqlite3.connect(copy)
        src.backup(dst); dst.close(); src.close()
        for f in os.listdir(os.path.dirname(os.path.abspath(a.db))):         # the store's key file, if it has one
            if f.endswith(".key") or f.endswith("_key"):
                shutil.copy(os.path.join(os.path.dirname(os.path.abspath(a.db)), f), tmp)
        print(f"copied {os.path.getsize(copy) / 2**20:.1f} MB database to {copy}")
        gc.collect(); before = rss_mb(); t0 = time.time()
        bc = Blockchain.open_db(copy, testnet=a.testnet)
        gc.collect(); after = rss_mb()
        print(f"loaded height {bc.height} in {time.time() - t0:.1f} s; process memory {before:.0f} -> {after:.0f} MB "
              f"(+{after - before:.0f} MB for the chain)\n")

        kinds, n_tx = Counter(), 0
        for b in bc.chain:
            for t in b.transactions:
                kinds[t.tx_type] += 1; n_tx += 1
        idx = getattr(bc, "_tx_index", {})
        entries = sum(len(v) for v in idx.values())

        seen = set()
        parts = [
            ("blocks (bc.chain)", lambda: bc.chain),
            ("address index (_tx_index)", lambda: idx),
            ("tx hash index (_txh_index)", lambda: getattr(bc, "_txh_index", {})),
            ("confirmed tx hashes", lambda: (bc.confirmed_tx_hashes, bc.__dict__.get("_confirmed_order"))),
            ("UTXO set", lambda: bc.utxo),
            ("ArtNFTs", lambda: bc.nfts),
            ("validator registry", lambda: bc.registry),
            ("assets (tokens, names, market...)", lambda: bc.assets),
            ("nonces", lambda: bc.account_nonces),
            ("everything else", lambda: bc),
        ]
        rows, tot = [], 0
        for name, get in parts:
            s = deep_size(get(), seen) / 2**20
            rows.append((name, s)); tot += s
        w = max(len(n) for n, _ in rows)
        for name, s in rows:
            print(f"  {name:<{w}}  {s:8.1f} MB  {100 * s / tot:5.1f}%")
        print(f"  {'total':<{w}}  {tot:8.1f} MB\n")
        print(f"transactions in the chain: {n_tx:,}")
        for k, n in kinds.most_common(8):
            print(f"  {k:<22} {n:>10,}  {100 * n / max(n_tx, 1):5.1f}%")
        print(f"address index: {len(idx):,} addresses, {entries:,} entries "
              f"({entries / max(n_tx, 1):.2f} per transaction)")
        per_block = tot / max(bc.height, 1) * 1024
        print(f"\naverage {per_block:.1f} KB of memory per block so far "
              f"(a year of mainnet blocks, 52,560, at this rate: {per_block * 52560 / 1024:.0f} MB)")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
