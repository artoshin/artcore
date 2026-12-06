"""ArtCoin -- stealth addresses (dual-key, wallet side only; no consensus change).

The receiver publishes ONE meta-address. For every payment the sender derives a fresh one-time ART1... address that
only the receiver can link to the meta-address and spend from. On chain it is an ordinary `transfer` whose memo carries
the sender's ephemeral public key R, so nothing in consensus had to change and it works on every network already.

    receiver keys    scan secret b, spend secret a (derived from the wallet key, separate from the normal key)
                     meta-address = (B = b*G, A = a*G)
    sender           r random, R = r*G, S = r*B, t = H(S) mod n, P = A + t*G,  address(P),  memo = "stealth1:" R tag
    receiver scan    S = b*R (same point), t, P' = A + t*G; it is ours iff address(P') == tx.recipient
    receiver spend   one-time secret = a + t  (mod n): a normal wallet key, load it with Wallet.from_private_key

`tag` is the first byte of H(S): the receiver skips 255/256 of foreign payments without any point arithmetic.
POST-QUANTUM NOTE (docs/25-post-quantum.md): the meta-address (A, B) is published by design and is a pair of plain public
keys; R sits in every memo. A quantum computer could derive a and b from them, scan all history and spend every stealth
payment ever made to that meta-address. Classical privacy only; use a fresh meta-address for large amounts.
What is hidden: who received a payment (the link between the recipient's addresses). What is NOT hidden: sender, amount
and the fact that a stealth payment happened. Hide those with the shield pool (core/shield.py).
"""
import hashlib
import os
from typing import Iterable, List, Optional

from coincurve import PublicKey

from ..core import ringsig
from ..core.security import derive_address
from ..core.rescue import NO_RESCUE_HEX

MEMO_PREFIX = "stealth1:"
META_PREFIX = "artstealth1"
_DOM_SECRET = b"artcoin-stealth-secret-v1"
_DOM_SHARED = b"artcoin-stealth-shared-v1"


def _scalar_from(*parts: bytes) -> int:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
    return int.from_bytes(h.digest(), "big") % ringsig.N


def _address_of(point: PublicKey) -> str:
    # raw X||Y, the wallet's own convention, + NO_RESCUE: a one-time stealth key has no seed, so it has no rescue key
    return derive_address(point.format(compressed=False)[1:].hex() + NO_RESCUE_HEX)


class StealthKeys:
    """The receiver's scan and spend secrets. Derived from the wallet's private key, so a wallet that already
    exists (and its seed phrase) is enough to recover every stealth payment."""

    def __init__(self, scan_secret: int, spend_secret: int):
        if not (ringsig.valid_scalar(scan_secret) and ringsig.valid_scalar(spend_secret)):
            raise ValueError("invalid stealth secret")
        self.scan_secret, self.spend_secret = scan_secret, spend_secret
        self.scan_pub = ringsig.point_from_scalar(scan_secret)
        self.spend_pub = ringsig.point_from_scalar(spend_secret)

    @classmethod
    def from_private_key_hex(cls, private_key_hex: str) -> "StealthKeys":
        k = bytes.fromhex(private_key_hex)
        return cls(_scalar_from(_DOM_SECRET, b"scan", k), _scalar_from(_DOM_SECRET, b"spend", k))

    @classmethod
    def from_wallet(cls, wallet) -> "StealthKeys":
        return cls.from_private_key_hex(wallet.private_key_hex)

    def meta_address(self) -> str:
        body = self.scan_pub.format().hex() + self.spend_pub.format().hex()
        cs = hashlib.sha256(bytes.fromhex(body)).hexdigest()[:8]
        return f"{META_PREFIX}:{body}:{cs}"


def parse_meta_address(meta: str):
    """-> (scan_pub, spend_pub) or raises ValueError."""
    try:
        pre, body, cs = meta.strip().split(":")
        if pre != META_PREFIX or len(body) != 132 or hashlib.sha256(bytes.fromhex(body)).hexdigest()[:8] != cs:
            raise ValueError
        scan, spend = bytes.fromhex(body[:66]), bytes.fromhex(body[66:])
        a, b = ringsig.parse_point(scan), ringsig.parse_point(spend)
        if a is None or b is None:
            raise ValueError
        return a, b
    except Exception:
        raise ValueError("invalid stealth meta-address") from None


def _shared_t(shared_point: PublicKey):
    sx = hashlib.sha256(_DOM_SHARED + shared_point.format()).digest()
    return int.from_bytes(sx, "big") % ringsig.N, sx[0]


def derive_payment(meta: str, ephemeral_secret: Optional[int] = None) -> dict:
    """Sender side. Returns {"address", "memo"}: pay to `address` with an ordinary transfer carrying `memo`."""
    scan_pub, spend_pub = parse_meta_address(meta)
    while True:
        r = ephemeral_secret or int.from_bytes(os.urandom(32), "big") % ringsig.N
        if ringsig.valid_scalar(r):
            break
    R = ringsig.point_from_scalar(r)
    t, tag = _shared_t(scan_pub.multiply(ringsig.scalar_bytes(r)))
    if not ringsig.valid_scalar(t):
        raise ValueError("unlucky ephemeral key, retry")
    P = PublicKey.combine_keys([spend_pub, ringsig.point_from_scalar(t)])
    return {"address": _address_of(P), "memo": f"{MEMO_PREFIX}{R.format().hex()}{tag:02x}"}


def _parse_memo(memo: str):
    if not isinstance(memo, str) or not memo.startswith(MEMO_PREFIX) or len(memo) != len(MEMO_PREFIX) + 68:
        return None
    try:
        R = ringsig.parse_point(bytes.fromhex(memo[len(MEMO_PREFIX):len(MEMO_PREFIX) + 66]))
        return R, int(memo[-2:], 16)
    except ValueError:
        return None


def scan(keys: StealthKeys, txs: Iterable[dict]) -> List[dict]:
    """Receiver side. `txs` are transaction dicts ({"recipient", "memo", "amount", "tx_hash"?...}). Returns the ones
    that pay this receiver, each with the one-time `private_key_hex` that can spend it."""
    found = []
    for tx in txs:
        if tx.get("tx_type", "transfer") != "transfer":
            continue
        parsed = _parse_memo(tx.get("memo", ""))
        if parsed is None:
            continue
        R, tag = parsed
        t, mytag = _shared_t(R.multiply(ringsig.scalar_bytes(keys.scan_secret)))
        if mytag != tag or not ringsig.valid_scalar(t):
            continue
        P = PublicKey.combine_keys([keys.spend_pub, ringsig.point_from_scalar(t)])
        if _address_of(P) != tx.get("recipient"):
            continue
        secret = (keys.spend_secret + t) % ringsig.N
        found.append(dict(tx, private_key_hex=ringsig.scalar_bytes(secret).hex(), address=tx["recipient"]))
    return found
