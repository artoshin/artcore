"""The real multi-node local testnet (local_testnet/local_testnet.py smoke). Opt-in: it starts processes on ports 5001-5003 / 6001-6003 / 6010,
which would collide with nodes you are running yourself.   ARTCOIN_LOCAL_TESTNET=1 python3 -m pytest test_local_testnet.py"""
import os, subprocess, sys
import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
RUST = os.path.exists(os.path.join(ROOT, "artcoin-rs", "target", "release", "artcoin-rs-node")) or \
       os.path.exists(os.path.join(ROOT, "artcoin-rs", "dist", "artcoin-rs-node"))
pytestmark = pytest.mark.skipif(not os.environ.get("ARTCOIN_LOCAL_TESTNET"), reason="opt-in: set ARTCOIN_LOCAL_TESTNET=1")


@pytest.mark.parametrize("extra", [[], ["--rust"], ["--rust", "--mine-all"]], ids=["python-only", "python+rust", "everyone-mines"])
def test_smoke(extra):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "local_testnet", "local_testnet.py"), "smoke", "--nodes", "3"] + extra,
                       capture_output=True, text=True, timeout=280)
    assert "SMOKE TEST: PASSED" in r.stdout, r.stdout[-2500:] + r.stderr[-500:]
