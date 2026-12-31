"""ArtCoin -- the rescue key: a hash-based one-time key committed inside every seed-derived address.

Why (docs/29-address-v1.md): an ART1 address commits to TWO public keys, the ECDSA key that spends today and the public key
of an LM-OTS one-time signature (RFC 8554, SHA-256 only). Should ECDSA/secp256k1 ever be broken (a quantum computer running
Shor's algorithm), a later fork can switch ECDSA off and let the owner of an address move its whole balance once with the
rescue key, which a quantum computer cannot forge. The rescue key is derived from the seed phrase along its own branch, so it
cannot be computed from the ECDSA private key, and the seed phrase alone restores it.

Today consensus only checks that an address equals SHA-256("artcoin-addr-v1" || ecdsa_pk || rescue_commitment); spending with
the rescue key is NOT a valid transaction yet. This module also implements LM-OTS signing and verification so that the later
fork, the wallets and the tests share one reference.

Parameters (frozen):
    LM-OTS type   LMOTS_SHA256_N32_W4 (typecode 3): n = 32, w = 4, p = 67, ls = 4, signature 4 + 32 + 67*32 = 2180 bytes
    master        = SHA-256(entropy || "ARTCOIN-V2-RESCUE" || u32(account))         entropy = the rescue secret of wallet/hd.py
                                                                                    ("v2" phrases: the BIP39 entropy)
    I             = SHA-256(master || "I")[:16]
    SEED          = SHA-256(master || "SEED")
    q             = 0
    public key    = u32(3) || I || u32(q) || K                                       (56 bytes, RFC 8554 section 4.3)
    commitment    = SHA-256(public key)                                               (32 bytes)
A key restored from a bare private key has no seed and uses NO_RESCUE (32 zero bytes): it can never be rescued.
"""
import hashlib
import hmac
from typing import List, Tuple

LMOTS_SHA256_N32_W4 = 3
N, W, P, LS = 32, 4, 67, 4
D_PBLC, D_MESG, D_PRG = b"\x80\x80", b"\x81\x81", b"\xff"
RESCUE_TAG = b"ARTCOIN-V2-RESCUE"
NO_RESCUE = bytes(32)
NO_RESCUE_HEX = NO_RESCUE.hex()
PUBLIC_KEY_LEN = 4 + 16 + 4 + N
SIGNATURE_LEN = 4 + N + P * N


def _h(*parts: bytes) -> bytes:
    return hashlib.sha256(b"".join(parts)).digest()


def _u32(x: int) -> bytes:
    return x.to_bytes(4, "big")


def _u16(x: int) -> bytes:
    return x.to_bytes(2, "big")


def master_secret(entropy: bytes, account: int = 0) -> bytes:
    if not isinstance(entropy, (bytes, bytearray)) or len(entropy) not in (16, 32):
        raise ValueError("entropy must be the 16 or 32 bytes of a seed phrase")
    if not (isinstance(account, int) and 0 <= account < 2 ** 32):
        raise ValueError("account must be an integer in 0 .. 2**32-1")
    return _h(bytes(entropy), RESCUE_TAG, _u32(account))


def _params(master: bytes) -> Tuple[bytes, bytes, bytes]:
    return _h(master, b"I")[:16], _u32(0), _h(master, b"SEED")


def _x(I: bytes, q: bytes, seed: bytes, i: int) -> bytes:
    return _h(I, q, _u16(i), D_PRG, seed)


def _chain(I: bytes, q: bytes, i: int, tmp: bytes, start: int, stop: int) -> bytes:
    for j in range(start, stop):
        tmp = _h(I, q, _u16(i), bytes([j]), tmp)
    return tmp


def _coef(s: bytes, i: int, w: int = W) -> int:
    return (s[i * w // 8] >> (8 - (w * (i % (8 // w)) + w))) & ((1 << w) - 1)


def _with_checksum(q_hash: bytes) -> bytes:
    total = sum((1 << W) - 1 - _coef(q_hash, i) for i in range(N * 8 // W))
    return q_hash + _u16(total << LS)


def public_key(master: bytes) -> bytes:
    """The 56-byte LM-OTS public key of a rescue master secret."""
    I, q, seed = _params(master)
    ys = [_chain(I, q, i, _x(I, q, seed, i), 0, (1 << W) - 1) for i in range(P)]
    return _u32(LMOTS_SHA256_N32_W4) + I + q + _h(I, q, D_PBLC, *ys)


def commitment_of_public_key(pub: bytes) -> bytes:
    if len(pub) != PUBLIC_KEY_LEN:
        raise ValueError("an LM-OTS public key has 56 bytes")
    return _h(pub)


def commitment(entropy: bytes, account: int = 0) -> bytes:
    """The 32-byte value an address commits to for the rescue key of (entropy, account)."""
    return commitment_of_public_key(public_key(master_secret(entropy, account)))


def sign(master: bytes, message: bytes, randomizer: bytes = None) -> bytes:
    """An LM-OTS signature (2180 bytes). The key is ONE-TIME: signing two different messages reveals enough to forge.

    The randomizer C is derived from the key and the message (RFC 8554 allows any unpredictable value). A random one made two
    signatures of the SAME message reveal two different sets of chain values, exactly like signing two messages: a wallet that
    was restored from its phrase, or that sent its rescue again after a timeout, would have weakened the only key left. Now
    the same message always gives the same signature. `randomizer` is for test vectors only."""
    I, q, seed = _params(master)
    c = _h(master, b"C", message) if randomizer is None else randomizer
    if len(c) != N:
        raise ValueError("the randomizer has 32 bytes")
    v = _with_checksum(_h(I, q, D_MESG, c, message))
    ys = [_chain(I, q, i, _x(I, q, seed, i), 0, _coef(v, i)) for i in range(P)]
    return _u32(LMOTS_SHA256_N32_W4) + c + b"".join(ys)


def verify(pub: bytes, message: bytes, signature: bytes) -> bool:
    """RFC 8554 section 4.6, for the one parameter set above."""
    if len(pub) != PUBLIC_KEY_LEN or len(signature) != SIGNATURE_LEN:
        return False
    if pub[:4] != _u32(LMOTS_SHA256_N32_W4) or signature[:4] != _u32(LMOTS_SHA256_N32_W4):
        return False
    I, q, k = pub[4:20], pub[20:24], pub[24:]
    c, ys = signature[4:4 + N], signature[4 + N:]
    v = _with_checksum(_h(I, q, D_MESG, c, message))
    zs: List[bytes] = [_chain(I, q, i, ys[i * N:(i + 1) * N], _coef(v, i), (1 << W) - 1) for i in range(P)]
    return hmac.compare_digest(_h(I, q, D_PBLC, *zs), k)
