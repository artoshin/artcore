"""The mempool's list of pending transactions, with indexes.

`Blockchain.pending_tx` stays a plain-looking list (code and tests append to it, filter it into a new list, index it),
but every lookup the node makes for each incoming transaction used to walk the whole list under the chain lock: the
duplicate check hashed every pending transaction, the nonce chain and RBF scanned for the sender. With a 5,000-entry
mempool under a flood that is the same kind of lock hold that stopped nodes on testnet 3. Here those lookups are
dictionary reads, kept up to date by every way the list can change.
"""
from typing import Dict, List


class Mempool(list):
    """A list of Transaction with `by_hash` (tx hash -> tx) and `of_sender(addr)` (that sender's txs, in list order).
    Any mutation keeps them in step; `version` counts mutations (a cache key for callers)."""

    # -- indexes ---------------------------------------------------------------------------------------------------
    def _ix(self):
        d = self.__dict__
        if "_h" not in d:                    # made by copy/pickle (list.__new__ without __init__) or not built yet
            self._rebuild()
        return d

    def _rebuild(self):
        h: Dict[str, object] = {}
        s: Dict[str, List[object]] = {}
        for t in list.__iter__(self):
            h[t.tx_hash()] = t
            s.setdefault(t.sender, []).append(t)
        self.__dict__["_h"], self.__dict__["_s"] = h, s
        self.__dict__["version"] = self.__dict__.get("version", 0) + 1

    def _add(self, t):
        d = self._ix()
        d["_h"][t.tx_hash()] = t
        d["_s"].setdefault(t.sender, []).append(t)
        d["version"] += 1

    def _drop(self, t):
        d = self._ix()
        h = t.tx_hash()
        if d["_h"].get(h) is t:
            del d["_h"][h]
        lst = d["_s"].get(t.sender)
        if lst is not None:
            for i, x in enumerate(lst):
                if x is t:
                    del lst[i]
                    break
            if not lst:
                del d["_s"][t.sender]
        d["version"] += 1

    @property
    def by_hash(self) -> dict:
        return self._ix()["_h"]

    def has_hash(self, h: str) -> bool:
        return h in self._ix()["_h"]

    def of_sender(self, sender: str) -> list:
        return list(self._ix()["_s"].get(sender, ()))

    def senders(self) -> dict:
        """sender -> its pending transactions (a copy, list order)."""
        return {k: list(v) for k, v in self._ix()["_s"].items()}

    # -- every way a list changes ----------------------------------------------------------------------------------
    def __init__(self, items=()):
        super().__init__(items)
        self._rebuild()

    def append(self, t):
        super().append(t)
        self._add(t)

    def extend(self, items):
        items = list(items)
        super().extend(items)
        for t in items:
            self._add(t)

    def __iadd__(self, items):
        self.extend(items)
        return self

    def insert(self, i, t):
        super().insert(i, t)
        self._add(t)

    def remove(self, t):
        super().remove(t)
        self._drop(t)

    def pop(self, i=-1):
        t = super().pop(i)
        self._drop(t)
        return t

    def clear(self):
        super().clear()
        self._rebuild()

    def __setitem__(self, i, v):
        if isinstance(i, slice):
            super().__setitem__(i, v)
            self._rebuild()
            return
        old = list.__getitem__(self, i)
        super().__setitem__(i, v)
        self._drop(old)
        self._add(v)

    def __delitem__(self, i):
        super().__delitem__(i)
        self._rebuild()

    def __reduce_ex__(self, protocol):      # copy / pickle as a Mempool, indexes rebuilt on first use
        return (Mempool, (list(self),))
