#!/usr/bin/env python3
"""Roll a STOPPED node's chain back to block HEIGHT, so that it can follow another branch that forked deeper than the
finality depth (MAX_REORG_DEPTH): after a long split the two sides never re-merge by themselves, and a node refuses a
reorganisation that deep. After the rollback, start the node again: it fetches the other branch from its peers.

    python3 tools/rollback_chain.py --db /opt/artcoin/run/testnet_data/chain.db --testnet --to 42017

HEIGHT is the LAST block both sides share (the block before the first one that differs). The blocks above it are kept
in a copy of the whole database first (<db>.bad-<unix time>), then removed; the chainstate snapshot is rewritten at
HEIGHT. The rollback replays from the newest reorg anchor below HEIGHT (stored in the database since release48), so it
takes seconds, not a replay from genesis. Never below a hardcoded checkpoint.
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True, help="the node's chain.db (the node must be stopped)")
    ap.add_argument("--to", type=int, required=True, help="the last block to keep")
    ap.add_argument("--testnet", action="store_true")
    ap.add_argument("--yes", action="store_true", help="do not ask")
    a = ap.parse_args(argv)
    if a.testnet:
        from artcoin.core.testnet import TestnetConfig
        TestnetConfig.apply()
    from artcoin.core.blockchain import Blockchain
    if not os.path.exists(a.db):
        raise SystemExit(f"no database at {a.db}")
    t0 = time.time()
    bc = Blockchain.open_db(a.db, testnet=a.testnet)
    tip = bc.height
    print(f"  loaded {a.db}: tip #{tip} {bc.chain[-1].hash[:16]}... ({time.time() - t0:.0f} s)")
    if not 0 < a.to < tip:
        raise SystemExit(f"--to must be between 1 and {tip - 1}")
    if a.to < max(bc.checkpoints.HARDCODED, default=0):
        raise SystemExit("--to is below a hardcoded checkpoint")
    print(f"  keep #{a.to} {bc.chain[a.to].hash[:16]}..., remove the {tip - a.to} blocks above it")
    if not a.yes and input("  Continue? [y/N] ").strip().lower() != "y":
        raise SystemExit("stopped")
    backup = f"{a.db}.bad-{int(time.time())}"
    import sqlite3
    dst = sqlite3.connect(backup)
    bc.store.conn.backup(dst)
    dst.close()
    print(f"  copy of the whole database: {backup}")
    t1 = time.time()
    ok, msg = bc._adopt_chain(bc.chain[:a.to + 1], a.to + 1)
    if not ok:
        raise SystemExit(f"  rollback failed: {msg} (the database is unchanged)")
    bc.flush_state()
    print(f"  {msg.replace('Reorg successful', 'rolled back')}; now at #{bc.height} {bc.chain[-1].hash[:16]}... "
          f"(replayed {bc.__dict__.get('last_replay')} blocks, {time.time() - t1:.0f} s)")
    bc.store.close()
    print("  start the node again: it fetches the other branch from its peers")


if __name__ == "__main__":
    main()
