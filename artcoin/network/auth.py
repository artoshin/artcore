"""P2P peer authentication (protocol v3).

Every node has a long-lived secp256k1 identity key; its node id is sha256(pubkey)[:16 hex]. During the handshake each side PROVES it
holds the key behind the id it announces, by signing a digest that covers both random nonces, both public keys and the network
(chain id + consensus params hash):

    initiator -> version  {nonce_i, pubkey_i, node_id, ...}
    responder -> verack   {nonce_r, pubkey_r, node_id, sig_r = sign("resp" digest), ...}
    initiator -> auth     {sig_i = sign("init" digest)}          (the responder is `handshaked` only after this verifies)

What this gives: a peer cannot claim someone else's node id (no impersonation / id squatting), a recorded handshake cannot be replayed
(both nonces are fresh), a signature made for one network or one connection is useless on another, and a node id is a stable identity
across restarts and IP changes. What it does NOT give: encryption (traffic is still plaintext) or protection against Sybil nodes
(anyone can create keys); it authenticates WHO, not whether they are trustworthy.
"""
import hashlib
import json
import os
import tempfile
from typing import Optional

from coincurve import PrivateKey, PublicKey

DOMAIN = b"artcoin-p2p-auth-v1"
NONCE_BYTES = 16


def node_id_of(pubkey_hex: str) -> str:
    """The node id that belongs to a public key: first 16 hex digits of sha256(pubkey bytes)."""
    return hashlib.sha256(bytes.fromhex(pubkey_hex)).hexdigest()[:16]


def _hex(v, n: int) -> Optional[bytes]:
    if not isinstance(v, str) or len(v) != 2 * n or any(c not in "0123456789abcdef" for c in v):
        return None
    return bytes.fromhex(v)


def valid_nonce(v) -> bool:
    return _hex(v, NONCE_BYTES) is not None


def valid_pubkey(v) -> bool:
    b = _hex(v, 33)
    if b is None or b[0] not in (2, 3):
        return False
    try:
        PublicKey(b)
        return True
    except Exception:
        return False


def digest(role: str, chain_id: str, params_hash: str, nonce_i: str, nonce_r: str, pub_i: str, pub_r: str) -> bytes:
    """What a handshake signature commits to. `role` is "resp" (the verack) or "init" (the auth): a signature of one cannot be
    passed off as the other."""
    if role not in ("init", "resp"):
        raise ValueError("role")
    return hashlib.sha256(b"\0".join([DOMAIN, role.encode(), chain_id.encode(), params_hash.encode(),
                                      bytes.fromhex(nonce_i), bytes.fromhex(nonce_r), bytes.fromhex(pub_i), bytes.fromhex(pub_r)])).digest()


class NodeIdentity:
    def __init__(self, secret: Optional[bytes] = None):
        self._key = PrivateKey(secret) if secret else PrivateKey()
        self.pubkey = self._key.public_key.format(compressed=True).hex()
        self.node_id = node_id_of(self.pubkey)

    @classmethod
    def load_or_create(cls, path: Optional[str]) -> "NodeIdentity":
        """The identity stored at `path` (created, mode 0600, on first use). No path = an ephemeral identity (tests, tools)."""
        if not path:
            return cls()
        try:
            with open(path, encoding="utf-8") as f:
                return cls(bytes.fromhex(json.load(f)["secret"]))
        except (OSError, ValueError, KeyError):
            pass
        ident = cls()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"secret": ident._key.secret.hex(), "pubkey": ident.pubkey, "node_id": ident.node_id}, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return ident

    def sign(self, dig: bytes) -> str:
        return self._key.sign(dig, hasher=None).hex()


def verify(pubkey_hex: str, dig: bytes, sig_hex) -> bool:
    try:
        return PublicKey(bytes.fromhex(pubkey_hex)).verify(bytes.fromhex(sig_hex), dig, hasher=None)
    except Exception:
        return False
