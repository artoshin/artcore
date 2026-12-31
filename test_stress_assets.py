"""tools/stress_assets.py against a real HTTP node (regtest chain, a thread mines a block every 0.3 s)."""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))

import pytest
from werkzeug.serving import make_server

from artcoin.core.regtest import mine_instant
from artcoin.network.node import create_node
from test_assets import Env
import stress_assets as S


@pytest.fixture
def live(tmp_path):
    e = Env()
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    for lim in list(app.extensions.get("limiter", [])):
        lim.enabled = False
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop = threading.Event()

    def miner():
        while not stop.is_set():
            time.sleep(1.0)
            with e.bc._lock:
                e.bc.submit_block(mine_instant(e.bc, e.miner.address))
    threading.Thread(target=miner, daemon=True).start()
    path = str(tmp_path / "funder.json")
    e.miner.save(path)
    yield e, f"http://127.0.0.1:{server.server_port}", path, tmp_path
    stop.set()
    server.shutdown()


def test_every_phase_end_to_end(live):
    e, url, funder, tmp = live
    out = tmp / "stress"
    rc = S.main(["--node", url, "--wallet", funder, "--out", str(out), "--count", "250", "--amount", "0.05",
                 "--transfers", "30", "--names", "20", "--tokens", "2", "--token-holders", "120", "--token-transfers", "30",
                 "--collections", "2", "--items", "150", "--nft-transfers", "40", "--allowlist", "12",
                 "--listings", "10", "--vaults", "3", "--rate", "100000", "--get-rate", "1000000", "--seed", "7", "-v"])
    rep = json.load(open(out / "report.json"))
    assert rep["phases"]["verify"]["fails"] == [], rep["phases"]["verify"]
    assert rc == 0
    c, r = rep["confirmed"], rep["refused"]
    assert c["fund wallets"] == 3 and c["fund hubs"] == 1                         # 250 wallets: 3 hubs
    assert c["transfer"] == 30 and c["name_register"] == 20 and c["name_set_primary"] == 20
    assert c["token_create"] == 2 and c["token_multisend"] == 4 and c["item_mint_batch"] == 4
    assert c["allowlist_mint"] == 12 and c["htlc_claim"] == 3 and c["lock_claim"] == 3 and c["msig_approve"] == 3
    assert c.get("buy name") == 2 and c.get("buy item", 0) >= 8
    for must in ("mint not on allowlist (must be refused)", "buy a sold listing (must be refused)",
                 "buy a cancelled listing (must be refused)"):
        assert r.get(must) == 1 and must not in c
    assert r.get("htlc wrong secret (must be refused)") == 3
    assert not r.get("item_transfer") and not r.get("token_transfer")
    # every primary name the script set is what the node reports
    w = json.load(open(out / "state.json"))["model"]["primary"]
    assert len(w) == 20 - 2 - 2                                                     # minus transferred and sold
    for addr, n in w.items():
        assert e.bc.assets.t["primary"].get(addr) == n
    # resumable: a second run does nothing but verify
    assert S.main(["--node", url, "--wallet", funder, "--out", str(out), "--count", "250", "--rate", "100000", "--get-rate", "1000000"]) == 0


@pytest.mark.parametrize("room", [None, 100_000])
def test_a_small_mempool_is_waited_for(live, monkeypatch, room):
    """The test keeps to half of the node's mempool (500 slots on testnet); and when the node is busy all the same
    (room=100000: nothing holds the test back), it waits for the next block instead of counting a refusal."""
    from artcoin.core import constants as C
    e, url, funder, tmp = live
    monkeypatch.setattr(C, "MAX_MEMPOOL_SIZE", 60)
    if room:
        monkeypatch.setattr(S.Node, "room", lambda self: room)
    out = tmp / "small"
    S.main(["--node", url, "--wallet", funder, "--out", str(out), "--count", "150", "--amount", "0.05", "--names", "0",
            "--listings", "0", "--vaults", "0", "--transfers", "200", "--phases", "wallets,fund,transfers,verify",
            "--rate", "100000", "--get-rate", "1000000"])
    rep = json.load(open(out / "report.json"))
    assert rep["confirmed"]["transfer"] == 200 and not rep["refused"].get("transfer")
