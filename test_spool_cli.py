"""Staking pool REST routes + command line against a real HTTP node (regtest chain)."""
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
from artcoin.spool_cli import main as cli
from artcoin.wallet.wallet import Wallet
from test_spool import Env


@pytest.fixture
def srv(tmp_path):
    e = Env()
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    wallets = {}
    for name, w in (("alice", e.alice), ("bob", e.bob), ("relay", e.relay)):
        path = str(tmp_path / f"{name}.json")
        w.save(path)
        wallets[name] = path
    yield e, f"http://127.0.0.1:{server.server_port}", wallets, str(tmp_path / "alice_notes.json"), str(tmp_path / "bob_notes.json")
    server.shutdown()


def run(url, wallet, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli(["--node", url] + (["--wallet", wallet] if wallet else []) + list(args))
    return code, buf.getvalue()


def test_stake_transfer_and_unstake_through_the_cli(srv):
    e, url, w, a_notes, b_notes = srv
    v = e.val.address
    code, out = run(url, w["alice"], "deposit", v, "100", "--notes", a_notes)
    assert code == 0, out
    e.step([])
    code, out = run(url, "", "pools")
    assert code == 0 and v in out and "shares      100" in out
    assert json.load(open(a_notes))[0]["validator"] == v
    # bob makes a key; alice hands her stake to it, inside the pool
    code, pk = run(url, w["bob"], "new-key", v, "100", "--notes", b_notes)
    assert code == 0
    code, out = run(url, w["relay"], "transfer", "--notes", a_notes, "--index", "0", "--to-key", pk.strip(), "--exit-now")
    assert code == 0, out
    e.step([])
    code, out = run(url, w["bob"], "notes", "--notes", b_notes)
    assert "in the pool" in out
    fresh = Wallet("fresh")
    code, out = run(url, w["relay"], "withdraw", "--notes", b_notes, "--index", "0", "--to", fresh.address, "--rfee", "0.5", "--exit-now")
    assert code == 0, out
    e.step([])
    assert e.bc.get_balance(fresh.address) == 100 * 10 ** 8 - 5 * 10 ** 7
    # alice's old note is spent
    code, out = run(url, w["relay"], "withdraw", "--notes", a_notes, "--index", "0", "--to", fresh.address, "--exit-now")
    assert code == 1 and ("already spent" in out or "Pool is empty" in out)     # (the only stake was unstaked: the pool is empty)


def test_the_rest_routes_describe_the_pool(srv):
    import urllib.request
    e, url, w, a_notes, b_notes = srv
    run(url, w["alice"], "deposit", e.val.address, "10", "--notes", a_notes)
    e.step([])
    get = lambda p: json.load(urllib.request.urlopen(url + p))
    assert get("/spool/params")["denominations"] == list(C.SPOOL_DENOMS)
    pool = get(f"/spool/pool/{e.val.address}")
    assert pool["shares"] == 10 and pool["price"] == C.SPOOL_INITIAL_PRICE and pool["accepting"]
    assert pool["notes"]["10"] == {"total": 1, "live": 1}
    assert get(f"/spool/notes/{e.val.address}/10")["total"] == 1


def test_a_small_pool_is_refused_without_exit_now_and_deposit_warns(srv, capsys):
    """16 notes ever deposited are not 16 notes to hide among: only the notes still in the pool count."""
    e, url, w, a_notes, _ = srv
    code, out = run(url, w["alice"], "deposit", e.val.address, "10", "--notes", a_notes)
    assert code == 0 and "QUANTUM-COMPUTER WARNING" in capsys.readouterr().err
    e.step([])
    with pytest.raises(SystemExit, match="anonymity set is 1 of 16"):
        run(url, w["relay"], "withdraw", "--notes", a_notes, "--index", "0", "--to", Wallet("f").address)
