"""Signature-scheme dispatch (core/sigscheme.py, docs/25-post-quantum.md): ART1 = secp256k1 (active), ART2 = reserved."""
import os, sys
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from artcoin.core import sigscheme as SS
from artcoin.core.security import derive_address, is_valid_address, verify_signature
from artcoin.core.models import Transaction
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet


def _signed(w, msg="deadbeef"):
    return w.public_key_hex, w.sign(msg), msg


def test_art1_valid_signature_is_accepted():
    w = Wallet("a")
    pk, sig, msg = _signed(w)
    assert SS.scheme_of(w.address) == SS.SCHEME_ECDSA_SECP256K1
    assert SS.verify_sender(w.address, pk, sig, msg) == (True, SS.OK, "")


def test_failure_kinds_match_the_old_two_step_check():
    w, other = Wallet("a"), Wallet("b")
    pk, sig, msg = _signed(w)
    # key of somebody else -> mismatch (the address does not derive from that key)
    assert SS.verify_sender(w.address, other.public_key_hex, sig, msg)[1] == SS.MISMATCH
    # unreadable key -> format
    assert SS.verify_sender(w.address, "zz", sig, msg)[1] == SS.FORMAT
    # right key, signature over another message -> sig, with verify_signature's own text
    ok, kind, detail = SS.verify_sender(w.address, pk, sig, msg + "x")
    assert (ok, kind) == (False, SS.SIG) and detail == verify_signature(pk, sig, msg + "x")[1]
    # unknown, non-reserved prefix keeps the legacy behaviour: mismatch (and unreadable keys still 'format')
    assert SS.verify_sender("bob", pk, sig, msg)[1] == SS.MISMATCH
    assert SS.verify_sender("bob", "zz", sig, msg)[1] == SS.FORMAT


def test_art2_is_reserved_and_never_verifies():
    w = Wallet("a")
    pk, sig, msg = _signed(w)
    fake = "ART2" + w.address[4:]
    assert SS.is_reserved(fake) and SS.scheme_of(fake) is None
    assert SS.verify_sender(fake, pk, sig, msg) == (False, SS.SCHEME, SS.SCHEME_INACTIVE_MSG)
    # and nobody can send coins to one before the activating fork
    assert not is_valid_address(fake)


def test_art2_sender_is_rejected_by_the_chain_with_the_explicit_message():
    RegtestConfig.apply()
    w = Wallet("miner")
    bc = Blockchain(testnet=True)
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    tx = w.create_tx(bc, Wallet("r").address, 1)
    tx.sender = "ART2" + tx.sender[4:]
    ok, msg = bc.add_transaction(tx)
    assert not ok and SS.SCHEME_INACTIVE_MSG in msg


def test_address_binding_is_part_of_the_signed_payload():
    """The scheme is read from `sender`, which is inside the signed payload: changing the prefix changes the tx hash."""
    w = Wallet("a")
    tx = Transaction(sender=w.address, recipient=Wallet("b").address, amount=1, fee=1, nonce=1, timestamp=1, chain_id="c")
    h1 = tx.tx_hash()
    tx.sender = "ART2" + tx.sender[4:]
    assert tx.tx_hash() != h1
