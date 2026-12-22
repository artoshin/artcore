"""Seed configuration (ARTCOIN_SEEDS / seeds.txt / built-in) and the health verdict used by tools/seed_check.py."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.network import seeds as S


def test_normalize():
    assert S.normalize("Seed1.Example.org", 5000) == "seed1.example.org:5000"
    assert S.normalize("https://a.b:6001/x", 5000) == "a.b:6001"
    assert S.normalize("", 5000) is None and S.normalize("host:99999", 5000) is None and S.normalize("# c", 5000) is None
    assert S.normalize("bad host:1", 5000) is None


def test_load_seeds_merges_env_file_and_extra_without_duplicates(tmp_path):
    (tmp_path / "seeds.txt").write_text("# my seeds\nfile.example.org:5000  # inline\nenv.example.org\n")
    got = S.load_seeds(False, str(tmp_path), {"ARTCOIN_SEEDS": "env.example.org:5000, other.example.org:5002"}, extra=["cli.example.org"])
    assert got == ["cli.example.org:5000", "env.example.org:5000", "other.example.org:5002", "file.example.org:5000",
                   "seed1.artcoin.network:5000"]                        # ... and the built-in one last
    assert S.load_seeds(True, None, {"ARTCOIN_SEEDS": "t.example.org"}) == ["t.example.org:5001"]     # testnet default REST port


def test_warning_only_on_mainnet_with_too_few_seeds():
    assert S.seed_warning(["a:5000"], testnet=False) and "mainnet needs at least 2" in S.seed_warning([], False)
    assert S.seed_warning(["a:5000", "b:5000"], False) is None and S.seed_warning([], True) is None


def _r(seed, h, g="G"):
    return {"seed": seed, "ok": True, "height": h, "genesis": g}


def test_evaluate():
    assert S.evaluate([_r("a", 100), _r("b", 101)])["ok"]
    down = {"seed": "c", "ok": False, "height": -1, "genesis": None}
    assert S.evaluate([_r("a", 100), _r("b", 100), down])["ok"]                       # 2 of 3 is enough
    assert not S.evaluate([_r("a", 100), down])["ok"]                                 # one seed up is not
    assert "genesis" in " ".join(S.evaluate([_r("a", 1, "G1"), _r("b", 1, "G2")])["problems"])
    assert "behind" in " ".join(S.evaluate([_r("a", 100), _r("b", 50)])["problems"])
