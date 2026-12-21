"""Rust node <-> Python node over real localhost TCP (tools/interop_p2p.py). Skipped when the Rust binary is not built:
    cd artcoin-rs && cargo build --release -p artcoin-node"""
import os, re, subprocess, sys
import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(ROOT, "artcoin-rs", "target", "release", "artcoin-rs-node")
pytestmark = pytest.mark.skipif(not os.path.exists(BIN), reason="artcoin-rs-node is not built")


@pytest.mark.parametrize("mode", [[], ["--golden"], ["--assets"]],
                         ids=["regtest-40-blocks", "golden-240-blocks", "native-assets-chain"])
def test_rust_and_python_nodes_sync_each_other(mode):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "interop_p2p.py"), BIN] + mode,
                       capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-800:]
    # a node thread can print a P2P log line between the words (one write since release62; tolerant for safety)
    assert re.search(r"INTEROP:.*?ALL PASSED", r.stdout, re.S) and "INTEROP: FAILED" not in r.stdout, r.stdout[-2000:]
