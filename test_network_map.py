"""/network/map: per-country counts only, never an IP address."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from artcoin.network.geo import GeoTracker, CENTROIDS


def fake_lookup(ip):
    return {"149.28.21.138": "JP", "66.181.186.116": "MN", "8.8.8.8": "US"}.get(ip)


def test_snapshot_counts_by_country_and_hides_ips():
    g = GeoTracker(lookup=fake_lookup)
    for _ in range(3):
        g.seen("miner", "66.181.186.116")          # the same miner three times counts once
    g.seen("miner", "8.8.8.8")
    g.seen("validator", "66.181.186.116")
    g.seen("validator", "10.0.0.5")
    snap = g.snapshot(["149.28.21.138", "127.0.0.1"])
    rows = {r["cc"]: r for r in snap["countries"]}
    assert rows["MN"]["miners"] == 1 and rows["MN"]["validators"] == 1
    assert rows["US"]["miners"] == 1 and rows["JP"]["nodes"] == 1
    assert rows["LOCAL"]["nodes"] == 1 and rows["LOCAL"]["validators"] == 1
    assert [rows["MN"]["lat"], rows["MN"]["lon"]] == CENTROIDS["MN"]
    assert snap["totals"] == {"nodes": 2, "miners": 2, "validators": 2} and snap["geo"] is True
    text = json.dumps(snap)
    for ip in ("66.181.186.116", "8.8.8.8", "149.28.21.138", "10.0.0.5"):
        assert ip not in text


def test_without_a_geoip_database():
    g = GeoTracker(lookup=False)
    g.seen("miner", "8.8.8.8")
    snap = g.snapshot(["1.2.3.4"])
    assert snap["geo"] is False and snap["totals"]["miners"] == 1 and snap["countries"][0]["cc"] == "??"


def test_endpoint_is_public_and_counts_miners():
    from artcoin.core.regtest import RegtestConfig
    from artcoin.core.blockchain import Blockchain
    from artcoin.network.node import _build_rest
    from artcoin.wallet.wallet import Wallet
    from artcoin.miner.miner import ArtMiner
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("n")
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), {"active": False}, testnet=True)
    app.config["TESTING"] = True
    app.config["GEO"]._lookup = fake_lookup
    c = app.test_client()
    c.get("/mine/candidate?miner=" + w.address, environ_base={"REMOTE_ADDR": "8.8.8.8"})
    r = c.get("/network/map", environ_base={"REMOTE_ADDR": "1.1.1.1"})
    assert r.status_code == 200
    d = r.get_json()
    assert d["totals"]["miners"] == 1 and d["countries"][0]["cc"] == "US"
    assert "8.8.8.8" not in r.get_data(as_text=True)
    assert r.headers.get("Access-Control-Allow-Origin") in (None, "*")


# -- country-to-country edges (P2P "peercc": codes only, never an address) ------------------------------------------------
class _Peer:
    def __init__(self, ip, port=6001):
        self.addr, self.connected, self.handshaked, self.sent = (ip, port), True, True, []

    def send(self, cmd, data):
        self.sent.append((cmd, data))


def _net(peers):
    from artcoin.core.blockchain import Blockchain
    from artcoin.network.p2p import P2PNetwork
    n = P2PNetwork(host="127.0.0.1", port=0, chain_ref=[Blockchain(testnet=True)], testnet=True)
    for p in peers:
        n.peers[f"{p.addr[0]}:{p.addr[1]}"] = p
    n.geo_country = GeoTracker(lookup=fake_lookup).country
    return n


def test_a_node_reports_its_peers_countries_and_never_their_addresses():
    a, b, c = _Peer("149.28.21.138"), _Peer("8.8.8.8"), _Peer("10.1.2.3")
    n = _net([a, b, c])
    n.report_countries(force=True)
    for p in (a, b, c):
        assert p.sent == [("peercc", {"ccs": ["JP", "US"]})]          # LOCAL / unknown peers are left out
        assert "149.28" not in json.dumps(p.sent) and "8.8.8.8" not in json.dumps(p.sent)
    n.report_countries()                                               # rate limited
    assert len(a.sent) == 1


def test_reports_become_country_edges():
    mn, us = _Peer("66.181.186.116"), _Peer("8.8.8.8")
    n = _net([mn, us])
    n._on_peercc(mn, {"ccs": ["JP", "DE", "MN", "xx", 5, "LOCAL"]})  # junk and the reporter's own country are dropped
    n._on_peercc(us, {"ccs": ["JP"]})
    edges = {(e["a"], e["b"]): e["n"] for e in n.country_edges()}
    assert edges == {("DE", "MN"): 1, ("JP", "MN"): 1, ("JP", "US"): 1}
    assert "66.181" not in json.dumps(n.country_edges())
    n._on_disconnect(mn)
    assert {(e["a"], e["b"]) for e in n.country_edges()} == {("JP", "US")}


def test_peercc_report_is_bounded_and_expires():
    p = _Peer("66.181.186.116")
    n = _net([p])
    n._on_peercc(p, {"ccs": ["US"] * 500 + ["DE"]})
    assert n.peer_ccs["66.181.186.116:6001"][0] == ["US"]                # only the first PEERCC_MAX entries are read
    n.peer_ccs["66.181.186.116:6001"] = (["US"], 0)                     # very old report
    assert n.country_edges() == [] and not n.peer_ccs


def test_geo_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("ARTCOIN_NO_GEO", "1")
    assert GeoTracker().enabled is False


def test_endpoint_has_edges():
    from artcoin.core.regtest import RegtestConfig
    from artcoin.core.blockchain import Blockchain
    from artcoin.network.node import _build_rest
    from artcoin.wallet.wallet import Wallet
    from artcoin.miner.miner import ArtMiner
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("n")
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), {"active": False}, testnet=True)
    assert app.test_client().get("/network/map").get_json()["edges"] == []
