"""InstantLock (docs/31-instant-lock.md, rules v12): validators promise within seconds that a payment is the only transaction
its sender can make with that nonce, and are slashed if they break the promise.

Node-local state only (like the ChainLock `locked_height`): the ilocks a node has seen are not part of the consensus state
and are never hashed. The one consensus piece is the slashing evidence (`actions.slash_evidence_problem`, kinds "ilock" and
"ilock_attest").

An ilock is signed like an attestation, as a transaction tuple that can never be a valid transaction:
    sender = validator, recipient = zero, amount = 0, fee = 0, nonce = height (the validator's tip),
    timestamp = 0, tx_type = "ilock", memo = canonical JSON {"from": S, "nonce": N, "tx": T}, chain_id
"""
import json
import re
from typing import Dict, Optional, Tuple

from . import constants as C

ILOCK_TYPE = "ilock"
# D3: transactions whose validity depends only on the sender's own balance and nonce
LOCKABLE_TYPES = frozenset({"transfer", "art_multisend", "token_transfer", "token_multisend"})
ILOCK_NEW, ILOCK_KNOWN = "new", "known"
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SENDER = re.compile(r"[A-Za-z0-9]{1,128}")        # addresses: the memo JSON is then the same bytes in every implementation
ZERO_ADDR = "0" * 64


def ilock_memo(sender: str, nonce: int, txh: str) -> str:
    return json.dumps({"from": sender, "nonce": int(nonce), "tx": txh}, separators=(",", ":"), sort_keys=True)


def ilock_tx(chain_id: str, validator: str, height: int, sender: str, nonce: int, txh: str, pk: str = "", sig: str = ""):
    """The transaction tuple an ilock signature covers (never valid as a transaction: tx_type "ilock" is unknown to blocks)."""
    from .models import Transaction
    return Transaction(sender=validator, recipient=ZERO_ADDR, amount=0, fee=0, nonce=int(height), timestamp=0,
                       tx_type=ILOCK_TYPE, memo=ilock_memo(sender, nonce, txh), public_key=pk, chain_id=chain_id,
                       signature=sig)


def sign_ilock(wallet, chain_id: str, height: int, sender: str, nonce: int, txh: str) -> dict:
    """What a validator sends: the P2P / REST `ilock` message."""
    t = ilock_tx(chain_id, wallet.address, height, sender, nonce, txh, wallet.public_key_hex)
    return {"validator": wallet.address, "pk": wallet.public_key_hex, "height": int(height), "from": sender,
            "nonce": int(nonce), "tx": txh, "chain_id": chain_id, "sig": wallet.sign(t.tx_hash())}


def ilock_signature_ok(chain_id: str, validator: str, pk: str, height: int, sender: str, nonce: int, txh: str,
                       sig: str) -> bool:
    from .sigscheme import verify_sender
    t = ilock_tx(chain_id, validator, height, sender, nonce, txh, pk, sig)
    try:
        ok, _kind, _msg = verify_sender(validator, pk, sig, t.tx_hash())
    except Exception:
        return False
    return bool(ok)


def message_problem(m) -> Optional[str]:
    """Shape of an ilock message (before any signature or chain check)."""
    keys = {"validator", "pk", "height", "from", "nonce", "tx", "sig"}
    if not isinstance(m, dict) or not keys <= set(m) or not set(m) <= keys | {"chain_id"}:
        return "Invalid ilock"
    for k in ("validator", "pk", "from", "tx", "sig"):
        if not isinstance(m[k], str) or not m[k]:
            return "Invalid ilock"
    for k in ("height", "nonce"):
        if not isinstance(m[k], int) or isinstance(m[k], bool) or m[k] < 0:
            return "Invalid ilock"
    if not _HEX64.fullmatch(m["tx"]) or not _SENDER.fullmatch(m["from"]):
        return "Invalid ilock"
    return None


class ILockStore:
    """ilocks per (sender, nonce): {tx hash: {validator: message}}. A validator found signing two transactions for one
    (sender, nonce) is kept in `equivocations` (slashing evidence, kind "ilock")."""

    def __init__(self):
        self.by_key: Dict[Tuple[str, int], Dict[str, Dict[str, dict]]] = {}
        self.equivocations: Dict[Tuple[str, str, int], Tuple[dict, dict]] = {}
        self.locked: Dict[Tuple[str, int], str] = {}          # (sender, nonce) -> tx hash, once over the threshold
        self.locked_at: Dict[str, float] = {}                 # tx hash -> unix time the lock was seen (for latency stats)
        self.changes = 0                                       # bumped on every new ilock (the node saves the store when it moved)
        self.key_of: Dict[str, Tuple[str, int]] = {}           # tx hash -> (sender, nonce): ilock_status without a walk

    def add(self, m: dict) -> str:
        key = (m["from"], m["nonce"])
        per_tx = self.by_key.setdefault(key, {})
        for other, sigs in per_tx.items():
            if other != m["tx"] and m["validator"] in sigs:
                self.equivocations.setdefault((m["validator"], m["from"], m["nonce"]), (sigs[m["validator"]], m))
        sigs = per_tx.setdefault(m["tx"], {})
        self.key_of[m["tx"]] = key
        if m["validator"] in sigs:
            return ILOCK_KNOWN
        sigs[m["validator"]] = m
        self.changes += 1
        return ILOCK_NEW

    def weight_of(self, key, txh: str, ws: Dict[str, int]) -> int:
        return sum(ws.get(v, 0) for v in self.by_key.get(key, {}).get(txh, {}))

    def evaluate(self, key, ws: Dict[str, int], now: float) -> Optional[str]:
        """Mark (sender, nonce) locked when one transaction holds > 2/3 of the capped weight (D1). Returns the tx hash."""
        if key in self.locked:
            return self.locked[key]
        total = sum(ws.values())
        if not total:
            return None
        for txh in self.by_key.get(key, {}):
            if 3 * self.weight_of(key, txh, ws) > 2 * total:
                self.locked[key] = txh
                self.locked_at.setdefault(txh, now)
                return txh
        return None

    def prune(self, mined_nonce_of, tip: int):
        """Forget (sender, nonce) pairs older than the lifetime (D8). A mined pair is kept as long as an unmined one
        (MAX_REORG_DEPTH blocks): an ilock for the OTHER transaction may still arrive (a node that was cut off, a restart),
        and that is what a validator needs to show its own promise never became a lock (votes(); rules v13). It used to go
        as soon as it was mined: testnet 3 (19 December) lost the only proof that way and ChainLock waited 144 blocks.
        `mined_nonce_of` is kept for the callers; the age alone decides."""
        drop = []
        for key, per_tx in self.by_key.items():
            newest = max((m["height"] for sigs in per_tx.values() for m in sigs.values()), default=0)
            if len(per_tx) > 1:
                # a contested (sender, nonce): kept while a validator may still need to show that the losing transaction
                # could no longer become a lock (votes(); rules v13), whether or not one of them is mined
                if newest < tip - 2 * C.MAX_REORG_DEPTH:
                    drop.append(key)
            elif newest < tip - C.MAX_REORG_DEPTH:
                drop.append(key)
        for key in drop:
            for txh in self.by_key.pop(key, {}):
                self.locked_at.pop(txh, None)
                self.key_of.pop(txh, None)
            self.locked.pop(key, None)
        old = [k for k, (a, b) in self.equivocations.items() if b["height"] < tip - C.MAX_REORG_DEPTH]
        for k in old:
            self.equivocations.pop(k, None)

    def messages(self, limit: Optional[int] = None) -> list:
        """Every ilock held, contested (sender, nonce) pairs first (the ones a validator's proof depends on), newest first."""
        keys = sorted(self.by_key.items(), key=lambda kv: (len(kv[1]) < 2,
                      -max((m["height"] for s in kv[1].values() for m in s.values()), default=0)))
        out = []
        for _, per_tx in keys:
            for sigs in per_tx.values():
                out.extend(sigs.values())
            if limit is not None and len(out) >= limit:
                return out[:limit]
        return out


def attest_conflict(blocks, promises: dict, height: Optional[int] = None):
    """(sender, nonce) if one of `blocks` (a block and its ancestors) contains a transaction that contradicts one of the
    validator's ilock promises {(sender, nonce): {"tx": hash, "h": height}}; else None. A validator must not attest such a
    block or any block built on it (D5, slashable as kind "ilock_attest").

    Exactly what the slashing rule (actions.ilock_evidence_problem) counts, no more: a USER transaction (an attestation's
    nonce is a block height, not the sender's nonce), in a block at or after the promise's height, and -- when `height`,
    the block to attest, is given -- no more than MAX_REORG_DEPTH blocks below it. Without that window one contradicted
    promise kept a validator from ever attesting again, and every round re-read every block since its oldest promise."""
    if not promises:
        return None
    from .blockchain import USER_TYPES
    floor = height - C.MAX_REORG_DEPTH if height is not None else None
    for b in blocks:
        if floor is not None and b.index < floor:
            continue
        for t in b.transactions[1:]:
            if t.tx_type not in USER_TYPES:
                continue
            p = promises.get((t.sender, t.nonce))
            if p is not None and b.index >= int(p.get("h", 0)) and p["tx"] != t.tx_hash():
                return (t.sender, t.nonce)
    return None
