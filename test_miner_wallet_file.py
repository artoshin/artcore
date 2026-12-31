"""A wallet file written by an older stand-alone miner (keys named public_key / private_key) loads everywhere: the
testnet seed's payout.json could not be merged or registered as a validator (KeyError 'public_key_hex')."""
import json
import os

from artcoin.validator import standalone as V
from artcoin.wallet.wallet import Wallet


def test_old_miner_wallet_file_loads(tmp_path):
    w = Wallet("old-miner")
    p = tmp_path / "payout.json"
    p.write_text(json.dumps({"name": "miner", "seed_phrase": w.seed_phrase, "private_key": w.private_key_hex,
                             "public_key": w.public_key_hex, "address": w.address}))
    got = Wallet.load(str(p))
    assert got.address == w.address and got.private_key_hex == w.private_key_hex
    d = V.load_wallet(str(p))
    assert d["public_key_hex"] == w.public_key_hex and d["private_key_hex"] == w.private_key_hex


def test_a_saved_wallet_file_is_readable_by_its_owner_only(tmp_path):
    """It holds the seed phrase in clear: mode 0600, also when an older file with a wider mode is overwritten."""
    import importlib.util, stat
    spec = importlib.util.spec_from_file_location("sm_perm", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "artcoin", "miner", "standalone.py"))
    sm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sm)
    p = tmp_path / "w.json"
    p.write_text("{}")
    os.chmod(p, 0o644)
    sm.save_wallet(sm.generate_wallet("x"), str(p))
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
