"""The assets REST endpoints and command line client against a real HTTP node (regtest chain)."""
import io
import os
import sys
import threading
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.assets_cli import fmt_units, main as cli, parse_art, parse_units
from artcoin.network.node import create_node
from test_assets import Env, URI


@pytest.fixture
def srv(tmp_path):
    e = Env()
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    server = make_server("127.0.0.1", 0, app, threaded=True)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    wallets = {}
    for name, w in (("alice", e.alice), ("bob", e.bob), ("carol", e.carol)):
        path = str(tmp_path / f"{name}.json")
        w.save(path)
        wallets[name] = path
    yield e, f"http://127.0.0.1:{server.server_port}", wallets
    server.shutdown()


def run(url, wallet, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = cli(["--node", url] + (["--wallet", wallet] if wallet else []) + list(args))
    return code, buf.getvalue()


def test_amount_parsing_and_formatting():
    assert parse_art("2.5") == 250_000_000 and parse_art("0.00000001") == 1
    with pytest.raises(SystemExit):
        parse_art("0.000000001")
    with pytest.raises(SystemExit):
        parse_art("-1")
    assert parse_units("12.5", 2, False) == 1250 and parse_units("7", 0, False) == 7 and parse_units("42", 2, True) == 42
    with pytest.raises(SystemExit):
        parse_units("1.234", 2, False)
    assert fmt_units(1250, 2) == "12.5" and fmt_units(5, 3) == "0.005" and fmt_units(1000, 2) == "10"


def test_full_flow_through_http_and_the_cli(srv):
    e, url, w = srv
    code, _ = run(url, w["alice"], "token-create", "Gold", "GLD", "--decimals", "2", "--supply", "1000", "--mintable")
    assert code == 0
    e.step([])
    gld = list(e.bc.assets.t["tokens"])[0]
    assert e.bc.assets.bal(gld, e.alice.address) == 100_000                      # 1000.00 whole tokens

    code, text = run(url, "", "tokens")
    assert code == 0 and "GLD" in text and "supply 1000" in text
    assert run(url, w["alice"], "token-transfer", gld, e.bob.address, "250.5")[0] == 0
    e.step([])
    assert e.bc.assets.bal(gld, e.bob.address) == 25_050
    _, text = run(url, "", "balance", e.bob.address)
    assert "250.5" in text

    # refused by the node (the CLI prints the reason and exits non-zero)
    code, text = run(url, w["bob"], "token-transfer", gld, e.alice.address, "99999")
    assert code == 1 and "REFUSED" in text and "Insufficient" in text

    # collection, item, fixed-price sale
    assert run(url, w["bob"], "collection-create", "Gallery", "GAL", "--royalty-bps", "300")[0] == 0
    e.step([])
    col = list(e.bc.assets.t["collections"])[0]
    assert run(url, w["bob"], "item-mint", col, e.bob.address, URI)[0] == 0
    e.step([])
    assert run(url, w["bob"], "list-item", col, "1", "5")[0] == 0
    e.step([])
    lid = list(e.bc.assets.t["listings"])[0]
    _, text = run(url, "", "listings")
    assert lid in text and "5 ART" in text
    before = e.art(e.bob)
    assert run(url, w["carol"], "buy", lid)[0] == 0
    e.step([])
    assert e.bc.assets.t["items"][f"{col}:1"]["owner"] == e.carol.address
    # price - 1 % protocol fee; the 3 % royalty goes to the collection creator, who is the seller himself
    assert e.art(e.bob) - before == 5 * 10 ** 8 - 5 * 10 ** 6

    # order book and pool
    assert run(url, w["alice"], "order", gld, "sell", "2", "100")[0] == 0
    e.step([])
    _, text = run(url, "", "book", gld)
    assert "ask" in text and "2" in text
    assert run(url, w["bob"], "order", gld, "buy", "2", "40")[0] == 0
    e.step([])
    assert e.bc.assets.bal(gld, e.bob.address) == 25_050 + 4_000
    assert run(url, w["alice"], "pool-create", gld, "100", "20")[0] == 0
    e.step([])
    code, text = run(url, "", "quote", gld, "buy", "1")
    assert code == 0 and "you receive" in text
    assert run(url, w["carol"], "swap", gld, "buy", "1")[0] == 0
    e.step([])
    assert e.bc.assets.bal(gld, e.carol.address) > 0
    _, text = run(url, "", "pools")
    assert "GLD" in text


def test_rest_formats_and_errors(srv):
    import requests
    e, url, w = srv
    run(url, w["alice"], "token-create", "Big", "BIG", "--decimals", "18", "--supply", "1000000000000")
    e.step([])
    tid = list(e.bc.assets.t["tokens"])[0]
    t = requests.get(f"{url}/token/{tid}").json()
    assert t["supply"] == str(10 ** 12 * 10 ** 18) and isinstance(t["supply"], str)   # beyond 2^53: a string
    assert requests.get(f"{url}/token/nope").status_code == 404
    assert requests.get(f"{url}/amm/quote?asset={tid}&dir=buy&amount_in=1").status_code == 404
    s = requests.get(f"{url}/assets/stats").json()
    assert s["active"] is True and s["counts"]["tokens"] == 1
    p = requests.get(f"{url}/assets/params").json()
    assert p["TOKEN_CREATE_FEE"] == 0 and p["MAX_TOKEN_SUPPLY"] == str(10 ** 30)


def test_tokens_sorting_and_market_facts(srv):
    import requests
    e, url, w = srv
    run(url, w["alice"], "token-create", "Gold", "GLD", "--decimals", "2", "--supply", "1000")
    run(url, w["bob"], "token-create", "Fake Gold", "GLD", "--decimals", "2", "--supply", "1000")
    run(url, w["carol"], "token-create", "Silver", "SLV", "--decimals", "0", "--supply", "500")
    e.step([])
    ids = {t["name"]: k for k, t in e.bc.assets.t["tokens"].items()}
    gld, fake, slv = ids["Gold"], ids["Fake Gold"], ids["Silver"]
    assert run(url, w["alice"], "token-transfer", gld, e.bob.address, "10")[0] == 0
    assert run(url, w["alice"], "token-transfer", gld, e.carol.address, "10")[0] == 0
    assert run(url, w["carol"], "pool-create", slv, "100", "200")[0] == 0      # 100 SLV + 200 ART
    assert run(url, w["bob"], "pool-create", fake, "100", "5")[0] == 0         # a thin pool: 5 ART
    e.step([])

    def get(sort):
        d = requests.get(f"{url}/tokens?sort={sort}").json()
        return d, {t["id"]: t for t in d["tokens"]}

    d, by = get("holders")
    assert d["tokens"][0]["id"] == gld and by[gld]["holders"] == 3
    assert by[gld]["same_symbol"] == 1 and by[fake]["same_symbol"] == 1 and by[slv]["same_symbol"] == 0
    assert by[gld]["liquidity"] == 0 and by[gld]["price"] is None and by[gld]["market_cap"] is None
    d, by = get("liquidity")
    assert [t["id"] for t in d["tokens"]][:2] == [slv, fake]
    assert by[slv]["liquidity"] == 200 * 10 ** 8 and by[slv]["price"] == 2 * 10 ** 8
    assert by[slv]["market_cap"] == str(500 * 2 * 10 ** 8)                       # 500 SLV at 2 ART
    assert by[fake]["market_cap"] is None                                        # 5 ART is below the threshold
    d, _ = get("market_cap")
    assert d["tokens"][0]["id"] == slv
    assert requests.get(f"{url}/tokens?sort=volume").status_code == 400
    assert requests.get(f"{url}/tokens").json()["sort"] == "newest"


def test_encrypted_wallet_file(srv, tmp_path, monkeypatch):
    """`cli.py wallet` encrypts by default; the assets CLI opens such a file with ARTCOIN_PASSPHRASE."""
    e, url, w = srv
    enc = str(tmp_path / "enc.json")
    e.alice.save(enc, "correct horse")
    monkeypatch.setenv("ARTCOIN_PASSPHRASE", "correct horse")
    assert run(url, enc, "token-create", "Locked", "LCK", "--supply", "10")[0] == 0
    e.step([])
    assert any(t["symbol"] == "LCK" for t in e.bc.assets.t["tokens"].values())
    monkeypatch.setenv("ARTCOIN_PASSPHRASE", "wrong")
    with pytest.raises(SystemExit, match="wrong passphrase"):
        run(url, enc, "token-create", "Locked2", "LC2", "--supply", "10")


def test_fair_mint_commands_and_app_fee(srv):
    import requests
    e, url, w = srv
    code, text = run(url, w["alice"], "fair-create", "Fair", "FAIR", "1000", "4", "--price", "1", "--per-tx", "2",
                     "--pool-tokens", "1000", "--pool-bps", "5000", "--premine", "500")
    assert code == 0 and "token id:" in text
    e.step([])
    tid = text.split("token id: ")[1].split()[0]
    code, text = run(url, "", "fairs")
    assert code == 0 and "FAIR" in text and "0/4 lots" in text
    app = e.carol.address
    before = e.bc.get_balance(app)
    for _ in range(2):
        assert run(url, w["bob"], "--app-fee", app, "0.5", "fair-mint", tid, "2")[0] == 0
        e.step([])
    assert e.bc.get_balance(app) - before == 10 ** 8
    f = requests.get(f"{url}/fair/{tid}").json()
    assert f["fair"]["status"] == "done" and f["pool"]["token"] == "1000" and f["fair"]["minters"] == 1
    assert requests.get(f"{url}/fair/{tid}/minted/{e.bob.address}").json()["minted"] == 4
    with pytest.raises(SystemExit, match="fair mint is done"):
        run(url, w["bob"], "fair-mint", tid, "1")
