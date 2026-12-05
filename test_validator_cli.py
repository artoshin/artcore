"""Validator CLI reads the chain's REAL requirements (era-dependent) from the
node instead of hard-coded constants (it used to always select 10 NFTs and show
'1024 ART', so registering in era 1+ -- 20+ NFTs -- or on testnet was wrong)."""
import sys, os, builtins
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from artcoin.wallet.wallet import Wallet
import artcoin.validator.standalone as S

ART = S.ARTOSHI


def _nfts(n, boost_start=1):
    return [{"nft_id": f"nft{i:03d}", "rarity": "Common", "art_score": 0.5,
             "boost_pct": boost_start + i, "staked_to": None} for i in range(n)]


class FakeNode:
    def __init__(self, req, nfts, balance_art):
        self.req, self.nfts, self.bal, self.posts = req, nfts, balance_art, []
    def __call__(self, node, path, method="GET", data=None, timeout=10):
        if method == "POST":
            self.posts.append((path, data)); return {"ok": True, "msg": "registered"}
        if path == "/validator/requirements":
            return self.req if self.req is not None else {}
        if path.startswith("/address/"):
            return {"balance": int(self.bal * ART), "nfts": self.nfts, "nonce": 0,
                    "chain_id": "testchain", "validator": None, "pending_rewards": {}}
        if path == "/stats":
            return {"validator_phase": True}
        return {}


@pytest.fixture
def wallet_file(tmp_path):
    w = Wallet("v"); p = str(tmp_path / "w.json"); w.save(p); return p


def _run(monkeypatch, fake, wallet_file, answer="y"):
    monkeypatch.setattr(S, "api", fake)
    monkeypatch.setattr(builtins, "input", lambda *_: answer)
    S.cmd_register("http://x", wallet_file)


ERA1 = {"nft_required": 20, "nft_burn": 10, "nft_lock": 10, "stake_required": 2048.0,
        "era": 1, "burn_art": 10.0}
TESTNET0 = {"nft_required": 20, "nft_burn": 10, "nft_lock": 10, "stake_required": 10.0,
            "era": 0, "burn_art": 10.0}


def test_registration_locks_the_best_10_burns_10_and_is_a_signed_tx(monkeypatch, wallet_file):
    import json
    fake = FakeNode(ERA1, _nfts(25), 3000)
    _run(monkeypatch, fake, wallet_file)
    (path, tx), = fake.posts
    assert path == "/tx/receive" and tx["tx_type"] == "validator_register"
    assert tx["amount"] == 10 * ART and tx["signature"] and tx["chain_id"] == "testchain"
    body = json.loads(tx["memo"])
    assert len(body["lock"]) == 10 and len(body["burn"]) == 10
    assert body["lock"][0] == "nft024"                   # the boost comes from the best NFTs
    assert set(body["lock"]).isdisjoint(body["burn"])
    assert set(body["burn"]) == {f"nft{i:03d}" for i in range(10)}   # the weakest are burned
    assert S.tx_hash_of(tx)                              # same hash rule as the node


def test_not_enough_nfts_for_the_era_does_not_post(monkeypatch, wallet_file, capsys):
    fake = FakeNode(ERA1, _nfts(19), 3000)
    _run(monkeypatch, fake, wallet_file)
    assert fake.posts == [] and "19/20" in capsys.readouterr().out


def test_not_enough_art_for_stake_plus_burn_does_not_post(monkeypatch, wallet_file, capsys):
    fake = FakeNode(ERA1, _nfts(20), 2050)                # needs 2048 + 10
    _run(monkeypatch, fake, wallet_file)
    assert fake.posts == [] and "Insufficient ART" in capsys.readouterr().out


def test_testnet_requirement_is_not_the_hardcoded_1024(monkeypatch, wallet_file):
    fake = FakeNode(TESTNET0, _nfts(20), 25)              # 25 ART is plenty on testnet
    _run(monkeypatch, fake, wallet_file)
    assert len(fake.posts) == 1


def test_staked_nfts_are_not_counted_or_burned(monkeypatch, wallet_file, capsys):
    nfts = _nfts(20); nfts[0]["staked_to"] = "ART1other"
    fake = FakeNode(TESTNET0, nfts, 25)
    _run(monkeypatch, fake, wallet_file)
    assert fake.posts == [] and "19/20" in capsys.readouterr().out


def test_cancel_posts_nothing(monkeypatch, wallet_file):
    fake = FakeNode(TESTNET0, _nfts(20), 25)
    _run(monkeypatch, fake, wallet_file, answer="n")
    assert fake.posts == []


def test_old_node_without_endpoint_falls_back_with_warning(monkeypatch, wallet_file, capsys):
    fake = FakeNode(None, _nfts(20), 2000)
    _run(monkeypatch, fake, wallet_file)
    out = capsys.readouterr().out
    assert len(fake.posts) == 1 and "built-in" in out


def test_status_shows_requirements_from_node(monkeypatch, wallet_file, capsys):
    fake = FakeNode(ERA1, _nfts(5), 100)
    monkeypatch.setattr(S, "api", fake)
    S.cmd_status("http://x", wallet_file)
    out = capsys.readouterr().out
    assert "era 1" in out and "2048 ART stake" in out
    assert "10 NFT (burned" in out and "10 NFT (locked" in out
    assert "15 more needed" in out
