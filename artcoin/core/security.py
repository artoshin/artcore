"""ArtCoin — Security: timestamp validation, checkpoints, inflation guard"""

import time, hashlib
from typing import List, Tuple, Optional

from . import constants as C
from .constants import BLOCK_TIME


# -- Address derivation ------------------------------------------------------
# this used to be duplicated inline inside blockchain.validate_tx()
# AND inside wallet._derive_address() -- two independent copies of the same
# logic that silently drifted apart (one used a 16-byte truncated hash,
# the other the full un-truncated ripemd160) and made every signed
# transaction fail address-binding validation. One shared function now.

ADDRESS_TAG = b"artcoin-addr-v1"
SPEND_KEY_BYTES = 96          # 64-byte ECDSA public key X||Y + 32-byte rescue commitment (core/rescue.py)
ADDRESS_LEN = 4 + 64 + 8      # "ART1" + 32-byte hash + 4-byte checksum, lowercase hex


def derive_address(spend_key_hex: str) -> str:
    """Spend key hex -> ART1 address (docs/29-address-v1.md).

    The spend key is the 64-byte ECDSA public key followed by the 32-byte rescue commitment; it is the `public_key` of
    every transaction. address = "ART1" + hex(SHA-256("artcoin-addr-v1" || spend key)) + hex(double-SHA-256(hash)[:4]).
    Raises ValueError for anything that is not 96 bytes of hex."""
    key = bytes.fromhex(spend_key_hex)
    if len(key) != SPEND_KEY_BYTES:
        raise ValueError("a spend key has 96 bytes (ECDSA public key + rescue commitment)")
    h = hashlib.sha256(ADDRESS_TAG + key).digest()
    cs = hashlib.sha256(hashlib.sha256(h).digest()).digest()[:4]
    return "ART1" + (h + cs).hex()


def is_valid_address(addr) -> bool:
    """ART1 + 64 hex payload + 8 hex checksum (double-SHA256[:4] of the payload).
    Consensus rule: money can only be sent to a well-formed address (or burned to
    the all-zero address)."""
    import re
    if not isinstance(addr, str) or not re.fullmatch(r"ART1[0-9a-f]{72}", addr):
        return False
    payload = bytes.fromhex(addr[4:68])
    cs = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4].hex()
    return addr[68:] == cs


def dead_address() -> str:
    """The DEAD address: a well-formed address that nobody can spend from, so ART, NFTs and tokens sent to it are visibly
    locked for ever (the explorer shows its balance). Unlike the burn recipient "0"*64, which removes ART from the supply,
    what is sent here stays counted in the supply.

    Rule (anyone can recompute it): payload = "dead" + zeros + hex(n), 64 hex digits, for the SMALLEST n >= 1 whose
    checksum (double-SHA-256 of the payload, first 4 bytes) ends in "dead"; address = "ART1" + payload + checksum.
    n = 44374. A real address's payload is SHA-256("artcoin-addr-v1" || spend key); finding a key whose hash is this
    hand-picked payload is a SHA-256 preimage, so no key exists that anyone could hold."""
    n = 1
    while True:
        h = f"{n:x}"
        payload = "dead" + "0" * (60 - len(h)) + h
        cs = hashlib.sha256(hashlib.sha256(bytes.fromhex(payload)).digest()).digest()[:4].hex()
        if cs.endswith("dead"):
            return "ART1" + payload + cs
        n += 1


DEAD_ADDRESS = "ART1dead00000000000000000000000000000000000000000000000000000000ad569634dead"


def _sha256_digest(m: bytes) -> bytes:
    return hashlib.sha256(m).digest()


def verify_signature(public_key_hex: str, signature_hex: str,
                     message: str) -> Tuple[bool, str]:
    """
    Verify a signature -- uses coincurve (libsecp256k1, C, audited)
    when available; falls back to the pure-Python `ecdsa` library
    otherwise. Both follow the same "SHA-256 hash the message first, then
    verify with ECDSA/secp256k1" rule, so a signature made with either can
    be verified with the other.

    signature_hex: DER (starts with 0x30, variable length) if signed with
    coincurve; raw r||s (exactly 64 bytes) if signed via the ecdsa
    fallback. Detected automatically from the first byte.
    """
    try:
        pub_bytes = bytes.fromhex(public_key_hex)
        sig_bytes = bytes.fromhex(signature_hex)
        msg_bytes = message.encode()
        if len(pub_bytes) == SPEND_KEY_BYTES:          # a spend key: the ECDSA key is its first 64 bytes
            pub_bytes = pub_bytes[:64]
        if len(pub_bytes) != 64:
            return False, "Invalid public key format (must be 64 bytes)"
    except Exception:
        return False, "Invalid format (not hex)"

    is_der = len(sig_bytes) > 0 and sig_bytes[0] == 0x30

    if is_der:
        try:
            from coincurve import PublicKey
            pk = PublicKey(b"\x04" + pub_bytes)
            ok = pk.verify(sig_bytes, msg_bytes, hasher=_sha256_digest)
            return (True, "ok") if ok else (False, "Invalid signature")
        except ImportError:
            return False, "coincurve not installed (cannot verify DER signatures)"
        except Exception:
            return False, "Invalid signature"

    # Raw r||s (ecdsa fallback format) -- check BIP-62 low-S, then verify
    try:
        from ecdsa import VerifyingKey, SECP256k1
        if len(sig_bytes) != 64:
            return False, "Invalid signature length"
        n = SECP256k1.order
        s = int.from_bytes(sig_bytes[32:64], "big")
        if s > n // 2:
            return False, "Malleable signature: s > n/2 (BIP-62 violation)"
        vk = VerifyingKey.from_string(pub_bytes, curve=SECP256k1)
        vk.verify(sig_bytes, msg_bytes, hashfunc=hashlib.sha256)
        return True, "ok"
    except ImportError:
        return False, "No crypto library installed (neither ecdsa nor coincurve found)"
    except Exception:
        return False, "Invalid signature"


# ── Timestamp validation ──────────────────────────────────────────

def max_future_drift() -> int:
    """Seconds a block timestamp may run ahead of the node's clock.

    (A4) was 2 hours. A miner can set its timestamp `drift` seconds
    ahead; with the stall rule that is worth drift/STALL_STEP bits of free
    difficulty reduction, so the bound must be small (5 min => ~0.17 bit).
    Read at call time so Testnet/RegtestConfig overrides take effect.
    """
    return int(C.MAX_FUTURE_DRIFT)


def validate_timestamp(block_ts: int, prev_ts: int,
                        last_11_timestamps: List[int]) -> Tuple[bool, str]:
    """
    Bitcoin BIP-113 style:
    - Must not be more than MAX_FUTURE_DRIFT (5 min) in the future
    - Must not be earlier than the previous block
    - Median-time-past (MTP): must be greater than the median of the last 11 blocks
    """
    now = time.time()

    drift = max_future_drift()
    if block_ts > now + drift:
        return False, f"Timestamp too far in the future: {block_ts:.0f} > {now+drift:.0f}"

    if block_ts < prev_ts:
        return False, f"Timestamp went backwards: {block_ts:.0f} < {prev_ts:.0f}"

    if last_11_timestamps:
        mtp = _median(last_11_timestamps)
        if block_ts <= mtp:
            return False, f"MTP requirement: {block_ts:.0f} <= median {mtp:.0f}"

    return True, "ok"


def min_next_timestamp(prev_ts: int, last_11_timestamps: List[int]) -> int:
    """Smallest timestamp the next block may carry: not before the previous block and strictly above the median of the
    last 11. A block producer uses max(now, this) -- NOT prev+1: when blocks come faster than one per second (a fresh
    testnet) prev+1 runs ahead of the clock until blocks hit MAX_FUTURE_DRIFT and peers refuse them."""
    floor = int(prev_ts)
    if last_11_timestamps:
        s = sorted(int(t) for t in last_11_timestamps)
        n = len(s)
        twice = 2 * s[n // 2] if n % 2 == 1 else s[n // 2 - 1] + s[n // 2]
        floor = max(floor, twice // 2 + 1)          # smallest integer t with 2t > twice_median
    return floor


def _median(values: List[float]) -> float:
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 == 1 else (s[n//2 - 1] + s[n//2]) / 2


def get_last_n_timestamps(chain: list, n: int) -> List[float]:
    """Get the last n blocks' timestamps from the chain"""
    return [b.timestamp for b in chain[-n:] if hasattr(b, "timestamp")]


# ── Checkpoint manager ────────────────────────────────────────────

class CheckpointManager:
    """
    Release checkpoints only. HARDCODED = {height: hash}: the genesis block plus whatever the maintainers add to a
    release for deep history (Bitcoin style). The runtime "dynamic" checkpoints of earlier versions are gone: they were
    created for blocks already in the chain, so they never rejected anything; the real protection against deep rewrites is
    the single finality depth C.MAX_REORG_DEPTH (see Blockchain.submit_block / _consider_side_branch).
    """

    HARDCODED: dict = {}   # {height: hash} -- genesis + release checkpoints

    def __init__(self):
        self.HARDCODED = dict(CheckpointManager.HARDCODED)

    def verify(self, height: int, block_hash: str) -> Tuple[bool, str]:
        """Whether the block hash matches the checkpoint"""
        expected = self.HARDCODED.get(height)
        if expected is None:
            return True, "ok"   # No checkpoint here -- nothing to check
        if block_hash != expected:
            return False, (
                f"Checkpoint mismatch #{height}: "
                f"expected {expected[:12]}... "
                f"got {block_hash[:12]}..."
            )
        return True, "ok"

    def last_checkpoint(self) -> Optional[int]:
        """The most recent checkpoint height"""
        return max(self.HARDCODED) if self.HARDCODED else None

    def can_reorg_to(self, target_height: int) -> bool:
        """A fork point below the newest release checkpoint is never acceptable."""
        last_cp = self.last_checkpoint()
        return True if last_cp is None else target_height >= last_cp


# ── Inflation guard ───────────────────────────────────────────────

def verify_coinbase_amount(block, expected_reward: int,
                           total_fees: int) -> Tuple[bool, str]:
    """
    Verify the block's coinbase transaction amount is correct.
    Must not exceed the miner reward + total fees.
    all amounts are int artoshi, so no epsilon tolerance is
    needed -- an exact integer comparison (same principle as Bitcoin's
    satoshi).
    """
    coinbase_txs = [tx for tx in block.transactions
                    if tx.tx_type == "coinbase"]
    if not coinbase_txs:
        return False, "No Coinbase transaction"

    coinbase_total = sum(tx.amount for tx in coinbase_txs)
    max_allowed    = int(expected_reward) + int(total_fees)

    if coinbase_total > max_allowed:
        return False, (
            f"Inflation violation: coinbase {coinbase_total} artoshi > "
            f"max {max_allowed} artoshi "
            f"(reward {expected_reward} + fees {total_fees})"
        )
    return True, "ok"


# ── Selfish mining detection ──────────────────────────────────────

def detect_selfish_mining(chain: list, threshold: int = 3) -> bool:
    """
    Treats `threshold`+ consecutive blocks from the same miner as selfish
    mining. Note: this is a simplified heuristic -- production needs a
    more sophisticated algorithm.
    """
    if len(chain) < threshold:
        return False
    last_blocks = chain[-threshold:]
    miners = [b.miner for b in last_blocks]
    return len(set(miners)) == 1 and miners[0] != "genesis"
