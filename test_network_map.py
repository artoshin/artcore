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
