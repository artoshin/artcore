"""tools/bulk_wallets.py against a real HTTP node: creation, funding, resume, no duplicate payments."""
import json
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.core.regtest import mine_instant
from artcoin.network.node import create_node
from test_assets import Env

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "tools", "bulk_wallets.py")


@pytest.fixture
def live(tmp_path):
    e = Env()
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop = threading.Event()

    def miner():                                  # a block every 0.3 s, like a running node
        while not stop.is_set():
            time.sleep(0.3)
            e.bc.submit_block(mine_instant(e.bc, e.miner.address))
    threading.Thread(target=miner, daemon=True).start()
    wpath = str(tmp_path / "sender.json")
    e.alice.save(wpath)
    yield e, f"http://127.0.0.1:{server.server_port}", wpath, str(tmp_path / "bulk")
    stop.set()
    server.shutdown()


def run(url, wallet, out, count, *extra):
    r = subprocess.run([sys.executable, SCRIPT, "--node", url, "--wallet", wallet, "--count", str(count), "--amount", "0.1",
                        "--out", out, "--rate", "90", *extra], capture_output=True, text=True, timeout=170)
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


def test_create_fund_and_resume_without_double_payment(live):
    e, url, wallet, out = live
    start = e.art(e.alice)
    run(url, wallet, out, 30)
    addrs = open(os.path.join(out, "addresses.txt")).read().split()
    assert len(addrs) == 30 and len(set(addrs)) == 30
    assert all(e.art(type("W", (), {"address": a})) == 10_000_000 for a in addrs)         # exactly 0.1 ART each
    # files are private
    assert oct(os.stat(out).st_mode & 0o777) == "0o700"
    f = os.path.join(out, "wallet_0001.json")
    assert oct(os.stat(f).st_mode & 0o777) == "0o600" and json.load(open(f))["address"] == addrs[0]

    # run again with more wallets: the first 30 are not paid twice, the new 30 are
    text = run(url, wallet, out, 60)
    addrs = open(os.path.join(out, "addresses.txt")).read().split()
    assert len(addrs) == 60 and len(set(addrs)) == 60
    assert all(e.art(type("W", (), {"address": a})) == 10_000_000 for a in addrs)
    assert "30 already done" in text
    spent = start - e.art(e.alice)
    assert 60 * 10_000_000 <= spent < 60 * 10_000_000 + 60 * 50_000                      # 60 x 0.1 ART + small fees
    # a third run has nothing to do
    assert "0 x 0.1 ART" in run(url, wallet, out, 60)
