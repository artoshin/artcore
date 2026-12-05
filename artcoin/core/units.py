"""
ArtCoin — Integer unit conversion (Bitcoin-style "satoshi" model)

Bitcoin never stores or hashes amounts as floating point numbers — everything
consensus-critical is an integer count of satoshis (1 BTC = 100,000,000 sat).
ArtCoin now follows the same rule: every amount that is part of a Transaction,
a Block, a balance, or anything else that gets hashed or compared for
consensus MUST be a plain Python int, counted in "artoshi".

Only the CLI / wallet / explorer boundary (human input and display) should
ever touch a float or a decimal string — and it must go through the helpers
below so the conversion is done exactly once, in one place.
"""

from decimal import Decimal, ROUND_DOWN, InvalidOperation

ARTOSHI = 100_000_000  # 1 ART = 10^8 artoshi (identical scale to satoshi)


def art_to_artoshi(amount) -> int:
    """
    Human-entered ART amount (str, float, int, Decimal) -> exact int artoshi.
    Uses Decimal so '0.1' does not pick up binary floating-point error.
    Truncates (never rounds up) anything finer than 1 artoshi, mirroring how
    Bitcoin wallets refuse to silently invent value.
    """
    try:
        d = Decimal(str(amount))
    except InvalidOperation:
        raise ValueError(f"Invalid amount: {amount!r}")
    artoshi = (d * ARTOSHI).to_integral_value(rounding=ROUND_DOWN)
    return int(artoshi)


def artoshi_to_art(amount: int) -> Decimal:
    """Integer artoshi -> exact Decimal ART amount, for display/math only."""
    return Decimal(int(amount)) / Decimal(ARTOSHI)


def artoshi_to_str(amount: int, places: int = 8) -> str:
    """Integer artoshi -> fixed-point ART string for display."""
    q = Decimal(10) ** -places
    return str(artoshi_to_art(amount).quantize(q))


# -- Display symbols (not consensus): the coin is "₳ ART", the loose unit "α artoshi" ------------------
ART_SYMBOL = "\u20b3"        # ₳
ARTOSHI_SYMBOL = "\u03b1"    # α


def fmt_art(amount_artoshi: int, places: int = 8) -> str:
    """`1_50000000` -> "₳ 1.50000000 ART" (display only)."""
    return f"{ART_SYMBOL} {artoshi_to_str(amount_artoshi, places)} ART"


def fmt_artoshi(amount_artoshi: int) -> str:
    """`150000000` -> "150,000,000 α" (display only)."""
    return f"{int(amount_artoshi):,} {ARTOSHI_SYMBOL}"
