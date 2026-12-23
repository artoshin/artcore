"""Private-custody caps (docs/25-post-quantum.md section 3.3, consensus rules v4).

Everything held by the shield pool and by the private staking pools is protected by secp256k1 only, with public note keys on the
chain, so a future quantum computer could take all of it. The caps bound that loss. Each product has its OWN cap (an earlier rule set had one
shared cap, which the reward-paying staking pools would fill and so lock the shield pool out):

    shield cap(h) = SHIELD_CAP_BPS / 10_000  x  (supply that exists at the END of the halving cycle that block h is in)
    spool  cap(h) = SPOOL_CAP_BPS  / 10_000  x  (the same supply)

What is counted:
    shield: the unspent notes, sum(denom x (deposited - withdrawn))
    spool:  everything a note owner could take out of the staking pools: principal (a:V) + rewards already streamed in (r:V, paid
            out MINTED on withdrawal) + rewards still streaming in (t:V). An earlier rule set counted the principal only, so rewards could grow the
            exposed amount past the cap.

A deposit that would put its product above its cap is rejected. Withdrawals are never blocked, so a cap can never trap anyone.
Rewards that stream in may push the spool total above its cap: that only pauses new deposits.

Pure integer arithmetic of constants and state, so every node computes the same numbers (the Rust twin: consensus/src/assets/cap.rs).
"""
from typing import Optional

from . import constants as C


def supply_at_cycle_end(index: int) -> int:
    """Artoshi that can have been minted by the end of the halving cycle block `index` belongs to (capped at MAX_SUPPLY)."""
    cycle = index // C.HALVING_INTERVAL
    total, reward = 0, C.BLOCK_REWARD
    for _ in range(cycle + 1):
        total += reward * C.HALVING_INTERVAL
        reward >>= 1
        if reward == 0:
            break
    return min(total, C.MAX_SUPPLY)


def cap_sat(index: int, bps: int) -> Optional[int]:
    """The cap in artoshi for a block at `index` with share `bps`; None = no cap (bps = 0)."""
    if bps <= 0:
        return None
    return supply_at_cycle_end(index) * bps // 10_000


def shield_cap_sat(index: int) -> Optional[int]:
    return cap_sat(index, C.SHIELD_CAP_BPS)


def spool_cap_sat(index: int) -> Optional[int]:
    return cap_sat(index, C.SPOOL_CAP_BPS)


def shield_custody_sat(st) -> int:
    """ART the shield pool holds: its unspent notes."""
    from .shield import TABLE as SH
    return sum(d * (st.get(SH, f"c:{d}", 0) - st.get(SH, f"s:{d}", 0)) for d in C.SHIELD_DENOMS)


def spool_custody_sat(st) -> int:
    """ART the staking pools hold for their note owners: principal + streamed rewards + rewards still streaming."""
    from .spool import TABLE as SP, pool_list
    return sum(st.get(SP, f"a:{v}", 0) + st.get(SP, f"r:{v}", 0) + st.get(SP, f"t:{v}", 0) + st.get(SP, f"x:{v}", 0) for v in pool_list(st))


def custody_sat(st) -> int:
    """Both products together (reporting only)."""
    return shield_custody_sat(st) + spool_custody_sat(st)


def shield_exceeds(st, index: int, amount: int) -> bool:
    cap = shield_cap_sat(index)
    return cap is not None and shield_custody_sat(st) + amount > cap


def spool_exceeds(st, index: int, amount: int) -> bool:
    cap = spool_cap_sat(index)
    return cap is not None and spool_custody_sat(st) + amount > cap


SHIELD_CAP_MESSAGE = "Shield custody cap reached: shield deposits are paused until others withdraw"
SPOOL_CAP_MESSAGE = "Private staking custody cap reached: private staking deposits are paused until others withdraw"


def report(st, index: int) -> dict:
    """{shield: {cap, held, room}, spool: {...}} for the explorer / wallets (cap None = no cap)."""
    out = {}
    for name, cap, held in (("shield", shield_cap_sat(index), shield_custody_sat(st)),
                            ("spool", spool_cap_sat(index), spool_custody_sat(st))):
        out[name] = {"cap": cap, "held": held, "room": None if cap is None else max(cap - held, 0)}
    return out
