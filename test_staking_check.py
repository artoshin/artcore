"""tools/staking_check.py against a real HTTP node: a delegation is paid for the least that was staked during the epoch, and
the tool reports a validator that pays the wrong amount."""
import os
import sys
import threading
import time

import pytest
from werkzeug.serving import make_server

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import staking_check as S  # noqa: E402
from artcoin.core import constants as C  # noqa: E402
from artcoin.core.regtest import mine_attested  # noqa: E402
from artcoin.network.node import create_node  # noqa: E402
from test_assets import Env  # noqa: E402
from test_validator_lifecycle import _register_validator  # noqa: E402


@pytest.mark.parametrize("low_rule", [True, False])
def test_a_delegation_over_three_epochs(tmp_path, monkeypatch, capsys, low_rule):
    e = Env()
    monkeypatch.setattr(C, "EPOCH_BLOCKS", 48)
    monkeypatch.setattr(C, "VALIDATOR_UNBONDING", 10)
    if not low_rule:                                    # without rules v15 epoch 3 pays for 100: the tool must notice
        monkeypatch.setattr(C, "EPOCH_LOW_HEIGHT", 10 ** 9)
    _register_validator(e.bc, e.alice, name="val-a")
    for _ in range(100):                                # until the validator is active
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
            time.sleep(0.25)
            with e.bc._lock:
                e.bc.submit_block(mine_attested(e.bc, e.miner.address, e.alice))
    threading.Thread(target=miner, daemon=True).start()
    e.miner.save(str(tmp_path / "funder.json"))
    url = f"http://127.0.0.1:{srv.server_port}"
    try:
        bad = S.main(["--wallet", str(tmp_path / "funder.json"), "--validator", "val-a", "--node", url, "--compare", url,
                      "--out", str(tmp_path / "w"), "--poll", "0.02"])
    finally:
        stop.set()
        srv.shutdown()
    text = capsys.readouterr().out
    if low_rule:
        assert bad == 0 and "ALL PASSED" in text, text
    else:
        assert bad == 1 and "[FAIL] reward of 40 ART" in text, text
    print(text)
