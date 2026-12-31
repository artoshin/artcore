"""Web wallet hardening: the CSP of the page, the headers when the node serves it, the bundled libraries' hashes, pinned dependencies."""
import hashlib
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin import Blockchain
from artcoin.explorer.server import create_explorer

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = open(os.path.join(HERE, "wallet", "artcoin-wallet.html"), encoding="utf-8").read()


def _meta_csp() -> dict:
    m = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)"', HTML)
    assert m, "the wallet page has no CSP"
    return {d.split()[0]: d.split()[1:] for d in (x.strip() for x in m.group(1).split(";")) if d}


def test_page_csp_is_closed_by_default():
    csp = _meta_csp()
    assert csp["default-src"] == ["'none'"] and csp["base-uri"] == ["'none'"] and csp["form-action"] == ["'none'"]
    assert csp["img-src"] == ["data:"] and set(csp["script-src"]) == {"'unsafe-inline'"}      # no eval, no remote scripts
    assert not any("eval" in v for vals in csp.values() for v in vals)
    # (L4) plain http only to this machine; a remote node must be reached over https (the node URL is configurable)
    assert "http:" not in csp["connect-src"] and "https:" in csp["connect-src"] and "http://127.0.0.1:*" in csp["connect-src"]
    assert not re.search(r"<script[^>]+src=|<link[^>]+href=\"http|<iframe|<object|<embed", HTML)  # nothing is loaded from outside


def test_bundled_libraries_match_their_published_hashes():
    for lib in ("elliptic", "crypto-js"):
        m = re.search(r"<script>/\* " + re.escape(lib) + r" [^*]*?sha256 of this bundle: ([0-9a-f]{64}) \*/\n(.*?)</script>", HTML, re.S)
        assert m, lib
        body = m.group(2).rstrip("\n")
        assert hashlib.sha256(body.encode("utf-8")).hexdigest() == m.group(1), f"{lib} bundle changed"


def test_node_serves_the_wallet_with_a_same_origin_policy():
    c = create_explorer([Blockchain(testnet=True)]).test_client()
    r = c.get("/wallet")
    assert r.status_code == 200 and b"ArtCoin" in r.data
    csp = r.headers["Content-Security-Policy"]
    assert "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp and "default-src 'none'" in csp
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_the_wallet_pins_the_real_chain_ids():
    assert "mainnet: '%s'" % Blockchain(testnet=False).chain_id in HTML
    assert "testnet: '%s'" % Blockchain(testnet=True).chain_id in HTML


def test_requirements_are_pinned_exactly_and_hashed():
    req = open(os.path.join(HERE, "requirements.txt")).read()
    for name in ("flask-limiter", "gunicorn"):
        assert re.search(rf"^{name}==\d", req, re.M | re.I), f"{name} is not pinned"
    lock = open(os.path.join(HERE, "requirements.lock")).read()
    assert "--hash=sha256:" in lock and "flask-limiter==" in lock and "gunicorn==" in lock
