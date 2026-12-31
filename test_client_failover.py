"""Miners and validators keep working when the node they were started against dies:
`--node a,b,c` fails over, found blocks are not lost, attestations still go out."""
import sys, os, json, threading, time, importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(rel, name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, rel))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


def _pays(miner, height):
    """The part of a block template the miner checks before it works on it (test_miner_payout_check.py)."""
    from artcoin.core.models import Transaction, merkle_root
    cb = Transaction(sender="0" * 64, recipient=miner, amount=50, fee=0, nonce=height, tx_type="coinbase")
    return {"miner": miner, "transactions": [cb.to_dict()], "merkle_root": merkle_root([cb.tx_hash()])}


class FakeNode:
    """A tiny HTTP node: /stats, /mine/candidate, /blocks/receive, /attest/todo/<a>, /attest, /address/<a>."""
    def __init__(self, label, height=10, port=0):
        self.label, self.height, self.received, self.attested = label, height, [], []
        outer = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _send(self, obj, code=200):
                b = json.dumps(obj).encode()
                self.send_response(code); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            def do_GET(self):
                if self.path.startswith("/stats"):
                    self._send({"height": outer.height, "node": outer.label, "miner_reward": 2_500_000_000})
                elif self.path.startswith("/mine/candidate"):
                    self._send({"index": outer.height + 1, "previous_hash": "ab" * 32, "timestamp": 1_792_000_000,
                                "difficulty": 0, "node": outer.label, **_pays("ART1x", outer.height + 1)})
                elif self.path.startswith("/attest/todo/"):
                    self._send({"ok": True, "chain_id": "cid", "node": outer.label,
                                "todo": [{"height": outer.height, "hash": "ef" * 32}]})
                elif self.path.startswith("/address/"):
                    self._send({"balance": 123, "node": outer.label})
                else:
                    self._send({"error": "nope"}, 404)
            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/blocks/receive":
                    outer.received.append(body); self._send({"ok": True, "msg": "accepted", "node": outer.label})
                elif self.path == "/attest":
                    outer.attested.append(body); self._send({"ok": True, "node": outer.label})
                else:
                    self._send({"error": "nope"}, 404)
        self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.port = self.srv.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
    def stop(self):
        self.srv.shutdown(); self.srv.server_close()


@pytest.fixture
def two_nodes():
    a, b = FakeNode("A"), FakeNode("B")
    yield a, b
    for n in (a, b):
        try: n.stop()
        except Exception: pass


def test_miner_calls_fail_over_to_the_next_node(two_nodes):
    sa = _load("artcoin/miner/standalone.py", "sa_fo")
    a, b = two_nodes
    nodes = f"{a.url},{b.url}"
    assert sa.get_stats(nodes)["node"] == "A"
    a.stop()                                                      # node A crashes
    assert sa.get_stats(nodes)["node"] == "B"
    assert sa.get_candidate(nodes, "ART1x")["node"] == "B"
    assert sa.submit_block(nodes, {"index": 11, "hash": "h"})["node"] == "B" and b.received
    assert sa.get_balance(nodes, "ART1x")["node"] == "B"
    assert sa.get_stats(nodes)["node"] == "B"                    # sticks to the node that works


def test_miner_recovers_when_all_nodes_are_down_and_one_comes_back(two_nodes):
    sa = _load("artcoin/miner/standalone.py", "sa_fo2")
    a, b = two_nodes
    nodes = f"{a.url},{b.url}"
    pa = a.port
    a.stop(); b.stop()
    with pytest.raises(Exception):
        sa.get_stats(nodes)                                       # everything is down
    a2 = FakeNode("A-again", port=pa)                             # node A is restarted on its old address
    assert sa.get_stats(nodes)["node"] == "A-again"               # a failed round did not poison later calls
    a2.stop()


def test_found_block_is_kept_and_delivered_when_every_node_is_briefly_down(two_nodes):
    sa = _load("artcoin/miner/standalone.py", "sa_fo3")
    a, b = two_nodes
    nodes = f"{a.url},{b.url}"
    pa = a.port
    a.stop(); b.stop()
    pauses, revived = [], []
    def sleeper(sec):
        pauses.append(sec)
        if len(pauses) == 2:                                      # the 2nd time the miner waits, node A restarts
            revived.append(FakeNode("A-again", port=pa))
    resp = sa.submit_with_retry(nodes, {"index": 11, "hash": "h", "nonce": 5}, give_up_secs=30, pause=0.0, sleep=sleeper)
    assert resp and resp["ok"] and len(pauses) >= 2               # kept the block, retried, delivered
    assert revived[0].received and revived[0].received[0]["nonce"] == 5
    revived[0].stop()


def test_found_block_is_dropped_once_the_chain_moved_past_it():
    sa = _load("artcoin/miner/standalone.py", "sa_fo4")
    n = FakeNode("N", height=20)                                  # tip already at 20, our block is #11 -> stale
    # first call: make submit fail, then stats shows the tip moved on
    calls = {"submit": 0}
    real = sa.submit_block
    def failing(url, blk): calls["submit"] += 1; raise ConnectionError("down")
    sa.submit_block = failing
    try:
        assert sa.submit_with_retry(n.url, {"index": 11}, give_up_secs=30, pause=0.0, sleep=lambda s: None) is None
        assert calls["submit"] == 1                               # gave up at once, did not spin
    finally:
        sa.submit_block = real; n.stop()


def test_validator_api_and_attestations_fail_over(two_nodes):
    va = _load("artcoin/validator/standalone.py", "va_fo")
    a, b = two_nodes
    nodes = f"{a.url},{b.url}"
    w = {"address": "ART1" + "0" * 72}
    # attest_once needs a signing wallet: use a real project wallet in the tool's JSON shape
    from artcoin.wallet.wallet import Wallet
    from artcoin.core.regtest import RegtestConfig
    RegtestConfig.apply()
    ww = Wallet("val")
    w = {"address": ww.address, "private_key_hex": ww.private_key_hex, "public_key_hex": ww.public_key_hex}
    assert va.attest_once(nodes, w) == 1 and a.attested and not b.attested      # served by A
    a.stop()                                                                    # A crashes
    b.height = 11
    assert va.attest_once(nodes, w) == 1 and b.attested                         # B takes over: nothing missed
    assert va.api(nodes, "/stats")["node"] == "B"


def test_validator_api_reports_all_nodes_down_without_crashing(two_nodes, capsys):
    va = _load("artcoin/validator/standalone.py", "va_fo2")
    a, b = two_nodes
    nodes = f"{a.url},{b.url}"
    a.stop(); b.stop()
    assert va.api(nodes, "/stats") == {}
    assert "all 2 nodes failed" in capsys.readouterr().out
    assert va.attest_once(nodes, {"address": "ART1x"}) == -1                    # the attest loop just retries


def test_single_node_urls_behave_exactly_as_before(two_nodes):
    sa = _load("artcoin/miner/standalone.py", "sa_fo5")
    va = _load("artcoin/validator/standalone.py", "va_fo3")
    a, _ = two_nodes
    assert sa.node_urls("http://x:1/") == ["http://x:1"] and sa.node_urls(" http://x:1 , http://y:2 ") == ["http://x:1", "http://y:2"]
    assert sa.get_stats(a.url)["node"] == "A" and va.api(a.url, "/stats")["node"] == "A"
