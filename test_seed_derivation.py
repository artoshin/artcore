"""Seed phrase -> keys: BIP39 / BIP32 / BIP44 in every wallet, checked against vectors made with an independent library, and the
earlier derivation ("v2") kept for the phrases and files that used it (docs/33-seed-derivation.md)."""
import json
import os
import subprocess
import sys

import pytest

from artcoin.core import rescue
from artcoin.wallet import hd
from artcoin.wallet.wallet import Wallet
from test_standalone_miner import _load_standalone

ROOT = os.path.dirname(os.path.abspath(__file__))
CASES = json.load(open(os.path.join(ROOT, "docs", "seed_derivation_vectors.json")))["cases"]


def test_python_wallet_matches_the_vectors():
    for c in CASES:
        spend, secret = hd.phrase_keys(c["phrase"], c["account"])
        assert (spend.hex(), secret.hex()) == (c["spend"], c["rescue_secret"])
        w = Wallet.from_seed_phrase("x", c["phrase"], account=c["account"])
        assert w.address == c["address"] and w.rescue_commitment_hex == rescue.commitment(secret, c["account"]).hex()
    with pytest.raises(ValueError):
        hd.phrase_keys(CASES[0]["phrase"], 2 ** 31)


def test_pure_python_fallback_gives_the_same_keys(monkeypatch):
    monkeypatch.setitem(sys.modules, "coincurve", None)
    for c in CASES[:4]:
        assert hd.phrase_keys(c["phrase"], c["account"])[0].hex() == c["spend"]


def test_the_standalone_miner_matches_the_vectors():
    sa = _load_standalone()
    for c in (c for c in CASES if c["account"] == 0):
        w = sa.restore_wallet(c["phrase"])
        assert (w["private_key_hex"], w["address"], w["derivation"]) == (c["spend"], c["address"], "bip44")


def test_the_web_wallet_and_extension_core_match_the_vectors(tmp_path):
    sys.path.insert(0, os.path.join(ROOT, "tools", "wallet"))
    import extract_core
    core = str(tmp_path / "core.js")
    extract_core.extract(os.path.join(ROOT, "wallet", "artcoin-wallet.html"), core)
    js = """global.window=global;const v=%r+'/tools/wallet/vendor/';require(v+'elliptic.bundle.js');require(v+'cryptojs.bundle.js');
const m=require(%r),c=JSON.parse(require('fs').readFileSync(%r)).cases;(async()=>{const o=[];
for(const x of c)if(!x.account){const w=await m.phraseWallet('  '+x.phrase.toUpperCase(),'bip44'),q=await m.phraseWallet(x.phrase,'v2');o.push([w.priv,w.address,w.seed,q.address])}
console.log(JSON.stringify(o))})();""" % (ROOT, core, os.path.join(ROOT, "docs", "seed_derivation_vectors.json"))
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True, timeout=120).stdout)
    cases = [c for c in CASES if c["account"] == 0]
    assert len(out) == len(cases) > 5
    for (priv, addr, seed, old), c in zip(out, cases):
        assert (priv, addr, seed) == (c["spend"], c["address"], c["phrase"])
        assert old == Wallet.from_seed_phrase("x", c["phrase"], scheme="v2").address != addr


@pytest.mark.parametrize("pw", ["", "correct horse battery"])
@pytest.mark.parametrize("scheme", ["bip44", "v2"])
def test_a_wallet_file_keeps_its_derivation(tmp_path, pw, scheme):
    w = Wallet.from_seed_phrase("a", CASES[0]["phrase"], account=3, scheme=scheme)
    f = str(tmp_path / "w.json"); w.save(f, pw)
    assert json.load(open(f)).get("derivation") == (None if scheme == "v2" else "bip44")   # old files have no field
    r = Wallet.load(f, pw)
    assert (r.address, r.scheme, r.public_key_hex) == (w.address, scheme, w.public_key_hex)
    assert r.derive_account(4).address == w.derive_account(4).address


def test_an_unknown_derivation_is_refused_not_guessed(tmp_path):
    f = str(tmp_path / "w.json"); Wallet("a").save(f)
    d = json.load(open(f)); d["derivation"] = "bip99"; json.dump(d, open(f, "w"))
    with pytest.raises(ValueError, match="update ArtCoin"):
        Wallet.load(f)
    with pytest.raises(ValueError):
        Wallet.from_seed_phrase("a", CASES[0]["phrase"], scheme="bip99")


def test_new_wallets_use_the_standard_derivation():
    for words in (12, 24):
        w = Wallet("n", words=words)
        assert w.scheme == "bip44" and w.private_key_hex == hd.phrase_keys(w.seed_phrase)[0].hex()
