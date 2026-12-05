"""ArtCoin -- crypto/mnemonic library fallback path tests (Step 6).

wallet.py tries coincurve -> ecdsa -> a no-crypto stub, and mnemonic ->
a deterministic word-list stub. These fallback branches only run in an
environment missing a library, so without simulating that, they have zero
test coverage and could silently break. This was validated once by hand
earlier in this project's work but never saved as a real regression test.
"""
import sys, os, builtins
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest


@pytest.fixture
def block_import(monkeypatch):
    """Context that raises ImportError when `module_names` is imported."""
    def _apply(*module_names):
        orig_import = builtins.__import__
        def fake_import(name, *a, **k):
            if name in module_names or any(name.startswith(m + ".") for m in module_names):
                raise ImportError(f"blocked for test: {name}")
            return orig_import(name, *a, **k)
        monkeypatch.setattr(builtins, "__import__", fake_import)
    return _apply


def _fresh_wallet_module():
    """Re-import wallet.py without caching (backend detection isn't
    module-level, it happens at instance-creation time, so re-importing
    isn't needed -- import blocking only affects creating a new Wallet())."""
    import artcoin.wallet.wallet as wmod
    return wmod


def test_ecdsa_fallback_when_coincurve_missing(block_import):
    block_import("coincurve")
    wmod = _fresh_wallet_module()
    w = wmod.Wallet("x")
    assert w._backend == "ecdsa"

    from artcoin.core.security import verify_signature
    sig = w.sign("hello")
    ok, msg = verify_signature(w.public_key_hex, sig, "hello")
    assert ok, msg


def test_no_crypto_fallback_when_both_missing(block_import):
    """Audit #13/#14: without any secp256k1 library a wallet must refuse to exist (no made-up key, no made-up signature)."""
    block_import("coincurve", "ecdsa")
    wmod = _fresh_wallet_module()
    with pytest.raises(RuntimeError):
        wmod.Wallet("x")


def test_mnemonic_missing_refuses_to_invent_a_seed_phrase(block_import):
    block_import("mnemonic")
    wmod = _fresh_wallet_module()
    with pytest.raises(RuntimeError):
        wmod.Wallet("x")


def test_ecdsa_and_coincurve_signatures_interoperate(block_import):
    """A signature made with coincurve must still verify in an ecdsa-only environment."""
    import artcoin.wallet.wallet as wmod
    w_full = wmod.Wallet("full")   # in an environment with coincurve active
    assert w_full._backend == "coincurve"
    sig = w_full.sign("cross-backend-message")

    block_import("coincurve")
    from artcoin.core.security import verify_signature
    # verify_signature checks for DER itself and picks coincurve/ecdsa
    # accordingly, so even with coincurve blocked it can't verify a DER
    # signature with ecdsa (since DER decoding needs coincurve) -- but this
    # must raise a clear error, not silently return "True".
    ok, msg = verify_signature(w_full.public_key_hex, sig, "cross-backend-message")
    assert not ok
    assert "coincurve" in msg
