"""ArtCoin -- Dynamic fee market (mempool.space-style, artoshi/vB rates)

fees are now quoted as a RATE (artoshi per byte, "artoshi/vB" --
mirrors Bitcoin's sat/vB) instead of a flat total-artoshi-per-tx number.
A rate is what actually determines confirmation priority (a bigger tx
needs more total fee for the SAME priority), and it's what lets the UI
show a mempool.space-style "No/Low/Medium/High Priority" fee card where
the person picks a rate and sees the resulting total fee for their
specific tx size.

All amounts are int artoshi throughout (median/average of a set of
integers uses integer division, so the result is always a whole artoshi
count -- no float drift between nodes recommending a fee).
"""

from typing import List, Tuple
from .constants import MIN_TX_FEE, FEE_PER_BYTE
from .models import FEE_TYPES
from .units import artoshi_to_str


class FeeMarket:
    """
    Bitcoin's fee market model, adapted to quote artoshi/vB rates.
    Rates rise automatically as the mempool fills up.
    """

    # Tier multipliers, applied to the recent-blocks median rate (x10 scale
    # for integer math). Roughly mirrors mempool.space's own gap between
    # its "No Priority" and "High Priority" tiers.
    TIER_MULTIPLIERS_X10 = {
        "no_priority":     2,    # 0.2x -- may take several+ blocks
        "low_priority":    8,    # 0.8x -- next few blocks
        "medium_priority": 20,   # 2.0x -- next 1-2 blocks
        "high_priority":   30,   # 3.0x -- next block, high confidence
    }

    def __init__(self):
        self._fee_rate_history: List[int] = []  # recent blocks' median artoshi/vB rate

    def update(self, fee_size_pairs: List[Tuple[int, int]]):
        """
        Called every time a block confirms.
        fee_size_pairs: [(fee: int artoshi, size_bytes: int), ...] for that
        block's fee-paying transactions -- the caller derives this from
        each tx's own .fee and .size_bytes().
        """
        rates = [fee // size for fee, size in fee_size_pairs if size > 0]
        if rates:
            median_rate = sorted(rates)[len(rates)//2]
            self._fee_rate_history.append(int(median_rate))
            if len(self._fee_rate_history) > 100:
                self._fee_rate_history = self._fee_rate_history[-100:]

    def recommend(self, mempool_size: int, max_mempool: int = 5000,
                 tx_size_bytes: int = 250) -> dict:
        """
        mempool.space-style 4-tier fee recommendation, in artoshi/vB:
        - no_priority:     may take several+ blocks to confirm
        - low_priority:    confirms within the next few blocks
        - medium_priority: confirms within 1-2 blocks
        - high_priority:   confirms in the next block, high confidence

        Each tier also includes the resulting total fee (int artoshi) for
        a `tx_size_bytes`-byte tx, for direct display (mirrors
        mempool.space's own "0.2 sat/vB / $0.02" card).
        """
        fill_rate = mempool_size / max(max_mempool, 1)
        min_rate  = max(FEE_PER_BYTE, 1)

        if self._fee_rate_history:
            recent    = self._fee_rate_history[-10:]
            base_rate = sum(recent) // len(recent)
        else:
            base_rate = min_rate

        # Rate rises as the mempool fills (integer scale, in tenths)
        fill_multiplier_x10 = 10 + int(fill_rate * 30)   # 1.0 + fill*3.0, x10 scale
        base_rate = max(base_rate * fill_multiplier_x10 // 10, min_rate)

        result = {
            "unit":             "artoshi/vB",
            "mempool_fill_pct": round(fill_rate * 100, 1),
            "tx_size_bytes":    tx_size_bytes,
        }
        for tier, mult_x10 in self.TIER_MULTIPLIERS_X10.items():
            rate = max(min_rate, base_rate * mult_x10 // 10)
            result[tier] = {
                "rate":      rate,
                "total_fee": rate * tx_size_bytes,
            }

        # Backward-compatible flat aliases (some callers still read a
        # single slow/normal/fast total-fee number rather than the tiered
        # dict above).
        result["slow"]   = result["low_priority"]["total_fee"]
        result["normal"] = result["medium_priority"]["total_fee"]
        result["fast"]   = result["high_priority"]["total_fee"]
        result["base_fee"] = base_rate * tx_size_bytes

        return result

    def min_relay_fee(self, mempool_size: int,
                      max_mempool: int = 5000, tx_size_bytes: int = 250) -> int:
        """The minimum total fee to enter the mempool (eviction threshold, int artoshi)"""
        if mempool_size < max_mempool * 0.5:
            return MIN_TX_FEE
        # Threshold rises once the mempool is 50%+ full
        fill = mempool_size / max_mempool
        rate = max(FEE_PER_BYTE, 1) * (1 + (fill - 0.5) * 4)
        return max(int(rate * tx_size_bytes), MIN_TX_FEE)

    def evict_low_fee_txs(self, pending_tx: list,
                          max_mempool: int = 5000) -> list:
        """When the mempool is full, evict the lowest-fee tx"""
        if len(pending_tx) < max_mempool * 0.95:
            return pending_tx
        threshold = self.min_relay_fee(len(pending_tx), max_mempool)
        evicted   = [tx for tx in pending_tx
                     if tx.fee < threshold and tx.tx_type in FEE_TYPES]
        if evicted:
            kept = [tx for tx in pending_tx if tx not in evicted]
            print(f"  Mempool evict: {len(evicted)} tx (fee < {artoshi_to_str(threshold)})")
            return kept
        return pending_tx
