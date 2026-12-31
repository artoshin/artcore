"""tools/name_check.py against a real HTTP node with two miners: where the payment for an ArtName goes."""
import logging
import os
import sys
import threading
import time

from werkzeug.serving import make_server

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
import name_check as N  # noqa: E402
from artcoin.core import constants as C  # noqa: E402
from artcoin.core.regtest import mine_instant  # noqa: E402
from artcoin.network.node import create_node  # noqa: E402
from artcoin.wallet.wallet import Wallet  # noqa: E402
from test_assets import Env  # noqa: E402


def _run(tmp_path, monkeypatch, *names):
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    e, grants = Env(), Wallet("grants")
    monkeypatch.setattr(C, "GRANTS_ADDRESS", grants.address)
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    for lim in list(app.extensions.get("limiter", [])):
        lim.enabled = False
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    stop = threading.Event()

    def miner():
        k = 0
        while not stop.is_set():
            time.sleep(0.4)
            k += 1
            with e.bc._lock:
                e.bc.submit_block(mine_instant(e.bc, (e.miner if k % 3 else e.bob).address))
    threading.Thread(target=miner, daemon=True).start()
    e.miner.save(str(tmp_path / "w.json"))
    try:
        time.sleep(3)
        return N.main([*names, "--wallet", str(tmp_path / "w.json"), "--primary", "--yes", "--poll", "0.02",
                       "--node", f"http://127.0.0.1:{srv.server_port}"])
    finally:
        stop.set()
        srv.shutdown()


def test_the_payment_is_split_as_documented(tmp_path, monkeypatch, capsys):
    bad = _run(tmp_path, monkeypatch, "gallery", "abc.art")
    text = capsys.readouterr().out
    assert bad == 0 and "0.36000000 ART to" in text and "1.20000000 ART to" in text, text
    print(text)


def test_a_wrong_split_is_noticed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "NAME_FEE_GRANTS_BPS", 1_000)
    assert _run(tmp_path, monkeypatch, "gallery") >= 1
    assert "[FAIL] 12 % to Community Grants" in capsys.readouterr().out
