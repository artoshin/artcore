"""tools/ilock_check.py runs end to end against a regtest HTTP node (no validators there: nothing locks, the tool must
report that, not crash)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))

import ilock_check as I
from test_stress_assets import live  # noqa: F401


def test_runs_and_reports_no_lock(live, tmp_path):  # noqa: F811
    e, url, funder, tmp = live
    rc = I.main(["--wallet", funder, "--node", url, "--tests", "doublespend,latency", "--count", "2", "--interval", "0.2"])
    assert rc == 1                      # no validators on this node: the payments are mined, never locked
    assert os.path.exists(os.path.join(os.path.dirname(funder), "ilock_probe.json"))
