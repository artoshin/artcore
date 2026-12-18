"""A node does not rate-limit programs on its own machine (its validator, miner): on testnet 3 the seed's validator was
refused (429) by its own node, its attestations came too late and the ChainLock stopped. Requests through a reverse
proxy or from a browser are still limited."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig


def _app(monkeypatch, **env):
    from artcoin.network.node import create_node
    from artcoin.wallet.wallet import Wallet
    monkeypatch.setenv("ARTCOIN_READ_RATE", "3 per minute")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    RegtestConfig.apply()
    out = create_node([Blockchain(testnet=True)], set(), Wallet("rl"), None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    c = app.test_client()
    c.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    return c


def test_local_programs_are_not_limited_but_proxied_and_browser_requests_are(monkeypatch):
    c = _app(monkeypatch)
    assert all(c.get("/stats").status_code == 200 for _ in range(10))              # the validator on this machine
    codes = [c.get("/stats", headers={"X-Forwarded-For": "203.0.113.9"}).status_code for _ in range(6)]
    assert 429 in codes                                                              # a visitor through nginx
    c2 = _app(monkeypatch)
    codes = [c2.get("/stats", headers={"Origin": "http://evil.example"}).status_code for _ in range(6)]
    assert 429 in codes                                                              # a web page in a local browser


def test_the_exemption_can_be_turned_off(monkeypatch):
    c = _app(monkeypatch, ARTCOIN_LIMIT_LOCAL="1")
    assert 429 in [c.get("/stats").status_code for _ in range(6)]
