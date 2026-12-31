"""ArtCoin — ArtMiner: Proof of Aesthetic Work mining"""

import time
from typing import Optional

from ..core.models import Block
from ..core.poaw import aesthetic_score, art_seed
from . import fastpow


class ArtMiner:
    """
    PoAW (Proof of Aesthetic Work) miner.
    - Searches for the candidate block's nonce
    - Computes the hash's aesthetic score to attach an NFT
    - Tracks mining statistics
    """

    def __init__(self, miner_address: str, verbose: bool = False):
        self.miner_address = miner_address
        self.verbose       = verbose
        self._total_hashes = 0
        self._total_blocks = 0
        self._start_time   = time.time()
        self._last_block_time: Optional[float] = None
        self._best_score   = 0.0

    def mine(self, candidate: Block, difficulty: Optional[int] = None,
             max_nonce: int = 10_000_000, stale_check=None) -> Optional[Block]:
        """
        Find a valid nonce for the candidate block.
        `difficulty` is a compact target (see core/difficulty.py); by default
        the candidate's own header value is used -- which is what the node
        will demand (it already includes the stall-rule easing).
        `stale_check()` -> True stops the search early (mining switched off, or the
        chain tip moved on so this candidate can no longer be accepted); it is polled
        once per CHUNK nonces, not per nonce.
        Returns: a confirmed Block, or None (not found / stopped)
        """
        if difficulty is None:
            difficulty = candidate.difficulty
        start = time.time()
        # the header hashes with the candidate's OWN difficulty field; the target check uses `difficulty`
        prefix, suffix = fastpow.header_parts(candidate.index, candidate.previous_hash, candidate.merkle_root,
                                              candidate.timestamp, candidate.miner, candidate.difficulty)
        target = fastpow.target_of(difficulty)

        chunk = fastpow.CHUNK_FAST if fastpow.HAVE_RUST else fastpow.CHUNK
        for c0 in range(0, max_nonce, chunk):
            c1 = min(c0 + chunk, max_nonce)
            res = fastpow.search_fast(prefix, suffix, target, c0, c1)
            if res:
                nonce, h = res
                self._total_hashes += nonce - c0 + 1
                candidate.nonce = nonce
                candidate.hash = h
                score = aesthetic_score(art_seed(h, candidate.index))   # the node's score (rules v14 seed)
                elapsed = time.time() - start

                if self.verbose:
                    hashrate = self._total_hashes / max(time.time() - self._start_time, 0.001)
                    print(f"    ⛏️  Nonce:{nonce:,} | "
                          f"Score:{score['total']:.4f} | "
                          f"Hash:{h[:16]}... | "
                          f"{elapsed:.2f}s | "
                          f"{hashrate:,.0f} H/s")

                self._total_blocks += 1
                self._last_block_time = elapsed
                if score["total"] > self._best_score:
                    self._best_score = score["total"]

                return candidate
            self._total_hashes += c1 - c0
            if stale_check is not None and stale_check():
                return None

        if self.verbose:
            print(f"    \u274c {max_nonce:,} nonces exhausted, block not found")
        return None

    def get_stats(self) -> dict:
        """Mining statistics"""
        elapsed  = max(time.time() - self._start_time, 0.001)
        hashrate = self._total_hashes / elapsed
        return {
            "miner":            self.miner_address[:20] + "...",
            "total_hashes":     self._total_hashes,
            "total_blocks":     self._total_blocks,
            "hashrate":         round(hashrate, 2),
            "best_art_score":   round(self._best_score, 4),
            "uptime_seconds":   round(elapsed, 1),
            "last_block_time":  round(self._last_block_time or 0, 2),
        }

    def reset_stats(self):
        self._total_hashes = 0
        self._total_blocks = 0
        self._start_time   = time.time()
        self._best_score   = 0.0
