"""Exact fixed-point helpers for consensus arithmetic.

The validator registry and governance keep their amounts as plain ART floats
(an old API that tests, the explorer and the wallets all read). Every value is,
however, always an exact multiple of 1 artoshi (1e-8 ART), and every CALCULATION
on such amounts is done on integer artoshi with floor division -- never on
floats. That makes the result independent of float rounding, summation order or
libm, so another implementation (the planned Rust core) can reproduce it
bit-for-bit with u128 arithmetic.

Round-trip is exact: for any amount <= MAX_SUPPLY (2.1e15 artoshi < 2**51)
    _sat(_art(n)) == n.
"""

SAT = 100_000_000            # artoshi per ART
BPS = 10_000                 # basis points: 1.00 = 10_000


def to_sat(x) -> int:
    """ART float -> integer artoshi (exact for values produced by from_sat)."""
    return int(round(float(x) * SAT))


def from_sat(n: int) -> float:
    """Integer artoshi -> ART float (one correctly-rounded IEEE division)."""
    return n / SAT


def to_bps(rate) -> int:
    """A rate such as 0.20 -> 2000 basis points."""
    return int(round(float(rate) * BPS))


def from_bps(bps: int) -> float:
    return bps / BPS
