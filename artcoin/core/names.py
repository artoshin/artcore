"""ArtCoin -- ArtNames (rules v8): human-readable names such as `alice.art` that point to an address.

A name is rented for 1 to ARTNAME_MAX_YEARS years (one year = ARTNAME_YEAR_BLOCKS blocks). The yearly price depends
on the length of the name (short names cost more). Since rules v10 a payment is split (split_fee): half to the miners of
the last 100 blocks by blocks found, 12 % to the Community Grants address, the rest to the validator pool. A name can be renewed
by anybody, transferred by its owner, and sold through the native marketplace (listing kind "name", auction with
`name`), where it sits in custody like an item.

    names    name    -> {owner, expires, created}     (name without the ".art" suffix)
    primary  address -> name                          (the name an address chose to be shown as)

Life cycle at block height h:
    active     h <  expires                            the name resolves to its owner and can be moved or sold
    grace      expires <= h < expires + GRACE          only a renewal is possible (by anybody)
    free       h >= expires + GRACE and not in custody anyone may register it again

Resolution (not consensus, see `resolve`): an active name that is not in custody resolves to its owner. A primary
entry is shown only while that address owns the name and the name is active.
"""
from typing import Optional

from . import constants as C
from .assets import CUSTODY_PREFIX, check_keys, is_custody, is_int, pool_fee, valid_holder_address

SUFFIX = ".art"
_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def valid_artname(name) -> bool:
    return (isinstance(name, str) and C.ARTNAME_MIN_LEN <= len(name) <= C.ARTNAME_MAX_LEN
            and all(c in _CHARS for c in name) and name[0] != "-" and name[-1] != "-")


def yearly_price(name: str) -> int:
    n = len(name)
    return {3: C.ARTNAME_PRICE_3, 4: C.ARTNAME_PRICE_4, 5: C.ARTNAME_PRICE_5}.get(n, C.ARTNAME_PRICE_6)


def recent_miners(bc, block_index: int) -> list:
    """`miner` of the NAME_FEE_WINDOW blocks before `block_index` (genesis excluded)."""
    return [b.miner for b in bc.chain[max(1, block_index - C.NAME_FEE_WINDOW):block_index]]


def split_fee(bc, ctx, tx, block_index: int, amount: int) -> None:
    """Rules v10: NAME_FEE_MINERS_BPS to the miners of the last NAME_FEE_WINDOW blocks in proportion to the blocks each
    found (paid in address order, rounded down), NAME_FEE_GRANTS_BPS to GRANTS_ADDRESS, the rest to the validator pool."""
    from collections import Counter
    from .assets import pay
    from .security import is_valid_address
    miners_part = amount * C.NAME_FEE_MINERS_BPS // 10_000
    grants_part = amount * C.NAME_FEE_GRANTS_BPS // 10_000
    paid = 0
    found = Counter(m for m in recent_miners(bc, block_index) if is_valid_address(m))
    blocks = sum(found.values())
    for addr in sorted(found):
        share = miners_part * found[addr] // blocks
        pay(ctx, tx, addr, share)
        paid += share
    if C.GRANTS_ADDRESS:
        pay(ctx, tx, C.GRANTS_ADDRESS, grants_part)
        paid += grants_part
    pool_fee(ctx, amount - paid)


def strip_suffix(s: str) -> str:
    s = s.strip().lower()
    return s[:-len(SUFFIX)] if s.endswith(SUFFIX) else s


def is_active(rec: dict, height: int) -> bool:
    return height < rec["expires"]


def _years(d) -> Optional[int]:
    y = d.get("years")
    return y if is_int(y) and 1 <= y <= C.ARTNAME_MAX_YEARS else None


def name_amount(bc, tx_type: str, d) -> Optional[int]:
    """Artoshi a name_register / name_renew must carry (yearly price x years). None = invalid payload."""
    if not isinstance(d, dict) or not valid_artname(d.get("name")):
        return None
    y = _years(d)
    return yearly_price(d["name"]) * y if y else None


def name_register(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("name", "years")) or not valid_artname(d["name"]) or not _years(d):
        return "Invalid name_register payload"
    name = d["name"]
    rec = st.get("names", name)
    if rec is not None:
        if block_index < rec["expires"] + C.ARTNAME_GRACE_BLOCKS:
            return "Name is taken"
        if is_custody(rec["owner"]):
            # rules v16: a listing must end before the name expires, so past the grace period this one can never sell. It used to
            # keep the name from everybody for ever, without another year being paid. (An auction can be settled by anybody.)
            lid = rec["owner"][len(CUSTODY_PREFIX):]
            if block_index < C.RULES_V16_HEIGHT or st.get("listings", lid, {}).get("name") != name:
                return "Name is taken"
            st.drop("listings", lid, u)
    st.put("names", name, {"owner": tx.sender, "expires": block_index + d["years"] * C.ARTNAME_YEAR_BLOCKS,
                           "created": block_index}, u)
    split_fee(bc, ctx, tx, block_index, name_amount(bc, tx.tx_type, d))   # without any app fee
    return None


def name_renew(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("name", "years")) or not valid_artname(d["name"]) or not _years(d):
        return "Invalid name_renew payload"
    rec = st.get("names", d["name"])
    if rec is None:
        return "Name not found"
    if block_index >= rec["expires"] + C.ARTNAME_GRACE_BLOCKS and not is_custody(rec["owner"]):
        return "Name has expired; register it again"
    expires = rec["expires"] + d["years"] * C.ARTNAME_YEAR_BLOCKS
    if expires - block_index > C.ARTNAME_MAX_YEARS * C.ARTNAME_YEAR_BLOCKS:
        return "A name can be paid at most ARTNAME_MAX_YEARS years ahead"
    rec = dict(rec)
    rec["expires"] = expires
    st.put("names", d["name"], rec, u)
    split_fee(bc, ctx, tx, block_index, name_amount(bc, tx.tx_type, d))   # without any app fee
    return None


def owned_active(st, name, sender: str, block_index: int):
    """(record, error) for a name the sender owns and that is active."""
    rec = st.get("names", name) if isinstance(name, str) else None
    if rec is None:
        return None, "Name not found"
    if rec["owner"] != sender:
        return None, "Not your name"
    if not is_active(rec, block_index):
        return None, "Name has expired"
    return rec, None


def name_transfer(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("name", "to")):
        return "Invalid name_transfer payload"
    rec, err = owned_active(st, d["name"], tx.sender, block_index)
    if err:
        return err
    if not valid_holder_address(d["to"]) or d["to"] == tx.sender:
        return "Invalid recipient address"
    rec = dict(rec)
    rec["owner"] = d["to"]
    st.put("names", d["name"], rec, u)
    return None


def name_set_primary(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    """`name` = one of the sender's active names, or "" to clear the primary name."""
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("name",)) or not isinstance(d["name"], str):
        return "Invalid name_set_primary payload"
    if d["name"] == "":
        if st.get("primary", tx.sender) is None:
            return "No primary name is set"
        st.drop("primary", tx.sender, u)
        return None
    _, err = owned_active(st, d["name"], tx.sender, block_index)
    if err:
        return err
    st.put("primary", tx.sender, d["name"], u)
    return None


# -- reading (REST, wallets): not consensus ---------------------------------------------------------------

def resolve(st, name: str, height: int) -> Optional[str]:
    """The address an active name points to, else None."""
    rec = st.get("names", strip_suffix(name)) if isinstance(name, str) else None
    if rec is None or not is_active(rec, height) or is_custody(rec["owner"]):
        return None
    return rec["owner"]


def primary_of(st, addr: str, height: int) -> Optional[str]:
    name = st.get("primary", addr)
    if name and resolve(st, name, height) == addr:
        return name
    return None


def status(rec: dict, height: int) -> str:
    if is_custody(rec["owner"]):
        return "for_sale"
    if height < rec["expires"]:
        return "active"
    if height < rec["expires"] + C.ARTNAME_GRACE_BLOCKS:
        return "grace"
    return "free"
