"""tools/token_deploy.py end to end: the script is run as a real process, against a live REST node whose blocks are mined by a background thread.
It deploys tokens (fixed / mintable / Cyrillic name), transfers and mints them, and every refusal path gives a clear message."""
import json
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.core import constants as C
from artcoin.core.regtest import mine_instant
from artcoin.network.node import create_node
from artcoin.wallet.wallet import Wallet
import test_shield as ts

HERE = os.path.dirname(os.path.abspath(__file__))


@pytest.fixture
def live(tmp_path):
    env = ts.Env()
    out = create_node([env.bc], set(), env.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop = threading.Event()

    def miner():
        while not stop.is_set():
            time.sleep(0.7)
            with env.bc._lock:
                env.bc.submit_block(mine_instant(env.bc, env.miner.address))
    threading.Thread(target=miner, daemon=True).start()

    def wallet_file(w, name):
        p = tmp_path / name
        p.write_text(json.dumps({"address": w.address, "public_key_hex": w.public_key_hex, "private_key_hex": w.private_key_hex}))
        return str(p)

    class L:
        pass
    L.env, L.url, L.alice = env, f"http://127.0.0.1:{server.server_port}", wallet_file(env.alice, "alice.json")
    L.bob_file = wallet_file(env.bob, "bob.json")
    yield L
    stop.set(); server.shutdown()


def tool(live, *args, expect=0):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([sys.executable, os.path.join(HERE, "tools", "token_deploy.py"), *args], capture_output=True, text=True,
                       cwd=os.path.dirname(live.alice), env=env, timeout=120)
    assert r.returncode == expect, (args, r.stdout[-800:], r.stderr[-800:])
    return r.stdout


def tokens(live):
    with live.env.bc._lock:
        return dict(live.env.bc.assets.t["tokens"])


def balance(live, tid, addr):
    with live.env.bc._lock:
        return live.env.bc.assets.t["bal"].get(f"{tid}:{addr}", live.env.bc.assets.t["bal"].get((tid, addr), 0))


def test_deploy_a_fixed_supply_token_and_send_some(live):
    out = tool(live, "create", "--wallet", live.alice, "--node", live.url, "--name", "My Token", "--symbol", "mtk", "--supply", "1000000",
               "--decimals", "8", "--yes")
    assert "Token deployed" in out
    (tid, t), = tokens(live).items()
    assert t["symbol"] == "MTK" and t["name"] == "My Token" and t["decimals"] == 8 and t["supply"] == 1_000_000 * 10 ** 8
    assert t["creator"] == live.env.alice.address and t["mintable"] is False and t["max_supply"] == t["supply"]
    assert tid in out
    bob = live.env.bob.address
    out = tool(live, "transfer", "MTK", "--to", bob, "--amount", "250.5", "--wallet", live.alice, "--node", live.url, "--yes")
    assert "submitted" in out
    time.sleep(2)
    info = tool(live, "info", tid, "--node", live.url)
    assert "My Token (MTK)" in info and "fixed supply" in info and "1,000,000" in info and bob in info and "250.5" in info
    assert tid in tool(live, "list", "--node", live.url, "--creator", live.env.alice.address)


def test_mintable_token_with_a_cyrillic_name(live):
    tool(live, "create", "--wallet", live.alice, "--node", live.url, "--name", "Орион Монета", "--symbol", "ORN", "--supply", "1000",
         "--decimals", "2", "--mintable", "--max-supply", "5000", "--uri", "https://example.org/orn.json", "--yes")
    (tid, t), = tokens(live).items()
    assert t["name"] == "Орион Монета" and t["supply"] == 100000 and t["max_supply"] == 500000 and t["mintable"] and t["uri"].startswith("https://")
    tool(live, "mint", "ORN", "--to", live.env.bob.address, "--amount", "1.5", "--wallet", live.alice, "--node", live.url, "--yes")
    time.sleep(2)
    assert tokens(live)[tid]["supply"] == 100150
    # only the creator can mint
    out = tool(live, "mint", "ORN", "--to", live.env.bob.address, "--amount", "1", "--wallet", live.bob_file, "--node", live.url, "--yes", expect=1)
    assert "only the creator can mint" in out


def test_dry_run_sends_nothing_and_shows_the_transaction(live):
    out = tool(live, "create", "--wallet", live.alice, "--node", live.url, "--name", "Dry", "--symbol", "DRY", "--supply", "5", "--dry-run")
    assert "dry run" in out and '"symbol":"DRY"' in out and '"supply":500000000' in out
    time.sleep(1.5)
    assert tokens(live) == {}


@pytest.mark.parametrize("args,message", [
    (["--name", "Bad", "--symbol", "BAD-1", "--supply", "1"], "Invalid symbol"),
    (["--name", "Bad", "--symbol", "TOOLONGSYM", "--supply", "1"], "Invalid symbol"),
    (["--name", " Bad", "--symbol", "BAD", "--supply", "1"], "Invalid name"),
    (["--name", "Bad", "--symbol", "BAD", "--supply", "0"], "needs a positive supply"),
    (["--name", "Bad", "--symbol", "BAD", "--supply", "1.123456789"], "decimal place"),
    (["--name", "Bad", "--symbol", "BAD", "--supply", "1", "--decimals", "19"], "decimals must be"),
    (["--name", "Bad", "--symbol", "BAD", "--supply", "10", "--max-supply", "20"], "--max-supply only makes sense"),
    (["--name", "Bad", "--symbol", "BAD", "--supply", "10", "--mintable", "--max-supply", "5"], "max-supply must be"),
    (["--name", "Bad", "--symbol", "BAD", "--supply", "1", "--uri", "ftp://x"], "Invalid uri"),
    (["--name", "Bad", "--symbol", "BAD", "--supply", "-5"], "must not be negative"),
])
def test_bad_input_is_refused_before_anything_is_sent(live, args, message):
    out = tool(live, "create", "--wallet", live.alice, "--node", live.url, "--yes", *args, expect=1)
    assert message in out
    time.sleep(1.2)
    assert tokens(live) == {}


def test_tokens_that_are_not_active_yet_explain_when_they_start(live, monkeypatch):
    monkeypatch.setattr(C, "ASSETS_ACTIVATION_HEIGHT", live.env.bc.height + 500)     # the live node reads the constant on every call
    out = tool(live, "create", "--wallet", live.alice, "--node", live.url, "--name", "Early", "--symbol", "ERLY", "--supply", "1", "--yes", expect=1)
    assert "not active yet" in out and "switch on at block" in out
    assert tokens(live) == {}


def test_unreachable_node_and_unknown_token_are_clear(live):
    out = tool(live, "create", "--wallet", live.alice, "--node", "http://127.0.0.1:9", "--name", "X", "--symbol", "X", "--supply", "1", "--yes", expect=1)
    assert "cannot read the node" in out
    assert "no token 'NOPE'" in tool(live, "info", "NOPE", "--node", live.url, expect=1)
