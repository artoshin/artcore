"""ArtCoin -- keys from a seed phrase: BIP39 -> BIP32 -> BIP44 (docs/33-seed-derivation.md).

    seed        = PBKDF2-HMAC-SHA512(phrase, "mnemonic", 2048 rounds, 64 bytes)                       (BIP39, no passphrase)
    spend key   = m / 44' / 4280916' / account' / 0 / 0                                               (BIP32 / BIP44)
    rescue key  = m / 8554' / 4280916' / account'      its 32 bytes take the place of the entropy in core/rescue.py

4280916 = 0x415254 = "ART" in ASCII. The rescue key has its own hardened branch (8554: RFC 8554), beside and not below the
spend key's, so neither the spend key nor an extended public key of an account leads to it.

Wallets made before this scheme derived the key as SHA-256(entropy || "ARTCOIN-V2-SEED"): SCHEME_V2, still supported. The same
words give a DIFFERENT address in each scheme, so a wallet file records its scheme ("derivation"; missing = SCHEME_V2)."""
import hashlib
import hmac
from typing import Tuple

SCHEME_BIP44 = "bip44"
SCHEME_V2 = "v2"
SCHEMES = (SCHEME_BIP44, SCHEME_V2)
COIN_TYPE = 4280916
RESCUE_PURPOSE = 8554
HARDENED = 0x80000000
MAX_ACCOUNT = HARDENED - 1
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def _pub33(priv: bytes) -> bytes:
    try:
        from coincurve import PrivateKey
        return PrivateKey(priv).public_key.format(compressed=True)
    except ImportError:
        try:
            from ecdsa import SECP256k1, SigningKey
        except ImportError:
            raise RuntimeError("no secp256k1 library: install coincurve (pip install coincurve) before creating a wallet") from None
        return SigningKey.from_string(priv, curve=SECP256k1).get_verifying_key().to_string("compressed")


def bip39_seed(phrase: str) -> bytes:
    """The 64-byte seed of an (already checked) English phrase; the words are ASCII, so NFKD changes nothing."""
    words = " ".join(phrase.split())
    return hashlib.pbkdf2_hmac("sha512", words.encode("utf-8"), b"mnemonic", 2048, 64)


def _split(i: bytes, parent: int = 0) -> Tuple[bytes, bytes]:
    il = int.from_bytes(i[:32], "big")
    k = (il + parent) % _N
    if il >= _N or k == 0:                          # probability below 2^-127; BIP32 calls the key invalid
        raise ValueError("this seed phrase gives an invalid key at this path: use another one")
    return k.to_bytes(32, "big"), i[32:]


def derive(seed: bytes, path) -> bytes:
    """The BIP32 private key at `path` (a list of child numbers, hardened ones with HARDENED added)."""
    key, chain = _split(hmac.new(b"Bitcoin seed", seed, hashlib.sha512).digest())
    for n in path:
        data = (b"\x00" + key if n >= HARDENED else _pub33(key)) + n.to_bytes(4, "big")
        key, chain = _split(hmac.new(chain, data, hashlib.sha512).digest(), int.from_bytes(key, "big"))
    return key


def phrase_keys(phrase: str, account: int = 0) -> Tuple[bytes, bytes]:
    """(spend private key, rescue secret) of an account of a phrase. rescue.commitment(rescue secret, account) is the
    commitment in the address."""
    if not (isinstance(account, int) and not isinstance(account, bool) and 0 <= account <= MAX_ACCOUNT):
        raise ValueError("account must be an integer in 0 .. 2**31-1")
    seed, h = bip39_seed(phrase), HARDENED
    return (derive(seed, [44 + h, COIN_TYPE + h, account + h, 0, 0]),
            derive(seed, [RESCUE_PURPOSE + h, COIN_TYPE + h, account + h]))
