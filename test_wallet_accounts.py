"""24-word seeds, further accounts of one seed, and `cli.py rotate` (docs/25-post-quantum.md)."""
import hashlib, json, os, sys
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
import cli
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest
from artcoin.wallet.wallet import Wallet
from artcoin.wallet.rotate import child_wallet_path, plan_sweep

BASE = "http://testnode:5001"


def test_account_zero_is_the_original_key_and_old_phrases_still_restore():
    ent = bytes(range(16))
    old_priv = hashlib.sha256(ent + b"ARTCOIN-V2-SEED").digest()       # the formula every wallet before this release used
    w = Wallet("a", _entropy=ent)
    assert w.private_key_hex == old_priv.hex() and w.account == 0
    assert Wallet.from_seed_phrase("a", w.seed_phrase, scheme="v2").address == w.address
    assert len(w.seed_phrase.split()) == 12


def test_24_word_wallets_roundtrip():
    w = Wallet("a", words=24)
    assert len(w.seed_phrase.split()) == 24 and len(w._entropy) == 32
    r = Wallet.from_seed_phrase("a", w.seed_phrase)
    assert (r.address, r.private_key_hex) == (w.address, w.private_key_hex)
    with pytest.raises(ValueError):
        Wallet("a", words=18)


def test_accounts_are_distinct_stable_and_need_a_seed():
    w = Wallet("a", words=24)
    a1, a2 = w.derive_account(1), w.derive_account(2)
    assert len({w.address, a1.address, a2.address}) == 3
    assert Wallet.from_seed_phrase("x", w.seed_phrase, account=1).address == a1.address       # the phrase alone restores it
    assert a1.derive_account(2).address == a2.address                                          # same seed, any account -> same result
    bare = Wallet.from_private_key("b", w.private_key_hex)
    with pytest.raises(ValueError):
        bare.derive_account(1)
    with pytest.raises(ValueError):
        w.derive_account(2 ** 32)


@pytest.mark.parametrize("pw", ["", "correct horse battery"])
def test_account_survives_save_and_load(tmp_path, pw):
    w = Wallet("a", words=24)
    a1 = w.derive_account(1)
    f = str(tmp_path / "w.json"); a1.save(f, pw)
    r = Wallet.load(f, pw)
    assert r.account == 1 and r.address == a1.address and r.seed_phrase == w.seed_phrase
    assert r.derive_account(2).address == w.derive_account(2).address
    # account 0 files carry no extra key (byte-compatible with older releases)
    g = str(tmp_path / "w0.json"); w.save(g, pw)
    assert "account" not in json.load(open(g))


def test_plan_sweep_moves_everything_but_the_fee():
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("miner", words=24)
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    child = w.derive_account(1)
    bal = bc.get_balance(w.address)
    tx = plan_sweep(w, child.address, bal, bc)
    assert tx.amount + tx.fee == bal and tx.fee >= tx.calc_min_fee()
    ok, msg = bc.add_transaction(tx)
    assert ok, msg
    assert bc.submit_block(mine_instant(bc, Wallet("other").address))[0]
    assert bc.get_balance(child.address) == tx.amount
    assert bc.get_balance(w.address) == 0
    with pytest.raises(ValueError):
        plan_sweep(w, child.address, 0, bc)


@pytest.fixture
def node(tmp_path, monkeypatch):
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("miner", words=24)
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), {"active": False}, testnet=True)
    app.config["TESTING"] = True
    client = app.test_client()

    def fake_http(method, url, data=None, timeout=15):
        if not url.startswith(BASE):
            return 0, {"error": "connection refused"}
        path = url[len(BASE):]
        r = client.get(path) if method == "GET" else client.post(path, json=data)
        return r.status_code, r.get_json() or {}
    monkeypatch.setattr(cli, "_http_json", fake_http)
    wf = str(tmp_path / "w.json"); w.save(wf)
    return bc, w, wf


def test_cli_rotate_writes_the_new_wallet_first_and_moves_the_funds(node, capsys):
    bc, w, wf = node
    before = bc.get_balance(w.address)
    cli.cmd_rotate(wf, "", None, False, True, BASE)
    out = capsys.readouterr().out
    assert "accepted" in out
    cf = child_wallet_path(wf, 1)
    child = Wallet.load(cf, "")
    assert child.address == w.derive_account(1).address and child.account == 1
    assert bc.submit_block(mine_instant(bc, Wallet("other").address))[0]
    assert bc.get_balance(w.address) == 0 and bc.get_balance(child.address) > 0
    assert bc.get_balance(child.address) <= before
    # the next rotation goes from account 1 to account 2
    cli.cmd_rotate(cf, "", None, False, True, BASE)
    assert "accepted" in capsys.readouterr().out
    assert os.path.exists(child_wallet_path(cf, 2))


def test_cli_rotate_refuses_a_wallet_without_seed_and_a_foreign_file(node, tmp_path, capsys):
    bc, w, wf = node
    bare = Wallet.from_private_key("b", w.private_key_hex); bf = str(tmp_path / "bare.json"); bare.save(bf)
    cli.cmd_rotate(bf, "", None, False, True, BASE)
    assert "no seed phrase" in capsys.readouterr().out
    other = Wallet("o"); other.save(child_wallet_path(wf, 1))                  # somebody else's file where account 1 would go
    cli.cmd_rotate(wf, "", None, False, True, BASE)
    assert "different wallet" in capsys.readouterr().out and bc.pending_tx == []
