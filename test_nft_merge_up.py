"""tools/nft_merge_up.py: the plan arithmetic, and a real merge run against a regtest HTTP node."""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))

import nft_merge_up as M
from test_stress_assets import live  # noqa: F401  (the regtest node fixture)


def test_plan_from_commons_only():
    merges, missing = M.plan({"Common": 6000}, "Mythic", 10)
    # 1 Mythic = 2 Legendary = 4 Epic = 12 Rare = 60 Uncommon = 600 Common
    assert merges == {"Legendary": 10, "Epic": 20, "Rare": 40, "Uncommon": 120, "Common": 600}
    assert missing == 0
    assert M.fee_of(merges) == (600 * 10 + 120 * 25 + 40 * 60 + 20 * 150 + 10 * 400) * M.ARTOSHI


def test_plan_uses_owned_nfts_first():
    merges, missing = M.plan({"Common": 0, "Uncommon": 0, "Rare": 0, "Epic": 1, "Legendary": 3, "Mythic": 9}, "Mythic", 10)
    assert merges["Legendary"] == 1 and merges["Epic"] == 0 and missing == 0
    merges, missing = M.plan({"Common": 5}, "Uncommon", 1)
    assert missing == 5


def test_merge_run(live):  # noqa: F811
    e, url, funder, tmp = live
    while sum(1 for n in e.bc.nfts.values() if n.owner == e.miner.address) < 40:
        time.sleep(1)
    mine = lambda: [n for n in e.bc.nfts.values() if n.owner == e.miner.address]
    have = {r: sum(1 for n in mine() if n.rarity == r) for r in M.RARITY_ORDER}
    # a goal two levels up from what is owned, so the run needs more than one round
    target, count = "Legendary", have["Legendary"] + 2
    merges, missing = M.plan(have, target, count)
    while missing:                                   # the mined rarities are random: aim one level lower if needed
        target, count = M.RARITY_ORDER[M.RARITY_ORDER.index(target) - 1], 0
        count = have[target] + 2
        merges, missing = M.plan(have, target, count)
    assert sum(merges.values()) >= 1, have
    burned_before = e.bc.utxo.get_balance(e.miner.address)
    args = ["--wallet", funder, "--node", url, "--target", target, "--count", str(count)]
    nonce = e.bc.account_nonces.get(e.miner.address, 0)
    assert M.main(args) == 0                                     # dry run sends nothing
    assert e.bc.next_nonce(e.miner.address) == nonce + 1
    assert M.main(args + ["--yes", "--wait", "60"]) == 0
    assert sum(1 for n in mine() if n.rarity == target) >= count   # (a block mined meanwhile may bring one more)
    assert e.bc.nfts and all(n.owner for n in mine())
    assert M.main(args + ["--yes"]) == 0                         # nothing left to do
