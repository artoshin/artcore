"""ArtCoin -- signature-scheme registry (docs/25-post-quantum.md).

Every address names the signature scheme that may spend from it, by its 4-character prefix:

    ART1  scheme 1  ECDSA / secp256k1, address = SHA256("artcoin-addr-v1" || ecdsa_pk || rescue) + checksum  (ACTIVE)
    ART2  scheme 2  reserved for a post-quantum scheme (see docs/25-post-quantum.md)                      (NOT ACTIVE)

Why the scheme is read from the ADDRESS and not from a new transaction field: `sender` is already inside the signed
payload (`artcoin-tx-v2`, models.Transaction.signing_payload), so the scheme is committed to by the signature itself and
the transaction hash of every existing transaction stays byte-for-byte the same. Adding a scheme later needs no change to
the payload format, only a new entry in `_SCHEMES` and a new activation height (a hard fork).

`is_valid_address` still accepts ART1 only, so nobody can SEND coins to an ART2 address before the fork that activates it
(coins sent to an address nobody can sign for are lost). Until then a transaction whose sender is ART2 is rejected with an
explicit message instead of the old, misleading "public key does not match".

verify_sender() is the ONE function every transaction check goes through (blockchain.py, node.py request signatures); the
Rust twin is artcoin-crypto::scheme::verify_sender and must stay behaviourally identical (test_rust_parity.py).
"""
import re
from typing import Callable, Dict, Optional, Tuple

from .security import derive_address, verify_signature

SCHEME_ECDSA_SECP256K1 = 1

ADDRESS_SCHEME: Dict[str, int] = {"ART1": SCHEME_ECDSA_SECP256K1}
RESERVED_PREFIXES = ("ART2",)          # post-quantum; becomes a real entry of ADDRESS_SCHEME at the activating fork

# failure kinds returned by verify_sender (callers map them to their own, long-standing message texts)
OK, FORMAT, MISMATCH, SCHEME, SIG = "ok", "format", "mismatch", "scheme", "sig"

MAX_SIGNATURE_HEX = 144                          # DER: at most 72 bytes; raw r||s: 64
_PLAIN_HEX = re.compile(r"[0-9a-f]*\Z").match

SCHEME_INACTIVE_MSG = "Signature scheme of this address type is not active on this network"


def scheme_of(addr) -> Optional[int]:
    """The scheme that may spend from `addr`; None when the prefix is unknown or reserved."""
    if not isinstance(addr, str):
        return None
    return ADDRESS_SCHEME.get(addr[:4])


def is_reserved(addr) -> bool:
    return isinstance(addr, str) and addr[:4] in RESERVED_PREFIXES


def _ecdsa_secp256k1(sender: str, public_key: str, signature: str, message: str) -> Tuple[bool, str, str]:
    try:
        derived = derive_address(public_key)
    except Exception:
        return False, FORMAT, ""
    if derived != sender:
        return False, MISMATCH, ""
    try:
        ok, msg = verify_signature(public_key, signature, message)
    except Exception:
        return False, FORMAT, ""
    if not ok:
        return False, SIG, msg
    # Valid, but written differently (bytes.fromhex skips spaces and takes capitals): no hash covers these two fields, so a relay
    # could blow up the honest text with 1 MB of spaces. One spelling only; every wallet writes it like this.
    if len(signature) > MAX_SIGNATURE_HEX or not _PLAIN_HEX(signature) or not _PLAIN_HEX(public_key):
        return False, SIG, "Invalid format (not hex)"
    return True, OK, ""


_SCHEMES: Dict[int, Callable[[str, str, str, str], Tuple[bool, str, str]]] = {
    SCHEME_ECDSA_SECP256K1: _ecdsa_secp256k1,
}


def verify_sender(sender: str, public_key: str, signature: str, message: str) -> Tuple[bool, str, str]:
    """(ok, kind, detail): binds `public_key` to `sender` and verifies `signature` over `message` with the sender's scheme.

    kind is OK, FORMAT (public key unreadable), MISMATCH (key does not belong to the address), SCHEME (the address
    type is reserved / not active) or SIG (bad signature; detail is the verifier's message).
    An unknown, non-reserved prefix takes the legacy ART1 path and therefore fails with MISMATCH exactly as before."""
    if is_reserved(sender):
        return False, SCHEME, SCHEME_INACTIVE_MSG
    handler = _SCHEMES.get(scheme_of(sender) or SCHEME_ECDSA_SECP256K1)
    return handler(sender, public_key, signature, message)
