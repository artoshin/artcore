"""ArtCoin -- Mining pool (share-based proportional payout)

Not a PPS/PROP hybrid -- a plain PROP (proportional) pool: distributes
reward to each member proportional to their share of the total weighted
shares submitted. The pool operator (pool_address) takes a fixed cut
(fee_pct).
"""

import math
import re
from collections import defaultdict
from typing import Dict, Tuple

MAX_FEE_PCT = 0.10                # audit #12: the operator fee is bounded (and must be a real number)
_SEEN_MAX = 100_000


class MiningPool:
    def __init__(self, pool_address: str, name: str = "", fee_pct: float = 0.01):
        if not isinstance(fee_pct, (int, float)) or isinstance(fee_pct, bool) or not math.isfinite(fee_pct) \
                or not 0.0 <= fee_pct <= MAX_FEE_PCT:
            raise ValueError(f"fee_pct must be between 0 and {MAX_FEE_PCT}")
        self._seen_shares = set()
        self.pool_address = pool_address
        self.name          = name or pool_address
        self.fee_pct       = fee_pct
        self.members: Dict[str, dict] = {}          # address -> {"shares": int, "weight": float}

    def join(self, address: str) -> Tuple[bool, str]:
        if address in self.members:
            return False, "Already a member"
        self.members[address] = {"shares": 0, "weight": 0.0}
        return True, f"{address[:20]}... joined"

    def leave(self, address: str) -> Tuple[bool, str]:
        if address not in self.members:
            return False, "Not a member"
        del self.members[address]
        return True, "left"

    def submit_share(self, address: str, share_hash: str,
                     weight: float = 1.0) -> Tuple[bool, str]:
        if address not in self.members:
            return False, "Must join the pool first"
        # audit #12: the weight is NEVER taken from the member (it could be huge, negative or NaN): every accepted share
        # counts exactly 1. A share hash must be 64 lowercase hex digits and can be submitted once per pool.
        if not isinstance(share_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", share_hash):
            return False, "Invalid share hash"
        if share_hash in self._seen_shares:
            return False, "Duplicate share"
        if len(self._seen_shares) >= _SEEN_MAX:
            self._seen_shares.clear()
        self._seen_shares.add(share_hash)
        m = self.members[address]
        m["shares"] += 1
        m["weight"] += 1.0
        return True, f"Share received (total {m['shares']})"

    def distribute_reward(self, total_reward: float) -> Dict[str, float]:
        """
        Distribute the block reward to members using the PROP method.
        pool_address takes the fee_pct cut, and the remainder is split
        among members proportional to their share weight.
        """
        pool_fee  = total_reward * self.fee_pct
        remaining = total_reward - pool_fee
        total_w   = sum(m["weight"] for m in self.members.values())

        payouts: Dict[str, float] = {self.pool_address: round(pool_fee, 8)}
        if total_w > 0:
            for addr, m in self.members.items():
                if m["weight"] > 0:
                    payouts[addr] = round(remaining * m["weight"] / total_w, 8)

        # Clear share counters for the next round (PROP: fresh each round)
        for m in self.members.values():
            m["shares"] = 0
            m["weight"] = 0.0

        return payouts

    def stats(self) -> dict:
        return {
            "pool_address": self.pool_address,
            "name":         self.name,
            "members":      len(self.members),
            "total_weight": sum(m["weight"] for m in self.members.values()),
        }

    def to_dict(self) -> dict:
        return {
            "pool_address": self.pool_address,
            "name":         self.name,
            "fee_pct":      self.fee_pct,
            "members":      dict(self.members),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MiningPool":
        pool = cls(d["pool_address"], name=d.get("name", ""),
                  fee_pct=d.get("fee_pct", 0.01))
        pool.members = dict(d.get("members", {}))
        return pool
