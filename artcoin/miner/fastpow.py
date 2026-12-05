"""Fast nonce search shared by the node's built-in miner (the standalone miner carries an
identical dependency-free copy; test_standalone_miner.py keeps the two in lock-step).

A block hash is sha256(json.dumps(header, sort_keys=True, separators=(",", ":"))) -- see
Block.compute_hash(). Only the nonce changes while mining, so the header JSON is split around
it ONCE: hash(nonce) = sha256(prefix + str(nonce) + suffix). Re-serialising a Block (json.dumps)
for every nonce made the old loop ~8x slower."""

import hashlib, os
from typing import Optional, Tuple

from ..core.difficulty import compact_to_target

CHUNK = 20_000          # nonces between stop / stale-tip checks


def header_parts(index: int, previous_hash: str, merkle_root: str, timestamp: int,
                 miner: str, difficulty: int) -> Tuple[bytes, bytes]:
    import json
    header = {"index": index, "previous_hash": previous_hash, "merkle_root": merkle_root,
              "timestamp": timestamp, "nonce": 0, "miner": miner, "difficulty": difficulty}
    raw = json.dumps(header, sort_keys=True, separators=(",", ":"))
    i = raw.index('"nonce":0')           # JSON-escaped strings cannot contain a bare '"nonce":0'
    return raw[:i + 8].encode(), raw[i + 9:].encode()


def target_of(difficulty: int) -> Optional[int]:
    """Integer target of a compact difficulty (None = PoW disabled: every hash is valid)."""
    return None if difficulty <= 0 else compact_to_target(difficulty)


def search_range(prefix: bytes, suffix: bytes, target: Optional[int],
                 start: int, stop: int, step: int = 1) -> Optional[Tuple[int, str]]:
    """First (nonce, hash_hex) in range(start, stop, step) meeting the target, else None."""
    base = hashlib.sha256(prefix)
    for nonce in range(start, stop, step):
        h = base.copy()
        h.update(b"%d" % nonce + suffix)
        d = h.digest()
        if target is None or int.from_bytes(d, "big") <= target:
            return nonce, d.hex()
    return None


# -- optional Rust accelerator (artcoin-rs): same answers, ~50x the speed, all cores ---------------------------
try:                                                    # pragma: no cover - depends on the installed wheel
    import artcoin_core as _rs
    HAVE_RUST = hasattr(_rs, "search_parallel") and os.environ.get("ARTCOIN_NO_RUST") != "1"
except Exception:                                       # not installed: the pure-Python search above is used
    _rs, HAVE_RUST = None, False

CHUNK_FAST = 4_000_000   # nonces per call when the Rust search is available (it checks stop/stale between calls)


def search_fast(prefix: bytes, suffix: bytes, target: Optional[int], start: int, stop: int) -> Optional[Tuple[int, str]]:
    """Lowest (nonce, hash_hex) in [start, stop) meeting the target; Rust + all cores when available."""
    if HAVE_RUST:
        return _rs.search_parallel(prefix, suffix, target, start, stop, os.cpu_count() or 1)
    return search_range(prefix, suffix, target, start, stop)
