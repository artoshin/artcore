"""tools/stress_fair.py against a real HTTP node (regtest chain, a block every second): every phase, every check passes."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))

import stress_fair as F
from test_stress_assets import live  # noqa: F401  (the regtest node fixture)


def test_fair_stress_end_to_end(live):  # noqa: F811
    e, url, funder, tmp = live
    out = tmp / "fair"
    args = ["--node", url, "--compare", url, "--wallet", funder, "--out", str(out), "--count", "600", "--amount", "0.05",
            "--swaps", "20", "--flood", "150", "--flood-threads", "8", "--flood-per-block", "40", "--flood-wait", "240",
            "--rate", "100000", "--get-rate", "1000000", "--seed", "3", "--yes"]
    rc = F.main(args)
    rep = json.load(open(out / "report.json"))
    fails = [c for c in rep["checks"] if not c["ok"]]
    assert fails == [], fails
    assert rc == 0
    names = {c["name"] for c in rep["checks"]}
    for must in ("POOL: sold out and the pool opened", "APPFEE: the app received deploy + every mint fee",
                 "trade: the app received every trade fee", "LOCK: unlocking early is refused",
                 "flood: no block took more fair-mint lots than per_block", "verify: POOL identical on both nodes"):
        assert must in names
    fl = rep["flood"]
    assert fl["transactions"] == 150 and fl["confirmed"] == fl["accepted"] == 150
    assert (out / "report.md").exists() and (out / "flood.csv").exists() and (out / "fees.csv").exists()
    # the pool made from the reserve belongs to custody, not to the creator
    pid = rep["scenarios"]["POOL"]["id"]
    assert e.bc.assets.t["lp"].get(f"{pid}:custody:{pid}", 0) > 0
    assert not e.bc.assets.t["lp"].get(f"{pid}:{rep['scenarios']['POOL']['creator']}")
    # a second run only verifies and reports
    assert F.main(args) == 0


def test_a_busy_mempool_is_retried_until_everything_is_in(live, monkeypatch):  # noqa: F811
    """What the node turned away with "Network busy" is sent again (it used to count as refused for good)."""
    from artcoin.core import constants as C
    e, url, funder, tmp = live
    out = tmp / "busy"
    base = ["--node", url, "--wallet", funder, "--out", str(out), "--count", "600", "--amount", "0.05", "--flood", "150",
            "--flood-threads", "8", "--fee-spread", "2", "--flood-wait", "240", "--rate", "100000", "--get-rate", "1000000",
            "--seed", "3", "--yes"]
    assert F.main(base + ["--phases", "preflight,wallets,fund"]) == 0
    monkeypatch.setattr(C, "MAX_MEMPOOL_SIZE", 60)
    F.main(base + ["--phases", "flood,report"])
    fl = json.load(open(out / "report.json"))["flood"]
    assert fl["burst_accepted"] < 150 and fl["accepted"] == fl["confirmed"] == 150
    md = (out / "report.md").read_text()
    assert md.count("x Network busy: fee too low") <= 1                         # one line per kind of answer
