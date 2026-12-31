"""apps/sdk (JavaScript) against a real HTTP node: keys, signing and every common action type must be accepted and applied.
Skipped when node or the SDK's npm packages are not installed (cd apps/sdk && npm install)."""
import os
import shutil
import subprocess

import pytest

from test_stress_assets import live  # noqa: F401  (the regtest node fixture)

SDK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apps", "sdk")
pytestmark = pytest.mark.skipif(not shutil.which("node") or not os.path.isdir(os.path.join(SDK, "node_modules", "@noble")),
                                reason="node or the SDK packages are missing")


def test_sdk_unit_tests():
    r = subprocess.run(["npm", "test", "--silent"], cwd=SDK, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]


def test_sdk_against_a_live_node(live):  # noqa: F811
    e, url, _, _ = live
    key = e.miner.private_key_hex + e.miner.rescue_commitment_hex
    r = subprocess.run(["node", "test/live.mjs", url, e.bc.chain_id, key], cwd=SDK, capture_output=True, text=True, timeout=600)
    print(r.stdout)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-3000:]
    assert "ALL PASSED" in r.stdout
