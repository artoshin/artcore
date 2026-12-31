#!/usr/bin/env python3
"""Why does this node not switch to a peer's heavier branch? Replays it offline and prints the reason.

    cd ~/artcoin && venv/bin/python tools/diagnose_fork.py --db run/node1/testnet_data/chain.db --peer https://seed1.artcoin.network

Read-only: the chain database is copied first (SQLite backup API, safe while the node runs) and every test runs on the
copy. Steps:
  1. find the last common block between the local chain and the peer (REST),
  2. download the peer's branch from there,
  3. A: offer the branch to the local chain loaded from the copy (a fresh load: replays from genesis, no anchors),
  4. B: the same with the in-memory anchor a running node has (state copy every 72 blocks below the fork),
  5. C: validate the peer's branch block by block on a chain replayed from genesis, and print the first refusal.
A difference between A/C (pass) and B (fail) points at the anchor state copy; a refusal in C is the real reason.
"""
import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def get(base, path):
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=20) as r:
        return json.loads(r.read().decode())


def copy_db(src):
    d = tempfile.mkdtemp(prefix="artcoin_diag_")
    dst = os.path.join(d, "chain.db")
    s, t = sqlite3.connect(f"file:{src}?mode=ro", uri=True), sqlite3.connect(dst)
    s.backup(t)
    s.close(); t.close()
    return d, dst


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", required=True, help="the node's chain.db (it is only read)")
    p.add_argument("--peer", required=True, help="REST URL of the peer whose branch is not adopted")
    p.add_argument("--mainnet", action="store_true")
    p.add_argument("--regtest", action="store_true", help=argparse.SUPPRESS)      # the tool's own test
    a = p.parse_args()

    testnet = not a.mainnet
    if a.regtest:
        from artcoin.core.regtest import RegtestConfig
        RegtestConfig.apply()
    elif testnet:
        from artcoin.core.testnet import TestnetConfig
        TestnetConfig.apply()
    from artcoin.core import constants as C
    from artcoin.core.blockchain import Blockchain
    from artcoin.core.models import Block

    tmp, db = copy_db(os.path.expanduser(a.db))
    try:
        t0 = time.time()
        local = Blockchain.open_db(db, testnet=testnet)
        print(f"local chain: height {local.height} (loaded in {time.time() - t0:.1f} s), tip {local.last_block.hash[:16]}")
        ptip = int(get(a.peer, "/stats")["height"])
        print(f"peer {a.peer}: height {ptip}")

        # 1. last common block
        top = min(local.height, ptip)
        common = None
        for h in range(top, max(0, top - C.MAX_REORG_DEPTH - 5), -1):
            if get(a.peer, f"/block/{h}")["hash"] == local.chain[h].hash:
                common = h
                break
        if common is None:
            print(f"no common block in the last {C.MAX_REORG_DEPTH} blocks: deeper than the finality depth, a restart "
                  f"with a fresh sync is the only way"); return 2
        if common == local.height and ptip <= local.height:
            print("no fork: the peer is not ahead on another branch"); return 0
        print(f"last common block {common}; local branch {local.height - common} block(s), peer branch {ptip - common}")
        for h in range(common + 1, min(local.height, common + 3) + 1):
            b = local.chain[h]
            print(f"  local #{h}: {b.hash[:16]} miner {b.miner[:14]} ts {b.timestamp} diff {b.difficulty}")

        # 2. the peer's branch
        branch = [Block.from_dict(get(a.peer, f"/block/{h}")) for h in range(common + 1, ptip + 1)]
        for b in branch[:3]:
            print(f"  peer  #{b.index}: {b.hash[:16]} miner {b.miner[:14]} ts {b.timestamp} diff {b.difficulty} "
                  f"{len(b.transactions)} tx")
        print(f"  work: local branch {Blockchain._work_sum(local.chain[common + 1:])}, peer branch "
              f"{Blockchain._work_sum(branch)}  (locked_height {local.locked_height})")

        # 3. A: offer the branch to the loaded chain (what a restarted node does)
        msgs = [local.submit_block(Block.from_dict(b.to_dict())) for b in branch]
        adopted = local.last_block.hash == branch[-1].hash
        print(f"\nA  fresh load, no anchors: {'ADOPTED' if adopted else 'NOT adopted'}  "
              f"(results: {sorted(set(m for _, m in msgs))[:4]})")
        if not adopted:
            print(f"   direct check: {local._consider_side_branch(branch[-1])}")

        # 4. B and 5. C: replay the local chain from genesis with anchors (what the running node has in memory)
        local2 = Blockchain.open_db(db, testnet=testnet)
        mine = list(local2.chain)
        shadow = Blockchain(testnet=testnet, prune_blocks=0)
        t0 = time.time()
        for b in mine[1:]:
            ok, m = shadow.submit_block(b)
            if not ok:
                print(f"\n!! the local chain itself does not replay at block {b.index}: {m}"); return 1
        print(f"\nlocal chain replayed from genesis in {time.time() - t0:.1f} s; anchors at "
              f"{[x[0] for x in shadow.__dict__.get('_anchors', [])]}")
        msgs = [shadow.submit_block(Block.from_dict(b.to_dict())) for b in branch]
        adopted = shadow.last_block.hash == branch[-1].hash
        print(f"B  with anchors (as the running node): {'ADOPTED' if adopted else 'NOT adopted'}  "
              f"(results: {sorted(set(m for _, m in msgs))[:4]})")
        if not adopted:
            print(f"   direct check: {shadow._consider_side_branch(branch[-1])}")
            print(f"   bad blocks: {len(shadow.__dict__.get('_bad_blocks', ()))}, side blocks: {len(shadow.side_blocks)}")

        c = Blockchain(testnet=testnet, prune_blocks=0)
        c.__dict__["_no_anchors"] = True
        for b in mine[1:common + 1]:
            ok, m = c.submit_block(b)
            assert ok, m
        print("C  peer branch block by block on the common chain:")
        for b in branch:
            ok, m = c.submit_block(Block.from_dict(b.to_dict()))
            if not ok:
                print(f"   REFUSED #{b.index} {b.hash[:16]}: {m}")
                return 1
        print(f"   all {len(branch)} peer blocks are valid")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
