"""
ArtCoin -- UTXO Set
Provides O(1) lookup for balance calculations.
Uses a UTXO cache instead of scanning the whole chain.

all amounts (amount, balance) are int artoshi -- float +
round(...,8) removed. Integer arithmetic means no accumulating rounding
error at all.
"""

import sys
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Tuple, Optional
from collections import defaultdict

from . import constants as C


_SLOTS = {"slots": True} if sys.version_info >= (3, 10) else {}    # Python 3.9: plain dataclass


@dataclass(**_SLOTS)          # every unspent output of the chain lives in memory: no per-instance __dict__
class UTXO:
    tx_hash:   str
    out_idx:   int
    owner:     str
    amount:    int
    block_idx: int
    spent:     bool = False
    mint:      int  = 0         # lock kind: 0 = none, 1 = newly created money (coinbase / claim): locked for COINBASE_MATURITY blocks,
                                # 2 = money paid out of a shield / staking pool (unshield): locked for UNSHIELD_DELAY blocks

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "UTXO":
        d = dict(d)
        d["amount"] = int(d["amount"])
        d["owner"] = sys.intern(d["owner"])       # one copy per address, not one per output
        return cls(**d)


class UTXOSet:
    """
    UTXO (Unspent Transaction Output) Set.
    A simplified version of Bitcoin's model.

    Advantages:
    - get_balance() -> O(1) lookup time
    - Double-spend detection -> simple
    - Chain scan -> not needed
    """

    def __init__(self):
        self._utxos: Dict[str, UTXO] = {}          # "tx_hash:idx" -> UTXO
        self._by_owner: Dict[str, List[str]] = defaultdict(list)  # addr -> [keys]
        self._balances: Dict[str, int] = defaultdict(int)
        self._mints: Dict[str, List[str]] = defaultdict(list)   # owner -> keys of mint outputs that may still be immature
        self._supply = 0            # audit #5: running total of unspent artoshi (total_supply() used to scan every UTXO)

    def owners(self) -> list:
        """List of every address with at least 1 UTXO"""
        return list(self._by_owner.keys())

    def _key(self, tx_hash: str, out_idx: int) -> str:
        return f"{tx_hash}:{out_idx}"

    def add(self, tx_hash: str, out_idx: int, owner: str,
            amount: int, block_idx: int, mint: int = 0):
        """Add a new UTXO (`mint`: lock kind -- 1 newly created money, 2 an unshield payout; locked until it has matured)"""
        amount = int(amount)
        if amount <= 0: return
        k = self._key(tx_hash, out_idx)
        owner = sys.intern(owner)
        utxo = UTXO(tx_hash=tx_hash, out_idx=out_idx,
                    owner=owner, amount=amount, block_idx=block_idx, mint=int(mint))
        self._utxos[k] = utxo
        self._by_owner[owner].append(k)
        if mint:
            self._mints[owner].append(k)
        self._balances[owner] += amount
        self._supply += amount

    def spend(self, tx_hash: str, out_idx: int) -> Optional[UTXO]:
        """Spend a UTXO (mark it spent)"""
        k = self._key(tx_hash, out_idx)
        utxo = self._utxos.get(k)
        if not utxo or utxo.spent:
            return None
        utxo.spent = True
        self._balances[utxo.owner] -= utxo.amount
        self._supply -= utxo.amount
        del self._utxos[k]              # a spent output is never read again (see _deduct)
        return utxo

    def get_balance(self, address: str) -> int:
        """O(1) balance (int artoshi)"""
        return max(0, self._balances.get(address, 0))

    @staticmethod
    def _mature(u: "UTXO", at_block: int) -> bool:
        """May `u` be spent by a transaction in block `at_block`? (unlocked outputs always; a mint after COINBASE_MATURITY
        blocks; an unshield payout after UNSHIELD_DELAY blocks)"""
        if not u.mint:
            return True
        wait = int(C.UNSHIELD_DELAY) if int(u.mint) == 2 else int(C.COINBASE_MATURITY)
        return u.block_idx + wait <= at_block

    def immature(self, address: str, at_block: int) -> int:
        """Artoshi of `address` that were minted too recently to be spent in block `at_block`."""
        total = 0
        for k in self._mints.get(address, ()):
            u = self._utxos.get(k)
            if u and not u.spent and not self._mature(u, at_block):
                total += u.amount
        return total

    def get_spendable(self, address: str, at_block: int) -> int:
        """Balance that a transaction in block `at_block` can actually spend (total minus immature mints)."""
        return max(0, self._balances.get(address, 0) - self.immature(address, at_block))

    def get_utxos(self, address: str) -> List[UTXO]:
        """All of an address's unspent UTXOs"""
        return [self._utxos[k] for k in self._by_owner.get(address, [])
                if k in self._utxos and not self._utxos[k].spent]

    def is_unspent(self, tx_hash: str, out_idx: int) -> bool:
        k = self._key(tx_hash, out_idx)
        u = self._utxos.get(k)
        return u is not None and not u.spent

    def process_block(self, block) -> None:
        """Apply all of a block's transactions to the UTXO set"""
        for tx in block.transactions:
            # Add the output
            if tx.recipient not in ("0"*64, "ArtCoin_Genesis"):
                self.add(tx.tx_hash(), 0, tx.recipient,
                         tx.amount, block.index, mint=(1 if tx.tx_type == "coinbase" else 0))
            # Spend the input (uses the sender's oldest UTXOs)
            if tx.sender not in ("0"*64,) and tx.tx_type != "coinbase":
                self._deduct(tx.sender, tx.amount + tx.fee, block.index,
                             ref=tx.tx_hash())
        self._prune_mints(block.index)

    def _prune_mints(self, block_idx: int) -> None:
        """Forget mint outputs that are spent or already mature for every block from `block_idx` on (the immature list stays tiny)."""
        for owner in list(self._mints):
            keep = [k for k in self._mints[owner]
                    if k in self._utxos and not self._utxos[k].spent and not self._mature(self._utxos[k], block_idx)]
            if keep:
                self._mints[owner] = keep
            else:
                del self._mints[owner]

    def _deduct(self, address: str, total: int, block_idx: int = 0, ref: str = ""):
        """
        Deduct an amount from an address's UTXOs (FIFO + change).
        Bitcoin-style: fully spends the UTXOs consumed, and returns the
        difference (change) as a new UTXO.
        All amounts are int artoshi, so there's no accumulating rounding error.
        """
        remaining   = int(total)
        if remaining <= 0:
            # (B1) a negative total used to fall through to the
            # change logic below and MINT `-total` new artoshi out of nothing.
            return
        total_spent = 0

        keys = self._by_owner.get(address)
        if keys:
            # audit #5: spent keys are dropped from the owner's list, so a long-lived address no longer pays for its
            # whole history on every spend (the FIFO order among the UNSPENT outputs is unchanged)
            live = []
            for i, k in enumerate(keys):
                u = self._utxos.get(k)
                if not u or u.spent:
                    continue
                if remaining <= 0:
                    live.extend(x for x in keys[i:] if x in self._utxos and not self._utxos[x].spent)
                    break
                if not self._mature(u, block_idx):      # newly minted money cannot pay for anything yet
                    live.append(k)
                    continue
                u.spent = True
                # Spent outputs are DELETED (they used to stay in the set for ever, marked spent: on testnet, block 59,634,
                # they made 57 MB of a 99 MB chainstate, copied into every snapshot and every reorg anchor). Nothing reads
                # them: balances, FIFO order, the state hash and the Rust node use unspent outputs only, change keys never
                # depend on the set's size (every spend passes `ref`), and a reorg rebuilds from an anchor + replay.
                del self._utxos[k]
                self._balances[address] -= u.amount
                self._supply -= u.amount
                total_spent += u.amount
                remaining   -= u.amount
            keys[:] = live

        # Add the change UTXO back
        change = total_spent - total
        if change > 0:
            # (C) the key used time.time(), so two nodes replaying the
            # same block produced different UTXO keys (state could never be
            # compared byte-for-byte). It is now derived from the spending
            # tx's hash (unique per tx) -- identical on every node.
            import hashlib
            change_key = hashlib.sha256(
                f"change:{address}:{total_spent}:{block_idx}:"
                f"{ref or len(self._utxos)}".encode()
            ).hexdigest()
            self.add(change_key, 99, address, change, block_idx)

    def rebuild_from_chain(self, chain: list) -> None:
        """Fully rebuild the UTXO set from the chain"""
        self._utxos.clear()
        self._by_owner.clear()
        self._balances.clear()
        self._mints.clear()
        self._supply = 0
        for block in chain:
            self.process_block(block)

    def total_supply(self) -> int:
        return self._supply

    def to_dict(self) -> dict:
        # rows, not one json object per output: the field names were most of the bytes (release64). Creation order kept:
        # spending is FIFO over it. from_dict() still reads the older {"utxos": {key: {...}}} form.
        return {
            "rows":     [[u.tx_hash, u.out_idx, u.owner, u.amount, u.block_idx, u.mint]
                         for u in self._utxos.values() if not u.spent],
            "balances": dict(self._balances),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "UTXOSet":
        us = cls()
        for row in d.get("rows", ()):
            txh, idx, owner, amount, height, mint = row
            us.add(txh, int(idx), owner, int(amount), int(height), mint=int(mint))
        for k, v in d.get("utxos", {}).items():
            if v.get("spent"):
                continue                    # snapshots written before release63 still list them
            us._utxos[k] = UTXO.from_dict(v)
            us._by_owner[v["owner"]].append(k)
            if v.get("mint"):
                us._mints[v["owner"]].append(k)
        us._balances = defaultdict(int, {sys.intern(k): int(v) for k, v in d.get("balances", {}).items()})
        us._supply = sum(u.amount for u in us._utxos.values() if not u.spent)
        return us
