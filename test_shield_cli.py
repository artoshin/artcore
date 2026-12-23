"""Shield pool REST endpoints + command line against a real HTTP node (regtest chain)."""
import io
import json
import os
import sys
import threading
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.core import constants as C
from artcoin.network.node import create_node
from artcoin.shield_cli import main as cli
from test_assets import Env
from artcoin.wallet.wallet import Wallet


@pytest.fixture
def srv(tmp_path):
    e = Env()
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    wallets = {}
    for name, w in (("alice", e.alice), ("bob", e.bob), ("carol", e.carol)):
        path = str(tmp_path / f"{name}.json")
        w.save(path)
        wallets[name] = path
    yield e, f"http://127.0.0.1:{server.server_port}", wallets, str(tmp_path / "notes.json")
    server.shutdown()


def run(url, wallet, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli(["--node", url] + (["--wallet", wallet] if wallet else []) + list(args))
    return code, buf.getvalue()


def test_pool_deposit_withdraw_via_cli(srv):
    e, url, w, notes = srv
    ring = C.SHIELD_RING_SIZE
    for _ in range(ring):
        code, out = run(url, w["alice"], "deposit", "1", "--notes", notes)
        assert code == 0, out
        e.step([])
    code, out = run(url, "", "pool")
    assert code == 0 and f"deposited    {ring}" in out and "private (ring 16)" in out
    assert len(json.load(open(notes))) == ring
    code, out = run(url, w["alice"], "notes", "--notes", notes)
    assert out.count("confirmed in pool") == ring

    fresh = Wallet("fresh")
    code, out = run(url, w["bob"], "withdraw", "--notes", notes, "--index", "4", "--to", fresh.address, "--rfee", "0.01")
    assert code == 0, out
    e.step([])
    assert e.bc.get_balance(fresh.address) == 100_000_000 - 1_000_000
    # the same note a second time is refused by the node immediately
    code, out = run(url, w["bob"], "withdraw", "--notes", notes, "--index", "4", "--to", fresh.address, "--exit-now")
    assert code == 1 and "already spent" in out


def test_deposit_amount_splits(srv, monkeypatch):
    e, url, w, notes = srv
    import artcoin.shield_cli as sc
    monkeypatch.setattr(sc, "_wait_confirmed", lambda c, timeout=0: e.step([]))   # "the next block" arrives
    code, out = run(url, w["alice"], "deposit-amount", "12", "--notes", notes)
    assert code == 0, out
    e.step([])
    assert "3 notes: 10 ART, 1 ART, 1 ART" in out
    assert e.bc.assets.t["shield"][f"c:{10 * 100_000_000}"] == 1 and e.bc.assets.t["shield"][f"c:{100_000_000}"] == 2
    assert e.bc.assets.custody_art() == 12 * 100_000_000


def test_stealth_via_cli(srv):
    e, url, w, notes = srv
    code, meta = run(url, w["bob"], "stealth-address")
    meta = meta.strip()
    assert code == 0 and meta.startswith("artstealth1:")
    code, out = run(url, w["alice"], "stealth-send", meta, "2.5")
    assert code == 0, out
    e.step([])
    code, out = run(url, w["bob"], "stealth-scan", "--blocks", "5")
    assert code == 0 and "spend key:" in out
    code, out = run(url, w["carol"], "stealth-scan", "--blocks", "5")
    assert "nothing found" in out


def test_a_small_pool_can_be_left_only_with_exit_now(srv):
    """Consensus rule: a pool with fewer than 16 notes can always be left, but the wallet refuses a withdrawal that is linked to the deposit
    with probability 1/ring unless the person says so."""
    e, url, w, notes = srv
    for _ in range(3):
        code, out = run(url, w["alice"], "deposit", "1", "--notes", notes)
        assert code == 0, out
        e.step([])
    code, out = run(url, "", "pool")
    assert "exit only, anonymity set 3" in out
    fresh = Wallet("fresh")
    with pytest.raises(SystemExit) as ex:
        run(url, w["bob"], "withdraw", "--notes", notes, "--index", "1", "--to", fresh.address)
    assert "anonymity set is 3 of 16" in str(ex.value) and "--exit-now" in str(ex.value)
    code, out = run(url, w["bob"], "withdraw", "--notes", notes, "--index", "1", "--to", fresh.address, "--exit-now")
    assert code == 0, out
    e.step([])
    assert e.bc.get_balance(fresh.address) == 1 * 10 ** 8
