"""Re-rate EXISTING minted NFTs with the new RARITY_TABLE (one-off migration).

Stop the node first!  Usage:
    python3 tools/rerate_nfts.py <path/to/chain.db>      # dry run
    python3 tools/rerate_nfts.py <path/to/chain.db> --apply

- Only generation-0 (mined) NFTs are re-rated; merged NFTs are left alone.
- A backup copy <db>.bak_rerate is written before --apply.
- Run it on EVERY node's db (or just wipe + resync the secondary nodes), since
  all nodes must use the same rarity rules.
"""
import os, sys, json, shutil, sqlite3, collections
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from artcoin.core.poaw import nft_rarity

db = sys.argv[1]; apply = "--apply" in sys.argv
con = sqlite3.connect(db)
row = con.execute("SELECT value FROM meta WHERE key='chainstate'").fetchone()
if not row: sys.exit("no chainstate snapshot found in this db")
state = json.loads(row[0])
before, after, changed = collections.Counter(), collections.Counter(), 0
for n in state.get("nfts", {}).values():
    before[n["rarity"]] += 1
    if n.get("generation", 0) == 0:
        r, b = nft_rarity(n["art_score"], n.get("era", 0))
        if r != n["rarity"]: changed += 1
        n["rarity"], n["boost_pct"] = r, b
    after[n["rarity"]] += 1
print("before:", dict(before)); print("after: ", dict(after)); print("changed:", changed)
if apply:
    shutil.copy(db, db + ".bak_rerate")
    con.execute("UPDATE meta SET value=? WHERE key='chainstate'", (json.dumps(state),))
    con.commit(); print("applied (backup:", db + ".bak_rerate)")
else:
    print("dry run only -- add --apply to write")
