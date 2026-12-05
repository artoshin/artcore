"""ArtCoin -- moving a whole balance to a fresh account of the same seed ("address rotation").

Why: an ART1 address is a hash of the public key, so the key stays off the chain until the first spend. A spend reveals it,
and everything still sitting on that address is then protected by ECDSA alone. Against a future quantum computer (Shor) that is
the exposure that matters, so the habit is:  spend  ->  move what is left to the NEXT account of the seed  ->  never reuse
the old address. (docs/25-post-quantum.md; the account model has no change output, so this is a second transaction.)

Pure helpers only; `cli.py rotate` does the I/O.
"""
import os
from typing import Any

from ..core.constants import MIN_TX_AMOUNT
from ..core.units import artoshi_to_art


def child_wallet_path(path: str, account: int) -> str:
    """my.json -> my.acct3.json (next to the original)."""
    stem, ext = os.path.splitext(path)
    return f"{stem}.acct{account}{ext or '.json'}"


def plan_sweep(w, child_address: str, balance: int, chain: Any):
    """A signed transfer of the WHOLE spendable `balance` (artoshi) from `w` to `child_address`, fee included.

    Returns the Transaction. Raises ValueError when the balance cannot even pay the fee plus the minimum amount."""
    if balance <= 0:
        raise ValueError("nothing to move: the balance is 0")
    fee = w.create_tx(chain, child_address, artoshi_to_art(max(balance - 1, 1))).fee      # the real minimum for this size
    for _ in range(8):
        amount = balance - fee
        if amount < MIN_TX_AMOUNT:
            raise ValueError("the balance is too small to pay the fee and move the rest")
        tx = w.create_tx(chain, child_address, artoshi_to_art(amount), fee=artoshi_to_art(fee))
        need = tx.calc_min_fee()
        if tx.fee >= need:
            return tx
        fee = need + 100            # the amount's digit count changed the size a little: take the new minimum, with headroom
    raise ValueError("could not settle on a fee")
