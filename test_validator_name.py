"""Validators can register under a display name (e.g. a company). Names are
unique (look-alikes included), set once, signed, persisted and shown by the API."""
import sys, os, time, builtins
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant, do_action
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest
from artcoin.validator.registry import (ValidatorInfo, ValidatorRegistry,
                                        validate_validator_name)
from artcoin.wallet.wallet import Wallet
import artcoin.validator.standalone as S
import test_validator_lifecycle as T


# -- name rules ----------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("Harbor Bank",            "Harbor Bank"),
    ("  Acme   Corp  ",        "Acme Corp"),            # trimmed + collapsed
    ("Орион Банк",            "Орион Банк"),          # Cyrillic is fine on its own
    ("Северный банк",              "Северный банк"),
    ("R&D-Labs 2",             "R&D-Labs 2"),
    ("abc",                    "abc"),
])
def test_valid_names(raw, expected):
    assert validate_validator_name(raw) == (True, expected)


@pytest.mark.parametrize("raw", [
    "ab", "x" * 33, "", "   ",                         # length
    "-Acme", "Acme-", ".Acme",                         # must start/end alphanumeric
    "<b>Acme</b>", "Acme\x00Corp", "Acme\tCorp\n\x07", "a;b'c\"d<",   # markup/control chars
    "ART1c302f0add13c74a438c992b1c699c3b300266aad",    # looks like an (earlier-format) address
    "ART176f0d8071f0f95ca75f473b2b7fe0987342e6e3fa36fc43d49ce3db58383f858b8a4183b",  # a real address
    "art1fake",
    "G\u043e\u043egle",                                # Latin G + Cyrillic o-o: homoglyph attack
    "ArtCoin", "ARTCOIN Foundation", "Official", "admin", "Genesis", "team",   # reserved
    123, None, ["x"],
])
def test_invalid_names(raw):
    ok, _ = validate_validator_name(raw)
    assert not ok


# -- registry: uniqueness, set-once, persistence --------------------------------

def _reg_with(name, addr="V1", exited=False):
    reg = ValidatorRegistry()
    reg.validators[addr] = ValidatorInfo(address=addr, stake=10.0, name=name, exited=exited)
    return reg


def test_lookalike_names_are_taken():
    reg = _reg_with("Acme Corp")
    for dup in ("acme corp", "ACME-CORP", "Acme_Corp", "acme.corp", "  Acme  Corp "):
        ok, msg = reg._check_name(dup, "V2")
        assert not ok and "taken" in msg, dup
    assert reg._check_name("Acme Corporation", "V2")[0]     # different name is fine


def test_name_is_free_again_after_the_validator_exits():
    reg = _reg_with("Acme Corp", exited=True)
    assert reg._check_name("Acme Corp", "V2")[0]


def test_set_name_only_once_and_only_if_unique():
    reg = _reg_with("", "V1"); reg.validators["V2"] = ValidatorInfo(address="V2", stake=10.0, name="Taken Co")
    assert reg.set_name("V1", "Taken Co")[0] is False                  # duplicate
    assert reg.set_name("NOBODY", "Fresh Name")[0] is False            # not a validator
    assert reg.set_name("V1", "Fresh Name") == (True, "Validator name set to 'Fresh Name'")
    ok, msg = reg.set_name("V1", "Another Name")
    assert not ok and "cannot be changed" in msg
    assert reg.validators["V1"].name == "Fresh Name"


def test_old_snapshots_without_name_still_load():
    d = ValidatorInfo(address="V", stake=1.0).to_dict(); d.pop("name")
    assert ValidatorInfo.from_dict(d).name == ""
    assert ValidatorInfo.from_dict(ValidatorInfo(address="V", stake=1.0, name="Z Co").to_dict()).name == "Z Co"


# -- chain level -----------------------------------------------------------------

def _chain():
    """Validator phase reached AND the miner holds >= 20 real NFTs (one minted per block)."""
    bc, w = T._chain_at_validator_phase()
    for _ in range(16):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    return bc, w


def _split(bc, w):
    ids = [n.nft_id for n in bc.get_nfts(w.address)]
    return ids[:10], ids[10:20]


def _register_tx(bc, w, name=""):
    burn, lock = _split(bc, w)
    return w.validator_register_tx(bc, burn, lock, name=name)


def _two_funded_wallets():
    bc, w1 = _chain()
    w2 = Wallet("second")
    for _ in range(22):                                   # w2 mines -> NFTs + ART
        assert bc.submit_block(mine_instant(bc, w2.address))[0]
    return bc, w1, w2


def test_register_with_name_and_duplicate_is_rejected_without_burning():
    bc, w1, w2 = _two_funded_wallets()
    ok, msg = do_action(bc, w1.address, _register_tx(bc, w1, "  Harbor   Bank "))
    assert ok, msg
    assert bc.registry.validators[w1.address].name == "Harbor Bank"

    nfts_before = len(bc.get_nfts(w2.address))
    ok, msg = bc.add_transaction(_register_tx(bc, w2, "harbor-bank"))   # look-alike
    assert not ok and "taken" in msg
    assert w2.address not in bc.registry.validators        # not registered
    assert len(bc.get_nfts(w2.address)) == nfts_before     # NFTs NOT burned
    assert do_action(bc, w1.address, _register_tx(bc, w2, "Other Co"))[0]


def test_register_without_name_still_works():
    bc, w1, w2 = _two_funded_wallets()
    assert do_action(bc, w1.address, _register_tx(bc, w1))[0]
    assert bc.registry.validators[w1.address].name == ""


def test_name_survives_restart_via_sqlite(tmp_path):
    RegtestConfig.apply()
    db = str(tmp_path / "c.db")
    bc = Blockchain(testnet=True, db_path=db); w = Wallet("m")
    for _ in range(24):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert do_action(bc, w.address, _register_tx(bc, w, "Persisted Co"))[0]
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    bc.close()
    assert Blockchain.open_db(db, testnet=True).registry.validators[w.address].name == "Persisted Co"


# -- REST + CLI ---------------------------------------------------------------------

@pytest.fixture
def rest():
    bc, w = _chain()
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False),
                         {"active": False}, testnet=True)
    app.config["TESTING"] = True
    return app.test_client(), bc, w


def _post(client, tx):
    return client.post("/tx/receive", json=tx.to_dict()).get_json()


def test_rest_register_with_signed_name_appears_in_validators(rest):
    client, bc, w = rest
    assert _post(client, _register_tx(bc, w, "River Bank"))["ok"]
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    vals = client.get("/validators").get_json()["validators"]
    assert [v["name"] for v in vals] == ["River Bank"]
    assert 0.0 <= vals[0]["commission"] <= 0.5                 # delegators can compare commissions
    assert client.get(f"/address/{w.address}").get_json()["validator"]["name"] == "River Bank"


def test_a_name_cannot_be_injected_after_signing(rest):
    client, bc, w = rest
    tx = _register_tx(bc, w, "Real Name")
    d = tx.to_dict()
    d["memo"] = d["memo"].replace("Real Name", "Injected Nm")   # same length, changed after signing
    r = client.post("/tx/receive", json=d).get_json()
    assert not r["ok"]
    assert w.address not in bc.registry.validators


def test_rest_set_name_once(rest):
    client, bc, w = rest
    assert _post(client, _register_tx(bc, w))["ok"]
    assert bc.submit_block(mine_instant(bc, w.address))[0]

    def set_name(n):
        r = _post(client, w.validator_name_tx(bc, n))
        if r["ok"]:
            assert bc.submit_block(mine_instant(bc, w.address))[0]
        return r
    assert set_name("<script>x</script>")["ok"] is False        # markup rejected
    assert set_name("Trade Bank")["ok"] is True
    assert set_name("Other Name")["ok"] is False                # set-once
    assert bc.registry.validators[w.address].name == "Trade Bank"


def test_cli_register_with_name_is_accepted_by_the_node(rest, monkeypatch):
    """CLI -> /tx/receive end to end: the CLI's own signing code must produce a
    transaction every node accepts."""
    client, bc, w = rest
    import json, tempfile
    wf = os.path.join(tempfile.mkdtemp(), "w.json"); w.save(wf)

    def api(node, path, method="GET", data=None, timeout=10):
        r = client.get(path) if method == "GET" else client.post(path, json=data)
        return r.get_json() or {}
    monkeypatch.setattr(S, "api", api)
    monkeypatch.setattr(builtins, "input", lambda *_: "y")
    S.cmd_register("http://x", wf, name="Savings Bank")
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert bc.registry.validators[w.address].name == "Savings Bank"
