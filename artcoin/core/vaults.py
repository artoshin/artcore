"""ArtCoin -- vaults (rules v9): multisig accounts, time locks / vesting and hash time-locked contracts (HTLC).

Every vault is a record of the asset ledger that holds ART (counted in meta.custody_art, like an auction bid) or
tokens (balance of the pseudo-holder "custody:<id>"). Nothing about addresses or the transaction format changes:
a vault is created, filled and emptied by signed actions, and pays out with ordinary new outputs.

Records are flat (text and integers only):
    msigs   id -> {owners: "addr,addr,..." (sorted), threshold, art, created, creator}
    mprops  id -> {msig, to, asset ("" = ART), amount, by, approvals: "addr,addr,...", created}
    locks   id -> {from, to, asset, amount, claimed, start, end, cliff, created}
    htlcs   id -> {from, to, asset, amount, hash, timeout, created}

Multisig: `msig_create` (owners, threshold) -> anybody may `msig_deposit` ART or tokens -> an owner proposes a payment
(`msig_propose`, which counts as its approval) -> other owners `msig_approve`; the payment is made by the approval that
reaches the threshold. The proposer may `msig_cancel` an open proposal.

Lock / vesting: `lock_create` locks `amount` for `to`. Nothing is free before `cliff`; from then the free part is
amount * (min(h, end) - start) / (end - start) (all of it at `end`; start == end is a plain time lock).
The beneficiary takes what is free with `lock_claim`.

HTLC: `htlc_create` locks `amount` for `to` under sha256(preimage) == hash until block `timeout`. Before the timeout
anybody may `htlc_claim` with the preimage (paid to `to`; the preimage is public in that transaction, which is what
the other side of an atomic swap needs); from the timeout on anybody may `htlc_refund` it to the creator.
"""
import hashlib
import re
from typing import Optional

from . import constants as C
from .assets import check_keys, custody_holder, is_int, next_id, pay, valid_holder_address

_HEX64 = re.compile(r"[0-9a-f]{64}")
_PREIMAGE = re.compile(r"(?:[0-9a-f]{2}){1,64}")

VAULT_TABLES = ("msigs", "mprops", "locks", "htlcs")


# -- holding ART or tokens -----------------------------------------------------------------------------------

def _asset(st, d) -> Optional[str]:
    """"" for ART, the token id for a token, None when `asset` names no token."""
    a = d.get("asset", "")
    if a == "":
        return ""
    return a if isinstance(a, str) and st.get("tokens", a) is not None else None


def _take(st, ctx, tx, asset: str, amount: int, rid: str) -> Optional[str]:
    """Move `amount` from the sender into vault `rid` (ART arrived as tx.amount, see required_amount)."""
    u = ctx["assets"]
    if asset == "":
        st.add_meta("custody_art", amount, u)
        return None
    if st.bal(asset, tx.sender) < amount:
        return "Insufficient token balance"
    st.add_bal(asset, tx.sender, -amount, u)
    st.add_bal(asset, custody_holder(rid), amount, u)
    return None


def _give(st, ctx, tx, asset: str, amount: int, rid: str, to: str) -> None:
    u = ctx["assets"]
    if amount <= 0:
        return
    if asset == "":
        st.add_meta("custody_art", -amount, u)
        pay(ctx, tx, to, amount)
    else:
        st.add_bal(asset, custody_holder(rid), -amount, u)
        st.add_bal(asset, to, amount, u)


def _amount_ok(v) -> bool:
    return is_int(v) and 0 < v <= C.MAX_TOKEN_SUPPLY


def vault_amount(bc, tx_type: str, d) -> Optional[int]:
    """ART a vault action must carry: the amount when it puts ART into a vault, else 0. None = invalid payload."""
    if not isinstance(d, dict):
        return None
    if tx_type == "art_multisend":
        return None                      # decided by art_multisend_amount (needs the sender)
    if tx_type in ("msig_deposit", "lock_create", "htlc_create"):
        if d.get("asset", "") != "":
            return 0
        a = d.get("amount")
        return a if is_int(a) and 0 < a <= C.MAX_SUPPLY else None
    return 0


def _count(st, sender: str) -> int:
    t = st.t
    return (sum(1 for r in t["msigs"].values() if r["creator"] == sender)
            + sum(1 for r in t["locks"].values() if r["from"] == sender)
            + sum(1 for r in t["htlcs"].values() if r["from"] == sender))


def _new_id(st, tx, table: str) -> Optional[str]:
    if _count(st, tx.sender) >= C.MAX_VAULTS_PER_ADDRESS:
        return None
    rid = next_id(tx)
    return None if rid in st.t[table] or rid in st.t["msigs"] or rid in st.t["locks"] or rid in st.t["htlcs"] else rid


# -- multisig -----------------------------------------------------------------------------------------------------

def msig_create(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("owners", "threshold")):
        return "Invalid msig_create payload"
    owners, k = d["owners"], d["threshold"]
    if (not isinstance(owners, list) or not (2 <= len(owners) <= C.MSIG_MAX_OWNERS)
            or not all(valid_holder_address(o) for o in owners) or len(set(owners)) != len(owners)):
        return "Invalid owners"
    if not is_int(k) or not (1 <= k <= len(owners)):
        return "Invalid threshold"
    rid = _new_id(st, tx, "msigs")
    if rid is None:
        return "Too many vaults for this address"
    st.put("msigs", rid, {"owners": ",".join(sorted(owners)), "threshold": k, "art": 0, "created": block_index,
                          "creator": tx.sender}, ctx["assets"])
    return None


def _msig(st, mid):
    return st.get("msigs", mid) if isinstance(mid, str) else None


def msig_deposit(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("msig", "amount"), ("asset",)):
        return "Invalid msig_deposit payload"
    m = _msig(st, d["msig"])
    if m is None:
        return "Multisig not found"
    asset = _asset(st, d)
    if asset is None:
        return "Token not found"
    if not _amount_ok(d["amount"]):
        return "Invalid amount"
    err = _take(st, ctx, tx, asset, d["amount"], d["msig"])
    if err:
        return err
    if asset == "":
        m = dict(m)
        m["art"] += d["amount"]
        st.put("msigs", d["msig"], m, ctx["assets"])
    return None


def _execute(st, ctx, tx, pid: str, p: dict) -> Optional[str]:
    """Pay out proposal `pid` (its approvals reached the threshold) and remove it."""
    m = dict(st.get("msigs", p["msig"]))
    if p["asset"] == "":
        if m["art"] < p["amount"]:
            return "Multisig balance is too low"
        m["art"] -= p["amount"]
        st.put("msigs", p["msig"], m, ctx["assets"])
    elif st.bal(p["asset"], custody_holder(p["msig"])) < p["amount"]:
        return "Multisig balance is too low"
    _give(st, ctx, tx, p["asset"], p["amount"], p["msig"], p["to"])
    st.drop("mprops", pid, ctx["assets"])
    return None


def msig_propose(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("msig", "to", "amount"), ("asset",)):
        return "Invalid msig_propose payload"
    m = _msig(st, d["msig"])
    if m is None:
        return "Multisig not found"
    if tx.sender not in m["owners"].split(","):
        return "Not an owner of this multisig"
    asset = _asset(st, d)
    if asset is None:
        return "Token not found"
    if not _amount_ok(d["amount"]) or (asset == "" and d["amount"] > C.MAX_SUPPLY):
        return "Invalid amount"
    if not valid_holder_address(d["to"]):
        return "Invalid recipient address"
    if sum(1 for p in st.t["mprops"].values() if p["msig"] == d["msig"]) >= C.MSIG_MAX_PROPOSALS:
        return "Too many open proposals for this multisig"
    if block_index >= C.RULES_V16_HEIGHT and (sum(1 for p in st.t["mprops"].values() if p["msig"] == d["msig"] and p["by"] == tx.sender)
                                              >= C.MSIG_MAX_PROPOSALS // len(m["owners"].split(","))):
        # each owner has his own share of the slots: one of them could fill all 50, never cancel, and freeze the money of the others
        return "You have too many open proposals for this multisig: cancel one first"
    pid = next_id(tx)
    if pid in st.t["mprops"]:
        return "Proposal id collision"
    p = {"msig": d["msig"], "to": d["to"], "asset": asset, "amount": d["amount"], "by": tx.sender,
         "approvals": tx.sender, "created": block_index}
    if m["threshold"] == 1:
        return _execute(st, ctx, tx, pid, p)
    st.put("mprops", pid, p, ctx["assets"])
    return None


def msig_approve(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("proposal",)):
        return "Invalid msig_approve payload"
    pid = d["proposal"]
    p = st.get("mprops", pid) if isinstance(pid, str) else None
    if p is None:
        return "Proposal not found"
    m = st.get("msigs", p["msig"])
    if tx.sender not in m["owners"].split(","):
        return "Not an owner of this multisig"
    approvals = p["approvals"].split(",")
    if tx.sender in approvals:
        return "Already approved"
    approvals = sorted(approvals + [tx.sender])
    p = dict(p)
    p["approvals"] = ",".join(approvals)
    if len(approvals) >= m["threshold"]:
        return _execute(st, ctx, tx, pid, p)
    st.put("mprops", pid, p, ctx["assets"])
    return None


def msig_cancel(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("proposal",)):
        return "Invalid msig_cancel payload"
    pid = d["proposal"]
    p = st.get("mprops", pid) if isinstance(pid, str) else None
    if p is None:
        return "Proposal not found"
    if p["by"] != tx.sender:
        return "Only the proposer can cancel"
    st.drop("mprops", pid, ctx["assets"])
    return None


# -- time locks and vesting ----------------------------------------------------------------------------------

def vested(lk: dict, height: int) -> int:
    if height < lk["cliff"]:
        return 0
    if height >= lk["end"]:
        return lk["amount"]
    return lk["amount"] * (height - lk["start"]) // (lk["end"] - lk["start"])


def lock_create(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("to", "amount", "start", "end"), ("cliff", "asset")):
        return "Invalid lock_create payload"
    if not valid_holder_address(d["to"]):
        return "Invalid recipient address"
    asset = _asset(st, d)
    if asset is None:
        return "Token not found"
    if not _amount_ok(d["amount"]):
        return "Invalid amount"
    start, end = d["start"], d["end"]
    cliff = d.get("cliff", start)
    if not (is_int(start) and is_int(end) and is_int(cliff) and 0 <= start <= end and start <= cliff <= end
            and block_index < end <= block_index + C.MAX_LOCK_BLOCKS):
        return "Invalid lock schedule"
    rid = _new_id(st, tx, "locks")
    if rid is None:
        return "Too many vaults for this address"
    err = _take(st, ctx, tx, asset, d["amount"], rid)
    if err:
        return err
    st.put("locks", rid, {"from": tx.sender, "to": d["to"], "asset": asset, "amount": d["amount"], "claimed": 0,
                          "start": start, "end": end, "cliff": cliff, "created": block_index}, ctx["assets"])
    return None


def lock_claim(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("lock",)):
        return "Invalid lock_claim payload"
    lid = d["lock"]
    lk = st.get("locks", lid) if isinstance(lid, str) else None
    if lk is None:
        return "Lock not found"
    if lk["to"] != tx.sender:
        return "Not your lock"
    due = vested(lk, block_index) - lk["claimed"]
    if due <= 0:
        return "Nothing to claim yet"
    _give(st, ctx, tx, lk["asset"], due, lid, lk["to"])
    if lk["claimed"] + due == lk["amount"]:
        st.drop("locks", lid, ctx["assets"])
    else:
        lk = dict(lk)
        lk["claimed"] += due
        st.put("locks", lid, lk, ctx["assets"])
    return None


# -- HTLC ---------------------------------------------------------------------------------------------------------------

def htlc_create(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("to", "amount", "hash", "timeout"), ("asset",)):
        return "Invalid htlc_create payload"
    if not valid_holder_address(d["to"]):
        return "Invalid recipient address"
    asset = _asset(st, d)
    if asset is None:
        return "Token not found"
    if not _amount_ok(d["amount"]):
        return "Invalid amount"
    if not isinstance(d["hash"], str) or not _HEX64.fullmatch(d["hash"]):
        return "Invalid hash (64 lower-case hex)"
    t = d["timeout"]
    if not is_int(t) or not (block_index < t <= block_index + C.MAX_LOCK_BLOCKS):
        return "Invalid timeout height"
    rid = _new_id(st, tx, "htlcs")
    if rid is None:
        return "Too many vaults for this address"
    err = _take(st, ctx, tx, asset, d["amount"], rid)
    if err:
        return err
    st.put("htlcs", rid, {"from": tx.sender, "to": d["to"], "asset": asset, "amount": d["amount"], "hash": d["hash"],
                          "timeout": t, "created": block_index}, ctx["assets"])
    return None


def _htlc(st, d):
    hid = d.get("htlc")
    return (hid, st.get("htlcs", hid)) if isinstance(hid, str) else (hid, None)


def htlc_claim(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("htlc", "preimage")):
        return "Invalid htlc_claim payload"
    hid, h = _htlc(st, d)
    if h is None:
        return "HTLC not found"
    if block_index >= h["timeout"]:
        return "HTLC has timed out"
    pre = d["preimage"]
    if not isinstance(pre, str) or not _PREIMAGE.fullmatch(pre) or hashlib.sha256(bytes.fromhex(pre)).hexdigest() != h["hash"]:
        return "Wrong preimage"
    _give(st, ctx, tx, h["asset"], h["amount"], hid, h["to"])
    st.drop("htlcs", hid, ctx["assets"])
    return None


def htlc_refund(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st = bc.assets
    if not check_keys(d, ("htlc",)):
        return "Invalid htlc_refund payload"
    hid, h = _htlc(st, d)
    if h is None:
        return "HTLC not found"
    if block_index < h["timeout"]:
        return "HTLC has not timed out yet"
    _give(st, ctx, tx, h["asset"], h["amount"], hid, h["from"])
    st.drop("htlcs", hid, ctx["assets"])
    return None


# -- ART multisend: one transaction pays up to MAX_BATCH_ITEMS addresses (pool payouts, airdrops) ---------------

def _art_outputs(d, sender: str):
    """[(to, amount)] of a valid art_multisend memo, else None."""
    outs = d.get("outputs") if isinstance(d, dict) and set(d) == {"outputs"} else None
    if not isinstance(outs, list) or not (1 <= len(outs) <= C.MAX_BATCH_ITEMS):
        return None
    res, total = [], 0
    for o in outs:
        if not isinstance(o, dict) or set(o) != {"to", "amount"}:
            return None
        if not valid_holder_address(o["to"]) or o["to"] == sender:
            return None
        if not is_int(o["amount"]) or not (0 < o["amount"] <= C.MAX_SUPPLY):
            return None
        total += o["amount"]
        res.append((o["to"], o["amount"]))
    return res if total <= C.MAX_SUPPLY else None


def art_multisend_amount(tx, d) -> Optional[int]:
    outs = _art_outputs(d, tx.sender)
    return sum(a for _, a in outs) if outs is not None else None


def art_multisend(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    outs = _art_outputs(d, tx.sender)
    if outs is None:
        return "Invalid art_multisend payload"
    for to, amount in outs:
        pay(ctx, tx, to, amount)
    return None


HANDLERS = {
    "art_multisend": art_multisend,
    "msig_create": msig_create, "msig_deposit": msig_deposit, "msig_propose": msig_propose,
    "msig_approve": msig_approve, "msig_cancel": msig_cancel,
    "lock_create": lock_create, "lock_claim": lock_claim,
    "htlc_create": htlc_create, "htlc_claim": htlc_claim, "htlc_refund": htlc_refund,
}


def custody_art(t: dict) -> int:
    """ART held by vaults (for the conservation check)."""
    art = sum(m["art"] for m in t["msigs"].values())
    art += sum(lk["amount"] - lk["claimed"] for lk in t["locks"].values() if lk["asset"] == "")
    art += sum(h["amount"] for h in t["htlcs"].values() if h["asset"] == "")
    return art
