"""ArtCoin -- wallet.py coverage gaps: seed-phrase restore, private-key
restore, encrypted save/load, and the ecdsa/no-crypto sign fallback paths
(Step 5/6).
"""
import sys, os, hashlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.wallet.wallet import Wallet


# -- Seed phrase restore (target: previously impossible) --------------

def test_seed_phrase_restore_recovers_exact_private_key():
    w1 = Wallet("original")
    w2 = Wallet.from_seed_phrase("restored", w1.seed_phrase)
    assert w2.private_key_hex == w1.private_key_hex
    assert w2.address == w1.address
    assert w2.public_key_hex == w1.public_key_hex

def test_seed_phrase_restore_can_sign_compatible_with_original():
    w1 = Wallet("original")
    w2 = Wallet.from_seed_phrase("restored", w1.seed_phrase)
    from artcoin.core.security import verify_signature
    sig = w2.sign("test-message")
    ok, msg = verify_signature(w1.public_key_hex, sig, "test-message")
    assert ok, msg

def test_two_wallets_have_different_seed_phrases():
    w1, w2 = Wallet("a"), Wallet("b")
    assert w1.seed_phrase != w2.seed_phrase


# -- Private key restore -----------------------------------------------------

def test_private_key_restore_recovers_same_address():
    w1 = Wallet("original")
    w2 = Wallet.from_private_key("restored", w1.private_key_hex, w1.rescue_commitment_hex)
    assert w2.address == w1.address
    assert w2.public_key_hex == w1.public_key_hex

def test_private_key_restore_can_sign_and_verify():
    w1 = Wallet("a")
    w2 = Wallet.from_private_key("b", w1.private_key_hex)
    from artcoin.core.security import verify_signature
    sig = w2.sign("msg")
    ok, _ = verify_signature(w1.public_key_hex, sig, "msg")
    assert ok


# -- Save / load round-trip: unencrypted --------------------------------------

def test_save_load_unencrypted_roundtrip(tmp_path):
    w = Wallet("saved")
    path = str(tmp_path / "wallet.json")
    w.save(path)
    w2 = Wallet.load(path)
    assert w2.address == w.address
    assert w2.private_key_hex == w.private_key_hex
    # The restored wallet must be able to sign
    sig = w2.sign("msg")
    from artcoin.core.security import verify_signature
    ok, _ = verify_signature(w.public_key_hex, sig, "msg")
    assert ok


# -- Save / load round-trip: encrypted (AES-256-GCM passphrase) --------------

def test_save_load_encrypted_roundtrip(tmp_path):
    w = Wallet("secure")
    path = str(tmp_path / "wallet_enc.json")
    w.save(path, passphrase="correct horse battery staple")
    w2 = Wallet.load(path, passphrase="correct horse battery staple")
    assert w2.address == w.address
    assert w2.private_key_hex == w.private_key_hex

def test_load_encrypted_wrong_passphrase_fails(tmp_path):
    w = Wallet("secure2")
    path = str(tmp_path / "wallet_enc2.json")
    w.save(path, passphrase="correct-password")
    with pytest.raises(Exception):
        Wallet.load(path, passphrase="wrong-password")

def test_save_encrypted_file_does_not_contain_plaintext_key(tmp_path):
    w = Wallet("secure3")
    path = str(tmp_path / "wallet_enc3.json")
    w.save(path, passphrase="hunter2")
    raw = open(path).read()
    assert w.private_key_hex not in raw
    assert w.seed_phrase not in raw


# -- sign(): backend dispatch sanity -------------------------------------------

def test_sign_produces_different_signature_each_call_for_ecdsa_nondeterminism_or_same_for_deterministic():
    """
    Both coincurve/ecdsa must produce a valid (verify-able) signature for
    the same message -- whether the signature itself is randomized doesn't
    matter, only that it's VALID.
    """
    w = Wallet("x")
    sig1 = w.sign("same message")
    sig2 = w.sign("same message")
    from artcoin.core.security import verify_signature
    assert verify_signature(w.public_key_hex, sig1, "same message")[0]
    assert verify_signature(w.public_key_hex, sig2, "same message")[0]

def test_wallet_repr_contains_label_and_address_prefix():
    w = Wallet("mylabel")
    r = repr(w)
    assert "mylabel" in r
    assert w.address[:20] in r


# -- testnet.py: constant override + propagation (mirrors regtest test) -------

def test_testnet_config_overrides_propagate_live():
    import artcoin.core.constants as C
    from artcoin.core.testnet import TestnetConfig
    original_difficulty = C.INITIAL_DIFFICULTY
    TestnetConfig.apply()
    # Scaled-down copy of the mainnet difficulty rules (mainnet / 20):
    assert C.INITIAL_DIFFICULTY == 25
    assert C.BLOCK_TIME == 30
    assert C.ASERT_HALFLIFE == 2160
    assert (C.STALL_THRESHOLD, C.STALL_STEP, C.MAX_FUTURE_DRIFT) == (360, 90, 15)
    # (tokenomics parity) testnet no longer overrides BLOCK_REWARD --
    # it now uses the same mainnet value (50 ART) so testnet and mainnet
    # tokenomics are identical (see core/testnet.py's TestnetConfig.apply()
    # docstring for why the old 100 ART override was actually a mainnet-
    # launch-blocking bug: 100 ART x 210,000-block HALVING_INTERVAL alone
    # would have minted the entire 21M MAX_SUPPLY, then rejected every
    # block after that as a supply-cap violation).
    assert C.BLOCK_REWARD == 50 * 100_000_000
    # conftest.py's autouse fixture restores it for the next test
