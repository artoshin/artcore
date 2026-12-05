"""ArtCoin -- Finality confirmation standards

thresholds are expressed in int artoshi (matching tx.amount's type)
instead of float ART -- the caller no longer needs to convert units, and a
100 ART transaction can never accidentally compare as "0.0000001 artoshi"
due to a missed conversion at a call site.
"""

from .constants import BLOCK_TIME, MAX_REORG_DEPTH
from .units import ARTOSHI

# Confirmation standard, comparable to Bitcoin.
# (L3) there is no "instant" level -- a transaction is only as safe as the block it is in. The strongest guarantees are
# a ChainLock (validators with >= 2/3 of the lock weight attested the block, never reorganised; see /chainlock) and the
# finality depth MAX_REORG_DEPTH. "finalized" now means exactly that depth (it used to say 100 while a reorg of up to 144
# blocks was still allowed).
CONFIRMATION_LEVELS = {
    "low":      1,    # ~10 min  -- a small amount (<100 ART)
    "medium":   6,    # ~60 min  -- an ordinary transaction (<10,000 ART)
    "high":     12,   # ~2 hours -- a large amount (<100,000 ART)
    "finalized":MAX_REORG_DEPTH,  # the finality depth: a fork this deep is never accepted (~1 day on mainnet)
}

# A block this deep is never rewritten (the single finality rule)
IMMUTABLE_AFTER = MAX_REORG_DEPTH

_LOW_MAX    = 100     * ARTOSHI
_MEDIUM_MAX = 10_000  * ARTOSHI
_HIGH_MAX   = 100_000 * ARTOSHI


def get_confirmation_level(amount: int) -> tuple:
    """Compute the required confirmations based on the amount (int artoshi)"""
    if amount < _LOW_MAX:
        return "low", 1
    elif amount < _MEDIUM_MAX:
        return "medium", 6
    elif amount < _HIGH_MAX:
        return "high", 12
    else:
        return "finalized", MAX_REORG_DEPTH


def confirm_status(block_height: int, current_height: int,
                   amount: int = 0, locked_height: int = 0) -> dict:
    """A tx's confirmation status. `locked_height` = the node's highest ChainLocked block: a transaction in a block at or
    below it is final whatever the confirmation count."""
    if block_height < 0:
        return {"status": "pending", "confirmations": 0,
                "finalized": False, "level": "none"}

    confirms = current_height - block_height + 1
    level, needed = get_confirmation_level(amount)

    locked = 0 < block_height <= locked_height
    return {
        "confirmations":  confirms,
        "needed":         needed,
        "finalized":      confirms >= needed or locked,
        "chainlocked":    locked,
        "level":          level,
        "immutable":      confirms >= IMMUTABLE_AFTER,
        "minutes_to_fin": max(0, (needed - confirms) * BLOCK_TIME // 60),
    }
