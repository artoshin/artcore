"""ArtCoin — Difficulty: fractional targets, ASERT and the stall rule.

Why this module exists (see docs/11-difficulty-mainnet.md)
-----------------------------------------------------------
The old rule re-targeted once per 2016 blocks and used a bit-count
"difficulty" that could only change in whole-bit (x2) steps. Two problems:

  * a 4x-too-strong correction (``log2(...) * 4`` applied to a *bit* count),
    so even with constant hashrate the block time oscillated 5 <-> 20 min;
  * after a 99% hashrate drop the chain needed ~139 days to recover.

It is replaced by:

  1. **Fractional targets.** Consensus compares ``int(hash) <= target``.
     The header's ``difficulty`` field stores the target in Bitcoin's
     32-bit *compact* ("nBits") encoding. ``0`` means "PoW disabled"
     (genesis and regtest only).
  2. **ASERT** (absolutely scheduled exponentially rising targets, the
     algorithm Bitcoin Cash adopted in 2020), in pure integer arithmetic so
     every node on every platform computes bit-identical results::

         target(n) = anchor_target * 2 ** ((t_prev - t_anchor - T*(h_prev-1)) / halflife)

     It is *stateless* (depends only on the anchor and the previous block),
     adjusts on every block, and steers toward the schedule
     "block h is due at t_anchor + T*(h-1)", i.e. 144 blocks/day long-term.
  3. **Stall rule.** If the next block is later than ``STALL_THRESHOLD``
     after its parent, its target is eased by 1 bit per ``STALL_STEP``
     seconds (continuously). Together with a tight future-timestamp bound
     (``MAX_FUTURE_DRIFT``) the chain can never be stuck for long, even if
     99.9% of the hashrate disappears.

Everything here is a pure function of integers -- no floats are used in any
consensus path (``difficulty_bits`` is for display only).
"""

from . import constants as C

# ---------------------------------------------------------------------------
# Compact ("nBits") <-> target
# ---------------------------------------------------------------------------

def target_to_compact(target: int) -> int:
    """Bitcoin-style compact encoding of a positive integer target."""
    if target <= 0:
        return 0
    size = (target.bit_length() + 7) // 8
    if size <= 3:
        mantissa = target << (8 * (3 - size))
    else:
        mantissa = target >> (8 * (size - 3))
    # the 0x00800000 bit is a sign bit in Bitcoin's encoding -- never set it
    if mantissa & 0x00800000:
        mantissa >>= 8
        size += 1
    return (size << 24) | mantissa


def compact_to_target(compact: int) -> int:
    """Inverse of target_to_compact(); invalid/negative encodings -> 0."""
    compact = int(compact)
    if compact <= 0:
        return 0
    size = compact >> 24
    mantissa = compact & 0x007FFFFF
    if compact & 0x00800000:        # sign bit set => invalid for us
        return 0
    if size <= 3:
        return mantissa >> (8 * (3 - size))
    return mantissa << (8 * (size - 3))


# ---------------------------------------------------------------------------
# 2 ** (x / 65536) in integer arithmetic (the BCH "aserti3-2d" polynomial)
# ---------------------------------------------------------------------------

def scale_target(target: int, exponent_q16: int, max_target: int) -> int:
    """Return ``target * 2 ** (exponent_q16 / 65536)``, clamped to [1, max_target].

    ``exponent_q16`` is a signed fixed-point exponent with 16 fractional
    bits. Uses the cubic approximation of 2**x on [0,1) from the Bitcoin
    Cash ASERT spec (max error ~0.013%); the integer shift handles the
    whole part. Floor semantics are used for negative exponents.
    """
    shifts = exponent_q16 >> 16            # floor
    frac = exponent_q16 & 0xFFFF
    factor = 65536 + ((195766423245049 * frac
                       + 971821376 * frac * frac
                       + 5127 * frac * frac * frac
                       + (1 << 47)) >> 48)
    # Guard against absurd shifts (keeps integers small and the result clamped)
    if shifts > 260:
        return max_target
    if shifts < -300:
        return 1
    value = target * factor
    value = (value << shifts) if shifts >= 0 else (value >> -shifts)
    value >>= 16
    if value < 1:
        return 1
    if value > max_target:
        return max_target
    return value


def max_target() -> int:
    """Easiest allowed target (= MIN_DIFFICULTY_BITS leading zero bits)."""
    return 1 << (256 - max(1, int(C.MIN_DIFFICULTY_BITS)))


def bits_to_target(bits) -> int:
    """Target that needs ``bits`` leading zero bits on average (bits may be
    fractional; computed with the same integer routine as ASERT)."""
    if bits <= 0:
        return 0
    q16 = -int(round(float(bits) * 65536))
    return scale_target(1 << 256, q16, 1 << 255)


def compact_from_bits(bits) -> int:
    """Convenience for config/tests: compact difficulty for ``bits`` of work."""
    return target_to_compact(bits_to_target(bits))


def difficulty_bits(compact: int) -> float:
    """Human-readable difficulty (bits of work, 2-decimal float). DISPLAY ONLY."""
    import math
    t = compact_to_target(compact)
    if t <= 0:
        return 0.0
    return round(256 - math.log2(t), 2)


# ---------------------------------------------------------------------------
# ASERT + stall rule
# ---------------------------------------------------------------------------

def initial_target() -> int:
    """Target of the very first mined block (anchor target)."""
    return bits_to_target(C.INITIAL_DIFFICULTY) if C.INITIAL_DIFFICULTY > 0 else 0


def asert_target(anchor_target: int, anchor_time: int,
                 prev_height: int, prev_time: int) -> int:
    """Target for the block that follows block ``prev_height``.

    Block 1 (the anchor) is, by definition, exactly on schedule, so block
    ``h`` is due at ``anchor_time + BLOCK_TIME * (h - 1)``. ``prev_time``
    later than its due time makes the next target easier, earlier makes it
    harder, by one bit per ``ASERT_HALFLIFE`` seconds of drift.
    """
    ahead = (int(prev_time) - int(anchor_time)) - int(C.BLOCK_TIME) * (int(prev_height) - 1)
    exponent_q16 = (ahead * 65536) // int(C.ASERT_HALFLIFE)
    return scale_target(int(anchor_target), exponent_q16, max_target())


def stall_eased_target(base_target: int, gap_seconds: int) -> int:
    """Ease ``base_target`` if the candidate block comes ``gap_seconds`` after
    its parent: nothing up to STALL_THRESHOLD, then 1 bit per STALL_STEP."""
    over = int(gap_seconds) - int(C.STALL_THRESHOLD)
    if over <= 0:
        return base_target
    exponent_q16 = (over * 65536) // int(C.STALL_STEP)
    return scale_target(base_target, exponent_q16, max_target())


def block_work(compact: int) -> int:
    """Expected number of hashes behind a block with this compact target
    (Bitcoin's GetBlockProof): 2^256 // (target + 1). Fork choice = most
    cumulative work, not the most blocks."""
    t = compact_to_target(compact)
    # PoW disabled (regtest, difficulty 0): every block counts the same -> longest chain
    return (1 << 256) // (t + 1) if t > 0 else 1
