"""A busy mempool asks for a higher fee (node policy, not consensus): the normal minimum up to half full, then 2x at 60 %,
4x, 8x, 16x, and 32x when full, back at once when it drains. And the mempool's indexes (core/mempool.py) stay exact."""
import copy
import pickle
import random

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.fee_market import FeeMarket
from artcoin.core.mempool import Mempool
from artcoin.core.models import Transaction


def tx(sender, nonce, fee, kind="transfer"):
    return Transaction(sender=sender, recipient="b" * 64, amount=10_000, fee=fee, nonce=nonce, tx_type=kind,
                       memo="", signature="ab" * 36, public_key="cd" * 33)


def pool(monkeypatch, size=100):
    monkeypatch.setattr(C, "MAX_MEMPOOL_SIZE", size)
    bc = Blockchain.__new__(Blockchain)
    bc.pending_tx = []
    bc.ilock_conflict = lambda t: False
    bc.validate_tx = lambda t, readd=False: (True, "ok")
    bc.is_ilocked = lambda t: False
    return bc


def fill(bc, n):
    for i in range(n):
        bc.pending_tx.append(tx(f"f{len(bc.pending_tx)}", 1, 10**9))


def test_the_multiplier_follows_the_fill(monkeypatch):
    bc = pool(monkeypatch, size=100)
    want = {0: 1, 30: 1, 50: 1, 59: 1, 60: 2, 69: 2, 70: 4, 80: 8, 90: 16, 99: 16, 100: 32, 140: 32}
    for n, m in want.items():
        assert bc.mempool_fee_multiplier(n) == m, (n, m)


def test_a_busy_mempool_refuses_a_cheap_transaction_and_takes_one_that_pays(monkeypatch):
    bc = pool(monkeypatch, size=100)
    fill(bc, 80)                                         # 80 % -> 8x
    cheap = tx("u", 1, 0)
    base = cheap.calc_min_fee()
    cheap.fee = base * 8 - 1
    ok, msg = bc._add_transaction(cheap)
    assert not ok and msg.startswith("Network busy: fee too low") and "8x" in msg and str(base * 8) in msg
    assert bc._add_transaction(tx("u", 1, base * 8))[0]


def test_the_fee_falls_back_as_soon_as_the_mempool_drains(monkeypatch):
    bc = pool(monkeypatch, size=100)
    fill(bc, 95)
    assert bc.mempool_fee_multiplier() == 16
    bc.pending_tx = bc.pending_tx[:40]                  # a block took most of it
    assert bc.mempool_fee_multiplier() == 1
    t = tx("u", 1, 0); t.fee = t.calc_min_fee()
    assert bc._add_transaction(t)[0]


def test_a_transaction_coming_back_from_a_reorg_is_not_refused_for_its_fee(monkeypatch):
    bc = pool(monkeypatch, size=100)
    fill(bc, 90)
    t = tx("u", 1, 0); t.fee = t.calc_min_fee()
    assert not bc._add_transaction(t)[0]
    assert bc._add_transaction(t, _readd=True)[0]


def test_the_fee_quote_is_never_below_what_the_mempool_asks(monkeypatch):
    fm = FeeMarket()
    for mult in (1, 2, 8, 32):
        rec = fm.recommend(4_000, max_mempool=5_000, tx_size_bytes=715, min_mult=mult)
        need = max(715 * C.FEE_PER_BYTE, C.MIN_TX_FEE) * mult
        assert rec["min_fee"] == need and rec["min_multiplier"] == mult and rec["busy"] == (mult > 1)
        for tier in ("no_priority", "low_priority", "medium_priority", "high_priority"):
            assert rec[tier]["total_fee"] >= need


def test_the_mempool_indexes_stay_exact_through_every_kind_of_change():
    rnd = random.Random(7)
    m = Mempool()
    made = 0

    def new():
        nonlocal made
        made += 1
        return tx(f"s{rnd.randrange(6)}", made, 1000 + made)

    for _ in range(600):
        op = rnd.randrange(9)
        if op < 3 or not m:
            m.append(new())
        elif op == 3:
            m.insert(rnd.randrange(len(m) + 1), new())
        elif op == 4:
            m.pop(rnd.randrange(len(m)))
        elif op == 5:
            m.remove(m[rnd.randrange(len(m))])
        elif op == 6:
            m[rnd.randrange(len(m))] = new()
        elif op == 7:
            del m[rnd.randrange(len(m))]
        else:
            m.extend([new(), new()])
        assert m.by_hash == {t.tx_hash(): t for t in m}
        for s in {t.sender for t in m} | {"s0", "nobody"}:
            assert m.of_sender(s) == [t for t in m if t.sender == s] or sorted(map(id, m.of_sender(s))) == sorted(
                id(t) for t in m if t.sender == s)
    for c in (copy.copy(m), copy.deepcopy(m), pickle.loads(pickle.dumps(m))):
        assert isinstance(c, Mempool) and [t.tx_hash() for t in c] == [t.tx_hash() for t in m]
        assert set(c.by_hash) == set(m.by_hash)


def test_assigning_a_plain_list_gives_an_indexed_mempool(monkeypatch):
    bc = pool(monkeypatch)
    a, b = tx("x", 1, 5000), tx("y", 1, 5000)
    bc.pending_tx = [a, b]
    assert isinstance(bc.pending_tx, Mempool) and bc.pending_tx.has_hash(a.tx_hash())
    bc.pending_tx = [t for t in bc.pending_tx if t is not a]
    assert not bc.pending_tx.has_hash(a.tx_hash()) and bc.pending_tx.of_sender("y") == [b]


def test_adding_to_a_full_mempool_does_not_hash_every_pending_transaction(monkeypatch):
    """The duplicate check used to hash the whole mempool for each incoming transaction, under the chain lock."""
    bc = pool(monkeypatch, size=10_000)
    monkeypatch.setattr(Blockchain, "MEMPOOL_FEE_MAX_MULT", 1)
    for i in range(3_000):
        bc.pending_tx.append(tx(f"p{i}", 1, 5000))
    calls = {"n": 0}
    real = Transaction.tx_hash

    def counting(self):
        calls["n"] += 1
        return real(self)
    monkeypatch.setattr(Transaction, "tx_hash", counting)
    for i in range(50):
        assert bc._add_transaction(tx(f"new{i}", 1, 5000))[0]
    assert calls["n"] < 50 * 5                         # a few per transaction, not 3,000


def test_an_empty_network_quotes_the_minimum_whatever_busy_blocks_paid_before():
    """Testnet, 18 December: mempool 0 %, yet "medium" quoted 122 artoshi/vB (12x the minimum) from the stress tests'
    blocks, and blocks without user transactions never moved that history."""
    fm = FeeMarket()
    for _ in range(10):
        fm.update([(120 * 400, 400)] * 50)            # busy blocks paying 120 artoshi/vB
    rec = fm.recommend(0, max_mempool=5_000, tx_size_bytes=440)
    assert rec["low_priority"]["rate"] == rec["medium_priority"]["rate"] == C.FEE_PER_BYTE
    assert rec["high_priority"]["rate"] == 2 * C.FEE_PER_BYTE
    for _ in range(10):
        fm.update([])                                  # ten blocks with nobody paying
    assert fm._fee_rate_history[-10:] == [C.FEE_PER_BYTE] * 10


def test_a_congested_mempool_still_uses_what_blocks_paid():
    fm = FeeMarket()
    for _ in range(10):
        fm.update([(120 * 400, 400)] * 50)
    rec = fm.recommend(4_000, max_mempool=5_000, tx_size_bytes=440)     # more than half a block waiting
    assert rec["medium_priority"]["rate"] > 10 * C.FEE_PER_BYTE
