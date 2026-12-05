"""ArtCoin -- linkable ring signatures (LSAG, Liu-Wei-Wong) over secp256k1.

This is the proof system of the native shield pool (docs/22-shield-pool.md). It proves:
    "I know the secret key of ONE of the public keys in this ring, and `image` is the key image of that key"
without saying which one. The key image I = x * Hp(P) is the same every time the same key signs, so a second
withdrawal of the same note is detected (the image is the nullifier), but it cannot be linked to the ring member.

Why this and not a zk-SNARK: it needs only secp256k1 (already a consensus dependency in Python AND Rust), no trusted
setup, no new library, and the whole verifier is about 40 lines that can be audited and kept byte-identical in the
Rust core. The price: the anonymity set is the ring (SHIELD_RING_SIZE members), not every deposit.

Everything is deterministic for the verifier (no randomness, no clock):
    Hp(P)        = first valid point 02||sha256("artcoin-ring-hp-v1" || P33 || ctr_u32_be), ctr = 0, 1, 2, ...
    ctx          = sha256("artcoin-ring-ctx-v1" || n_u32_be || P_0 || ... || P_{n-1} || I || msg32)
    c_{i+1}      = sha256("artcoin-ring-c-v1" || ctx || L_i || R_i)  mod n_curve
    L_i, R_i     = s_i*G + c_i*P_i ,  s_i*Hp(P_i) + c_i*I
A signature is (c_0, [s_0 .. s_{n-1}], I) and is valid iff running the ring from c_0 returns to c_0. A ring may have a single member (n = 1:
a linkable Schnorr signature, no anonymity): the staking pools use it when they hold fewer notes than a full ring, so no owner is ever trapped. Scalars c_0 and s_i
must be in 1..n-1, every point must be a valid compressed point, and any point-at-infinity result is "invalid".
"""
import hashlib
import os
from typing import List, Optional, Sequence, Tuple

from coincurve import PublicKey

# order of secp256k1
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141

_DOM_HP = b"artcoin-ring-hp-v1"
_DOM_CTX = b"artcoin-ring-ctx-v1"
_DOM_C = b"artcoin-ring-c-v1"


def _sha(*parts: bytes) -> bytes:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
    return h.digest()


def valid_scalar(v: int) -> bool:
    return 1 <= v < N


def scalar_bytes(v: int) -> bytes:
    return v.to_bytes(32, "big")


def parse_point(b: bytes) -> Optional[PublicKey]:
    """33-byte compressed point or None."""
    if not isinstance(b, (bytes, bytearray)) or len(b) != 33 or b[0] not in (2, 3):
        return None
    try:
        return PublicKey(bytes(b))
    except Exception:
        return None


def point_from_scalar(k: int) -> PublicKey:
    return PublicKey.from_secret(scalar_bytes(k))


def hash_to_point(p33: bytes) -> PublicKey:
    ctr = 0
    while True:
        h = _sha(_DOM_HP, p33, ctr.to_bytes(4, "big"))
        try:
            return PublicKey(b"\x02" + h)
        except Exception:
            ctr += 1


def key_image(secret: int, pk33: bytes) -> bytes:
    return hash_to_point(pk33).multiply(scalar_bytes(secret)).format(compressed=True)


def _ctx(ring: Sequence[bytes], image: bytes, msg: bytes) -> bytes:
    return _sha(_DOM_CTX, len(ring).to_bytes(4, "big"), *ring, image, msg)


def _challenge(ctx: bytes, L: PublicKey, R: PublicKey) -> int:
    return int.from_bytes(_sha(_DOM_C, ctx, L.format(), R.format()), "big") % N


def _combine(a: PublicKey, b: PublicKey) -> Optional[PublicKey]:
    try:
        return PublicKey.combine_keys([a, b])
    except Exception:
        return None


def _lr(s: int, c: int, P: PublicKey, Hp: PublicKey, I: PublicKey) -> Optional[Tuple[PublicKey, PublicKey]]:
    if not (valid_scalar(s) and valid_scalar(c)):
        return None
    try:
        L = _combine(point_from_scalar(s), P.multiply(scalar_bytes(c)))
        R = _combine(Hp.multiply(scalar_bytes(s)), I.multiply(scalar_bytes(c)))
    except Exception:
        return None
    if L is None or R is None:
        return None
    return L, R


def verify(ring: Sequence[bytes], msg: bytes, image: bytes, c0: int, s: Sequence[int]) -> bool:
    """True iff (c0, s, image) is a valid LSAG signature of `msg` by a member of `ring` (33-byte points)."""
    n = len(ring)
    if n < 1 or len(s) != n or len(set(bytes(p) for p in ring)) != n or len(msg) != 32:
        return False
    pts = [parse_point(p) for p in ring]
    I = parse_point(image)
    if I is None or any(p is None for p in pts) or not valid_scalar(c0):
        return False
    ctx = _ctx(ring, image, msg)
    c = c0
    for i in range(n):
        lr = _lr(s[i], c, pts[i], hash_to_point(bytes(ring[i])), I)
        if lr is None:
            return False
        c = _challenge(ctx, *lr)
        if not valid_scalar(c):
            return False
    return c == c0


def sign(ring: Sequence[bytes], index: int, secret: int, msg: bytes) -> Tuple[bytes, int, List[int]]:
    """Sign `msg` as ring[index] (whose secret key is `secret`). Returns (image, c0, s_list)."""
    n = len(ring)
    if not (1 <= n and 0 <= index < n and len(msg) == 32 and valid_scalar(secret)):
        raise ValueError("bad ring signature input")
    ring = [bytes(p) for p in ring]
    if point_from_scalar(secret).format() != ring[index]:
        raise ValueError("secret does not match ring[index]")
    pts = [parse_point(p) for p in ring]
    if any(p is None for p in pts):
        raise ValueError("invalid point in ring")
    image = key_image(secret, ring[index])
    I = parse_point(image)
    ctx = _ctx(ring, image, msg)
    while True:                                   # (a retry is a 2^-128 event; kept for exactness)
        r = int.from_bytes(os.urandom(32), "big") % N
        if not valid_scalar(r):
            continue
        s = [0] * n
        c = [0] * n
        L = point_from_scalar(r)
        R = hash_to_point(ring[index]).multiply(scalar_bytes(r))
        c[(index + 1) % n] = _challenge(ctx, L, R)
        ok = valid_scalar(c[(index + 1) % n])
        i = (index + 1) % n
        while ok and i != index:
            s[i] = int.from_bytes(os.urandom(32), "big") % N
            lr = _lr(s[i], c[i], pts[i], hash_to_point(ring[i]), I)
            if lr is None:
                ok = False
                break
            c[(i + 1) % n] = _challenge(ctx, *lr)
            ok = valid_scalar(c[(i + 1) % n])
            i = (i + 1) % n
        if not ok:
            continue
        s[index] = (r - c[index] * secret) % N
        if not valid_scalar(s[index]):
            continue
        sig = (image, c[0], s)
        if verify(ring, msg, *sig[:1], sig[1], sig[2]):
            return sig
