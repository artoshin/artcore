"""A wallet file written by an older stand-alone miner (keys named public_key / private_key) loads everywhere: the
testnet seed's payout.json could not be merged or registered as a validator (KeyError 'public_key_hex')."""
import json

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
