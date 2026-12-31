"""tools/privacy_check.py against a real HTTP node: shield pool, stealth payment and private staking (rules v16)."""
import logging
import os
import sys
import threading
import time

from werkzeug.serving import make_server

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import privacy_check as P  # noqa: E402
from artcoin.core import constants as C  # noqa: E402
from artcoin.core.regtest import mine_attested  # noqa: E402
from artcoin.network.node import create_node  # noqa: E402
from test_assets import Env  # noqa: E402
from test_validator_lifecycle import _register_validator  # noqa: E402


def test_shield_stealth_and_private_staking(tmp_path, monkeypatch, capsys):
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    e = Env()
    for k, v in (("EPOCH_BLOCKS", 48), ("UNSHIELD_DELAY", 10)):
        monkeypatch.setattr(C, k, v)
    _register_validator(e.bc, e.alice, name="val-a")
    for _ in range(100):
        e.bc.submit_block(mine_attested(e.bc, e.miner.address, e.alice))
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    for lim in list(app.extensions.get("limiter", [])):
        lim.enabled = False
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    stop = threading.Event()

    def miner():
        while not stop.is_set():
            time.sleep(0.4)
            with e.bc._lock:
                e.bc.submit_block(mine_attested(e.bc, e.miner.address, e.alice))
    threading.Thread(target=miner, daemon=True).start()
    e.miner.save(str(tmp_path / "funder.json"))
    url = f"http://127.0.0.1:{srv.server_port}"
    try:
        bad = P.main(["--wallet", str(tmp_path / "funder.json"), "--validator", "val-a", "--node", url, "--compare", url,
                      "--out", str(tmp_path / "w"), "--poll", "0.02"])
    finally:
        stop.set()
        srv.shutdown()
    text = capsys.readouterr().out
    assert bad == 0 and "ALL PASSED" in text, text
    print(text)
