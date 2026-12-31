"""ArtCoin -- Proof of Aesthetic Work (PoAW)

Converts a block hash into a pixel art grid, and computes an "aesthetic
score" from 4 dimensions: symmetry, entropy, balance, harmony.

the grid is 16x16 (256 cells). A single SHA-256 hash only gives
64 hex chars (256 bits), so it's deterministically extended (re-hashing
and appending) to fill all 256 cells -- different nodes always produce
the identical grid from the same block hash.
"""

import hashlib
from typing import List, Tuple

# -- Grid --------------------------------------------------------------------
GRID_SIZE = 16   # 16x16 pixel art


def _extend_hash(block_hash: str, length: int = 256) -> str:
    """Deterministically extend block_hash to `length` hex characters"""
    ext = block_hash
    while len(ext) < length:
        ext += hashlib.sha256(ext.encode()).hexdigest()
    return ext[:length]


def art_seed(block_hash: str, height: int) -> str:
    """The hex the block's art is drawn from. Rules v14 (C.ART_SEED_HEIGHT): sha256 of the block hash's 32 bytes. A mined
    hash starts with as many zero digits as the difficulty demands, and those zeros became the top rows of the grid: the
    rarity drifted with the difficulty (16 leading zeros made Mythic ~14x more common). A second SHA-256 is uniform at
    every difficulty. Before the activation height (testnet's early blocks) the block hash itself, as before."""
    from . import constants as C
    if height >= C.ART_SEED_HEIGHT:
        try:
            return hashlib.sha256(bytes.fromhex(block_hash)).hexdigest()
        except ValueError:
            return block_hash
    return block_hash


def hash_to_grid(block_hash: str) -> List[List[int]]:
    """hex hash -> 16x16 grid (values 0-15)"""
    h = _extend_hash(block_hash.ljust(64, "0"), GRID_SIZE * GRID_SIZE)
    return [
        [int(h[row * GRID_SIZE + col], 16) for col in range(GRID_SIZE)]
        for row in range(GRID_SIZE)
    ]


# -- Scoring (exact integer maths) ------------------------------------------------
# Every score is an INTEGER number of ten-thousandths ("q" units: 6625 = 0.6625).
# Nothing here uses floating point, so the result is the same on every machine and
# in every implementation (the Rust core must reproduce docs/poaw_vectors.json
# bit for bit). Rounding is always half-up on the exact fraction:
#     round_div(num, den) = (2*num + den) // (2*den)
# The float values in the dicts / public *_score() functions are only q / 10000
# for display and for the old API; consensus uses the *_q integers.
SCORE_SCALE = 10_000
_CELLS = GRID_SIZE * GRID_SIZE                       # 256
_NEIGHBOUR_PAIRS = 2 * GRID_SIZE * (GRID_SIZE - 1)   # 480 horizontal + vertical neighbours


def round_div(num: int, den: int) -> int:
    """num / den rounded half-up (num >= 0, den > 0), integers only."""
    return (2 * num + den) // (2 * den)


def symmetry_q(grid: List[List[int]]) -> int:
    """Share of mirrored cell pairs (left-right and top-bottom) that are equal."""
    n = GRID_SIZE
    hit = 0
    for row in grid:
        for c in range(n // 2):
            if row[c] == row[n - 1 - c]:
                hit += 1
    for c in range(n):
        for r in range(n // 2):
            if grid[r][c] == grid[n - 1 - r][c]:
                hit += 1
    return round_div(hit * SCORE_SCALE, _CELLS)


def entropy_q(grid: List[List[int]]) -> int:
    """Colour diversity: distinct values present (of 16) / 16 -- exact."""
    seen = set()
    for row in grid:
        seen.update(row)
    return len(seen) * SCORE_SCALE // 16


def balance_q(grid: List[List[int]]) -> int:
    """1 - |mean - 7.5| / 7.5, written as an exact fraction of the cell sum S:
    (15*cells - |2*S - 15*cells|) / (15*cells)."""
    total = sum(sum(row) for row in grid)
    den = 15 * _CELLS
    return round_div((den - abs(2 * total - den)) * SCORE_SCALE, den)


def harmony_q(grid: List[List[int]]) -> int:
    """1 - mean neighbour difference / 15, as the exact fraction
    (15*pairs - D) / (15*pairs) with D the sum of all neighbour differences."""
    n = GRID_SIZE
    diffs = 0
    for r in range(n):
        for c in range(n):
            if c + 1 < n:
                diffs += abs(grid[r][c] - grid[r][c + 1])
            if r + 1 < n:
                diffs += abs(grid[r][c] - grid[r + 1][c])
    den = 15 * _NEIGHBOUR_PAIRS
    return round_div((den - diffs) * SCORE_SCALE, den)


def total_q(sym: int, ent: int, bal: int, har: int) -> int:
    """Weighted average 30% / 30% / 20% / 20% = (3*s + 3*e + 2*b + 2*h) / 10."""
    return round_div(3 * sym + 3 * ent + 2 * bal + 2 * har, 10)


def aesthetic_score_q(block_hash: str) -> Tuple[int, int, int, int, int]:
    """(symmetry, entropy, balance, harmony, total) in ten-thousandths."""
    grid = hash_to_grid(block_hash)
    s, e, b, h = symmetry_q(grid), entropy_q(grid), balance_q(grid), harmony_q(grid)
    return s, e, b, h, total_q(s, e, b, h)


def aesthetic_score(block_hash: str) -> dict:
    """
    Aesthetic score of a block hash.

        symmetry / entropy / balance / harmony / total : float in 0-1 (= q / 10000)
        symmetry_q / entropy_q / balance_q / harmony_q / total_q : the exact integers
    Consensus code uses total_q.
    """
    s, e, b, h, t = aesthetic_score_q(block_hash)
    return {
        "symmetry": s / SCORE_SCALE, "entropy": e / SCORE_SCALE,
        "balance":  b / SCORE_SCALE, "harmony": h / SCORE_SCALE,
        "total":    t / SCORE_SCALE,
        "symmetry_q": s, "entropy_q": e, "balance_q": b, "harmony_q": h, "total_q": t,
    }


# Public forms -- can be called directly with a grid, or directly with a hash.
def _grid_of(grid_or_hash):
    return hash_to_grid(grid_or_hash) if isinstance(grid_or_hash, str) else grid_or_hash


def symmetry_score(grid_or_hash) -> float:
    return symmetry_q(_grid_of(grid_or_hash)) / SCORE_SCALE


def entropy_score(grid_or_hash) -> float:
    return entropy_q(_grid_of(grid_or_hash)) / SCORE_SCALE


def balance_score(grid_or_hash) -> float:
    return balance_q(_grid_of(grid_or_hash)) / SCORE_SCALE


def harmony_score(grid_or_hash) -> float:
    return harmony_q(_grid_of(grid_or_hash)) / SCORE_SCALE


# -- Difficulty ----------------------------------------------------------------

def meets_difficulty(block_hash: str, difficulty: int) -> bool:
    """Proof-of-work check against a *compact target* (the header's
    `difficulty` field; see core/difficulty.py). 0 (or less) disables PoW
    (genesis / regtest). Otherwise int(hash) must be <= the target.

    Use difficulty.compact_from_bits(n) to get the compact value that
    needs ~n leading zero bits."""
    if difficulty <= 0:
        return True
    from .difficulty import compact_to_target
    try:
        return int(block_hash, 16) <= compact_to_target(difficulty)
    except (ValueError, TypeError):
        return False


# -- NFT rarity ------------------------------------------------------------------

# (score_threshold, rarity, boost_pct)
#
# Thresholds are calibrated to the REAL distribution of `total` (measured on
# 200,000 random hashes: min 0.609, max 0.670, mean 0.642, sd 0.007).
# Random pixel grids always score in a narrow band, so "nice round" thresholds
# would make every block the same rarity. The thresholds are quantiles of the
# score distribution, in ten-thousandths. Target drop rates at era 0:
#   Common 50% | Uncommon 30% | Rare 14% | Epic 5% | Legendary 0.9% | Mythic 0.1%
# If you ever change the score formulas, re-measure them
# (python3 tools/calibrate_rarity.py).
RARITY_TABLE_Q = [
    (6625, "Mythic",    50),   # top 0.1%
    (6574, "Legendary", 40),   # next 0.9%
    (6523, "Epic",      35),   # next 5%
    (6476, "Rare",      25),   # next 14%
    (6420, "Uncommon",  15),   # next 30%
    (0,    "Common",     5),   # bottom 50%
]
# Added to the score per era (ten-thousandths). The real score band is only ~0.06
# wide (sd 0.007): 5 per era is ~ +0.07 sd, a gentle shift, not a flood.
ERA_BOOST_Q = 5

# float views of the same constants (display / old API only)
RARITY_TABLE = [(t / SCORE_SCALE, r, b) for t, r, b in RARITY_TABLE_Q]
ERA_BOOST = ERA_BOOST_Q / SCORE_SCALE


def nft_rarity_q(total: int, era: int) -> Tuple[str, int]:
    """Consensus rarity from the integer total score (ten-thousandths) + era.
    Returns (rarity, boost_pct). Pure integer comparison."""
    adjusted = total + era * ERA_BOOST_Q
    for threshold, rarity, boost in RARITY_TABLE_Q:
        if adjusted >= threshold:
            return rarity, boost
    return "Common", 5


def nft_rarity(total_score: float, era: int) -> Tuple[str, int]:
    """Old float API: converts the 4-decimal score to ten-thousandths and uses
    nft_rarity_q (exact for any value that came from this module)."""
    return nft_rarity_q(int(round(total_score * SCORE_SCALE)), era)


# -- Terminal render ---------------------------------------------------------------

_SHADE = " ░▒▓█"   # 5 levels

def _nibble_to_char(v: int) -> str:
    """Convert a 0-15 value to a terminal character"""
    return _SHADE[v * len(_SHADE) // 16]


def render_art(grid: List[List[int]], score: dict, block_hash: str) -> str:
    lines = [f"Block art ({block_hash[:12]}...) -- score: {score['total']:.4f}"]
    for row in grid:
        lines.append("".join(_nibble_to_char(v) for v in row))
    return "\n".join(lines)
