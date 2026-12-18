"""A full mempool gives a better-paying transaction the place of the lowest fee rate, and never drops an accepted
transaction for any other reason (the old rule evicted everything under a threshold at 95 % fill, after answering "ok":
805 of 5000 flood transactions vanished in the testnet stress test)."""
from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction


def tx(sender, nonce, fee, memo=""):
    return Transaction(sender=sender, recipient="b" * 64, amount=10_000, fee=fee, nonce=nonce, tx_type="transfer",
                       memo=memo, signature="ab" * 36, public_key="cd" * 33)


def pool(monkeypatch, size=5, locked=()):
    monkeypatch.setattr(C, "MAX_MEMPOOL_SIZE", size)
    monkeypatch.setattr(Blockchain, "MEMPOOL_FEE_MAX_MULT", 1)    # eviction alone (the busy fee: test_mempool_busy_fee.py)
    bc = Blockchain.__new__(Blockchain)
    bc.pending_tx = []
    bc.ilock_conflict = lambda t: False
    bc.validate_tx = lambda t, readd=False: (True, "ok")
    bc.is_ilocked = lambda t: (t.sender, t.nonce) in locked
    return bc


def test_accepted_transactions_are_never_dropped_while_filling(monkeypatch):
    bc = pool(monkeypatch, size=100)
    for i in range(100):
        assert bc._add_transaction(tx(f"s{i}", 1, 1_000 + i))[0]
    assert len(bc.pending_tx) == 100                       # the old rule dropped cheap ones from 95 on


def test_full_pool_replaces_the_lowest_rate_only_for_a_higher_rate(monkeypatch):
    bc = pool(monkeypatch)
    for i, fee in enumerate([9000, 7000, 12000, 6000, 8000]):
        assert bc._add_transaction(tx(f"s{i}", 1, fee))[0]
    ok, msg = bc._add_transaction(tx("new", 1, 6000))      # same rate as the cheapest: refused, told the rate it needs
    assert not ok and msg.startswith("Mempool full (min fee rate ")
    ok, msg = bc._add_transaction(tx("new", 1, 6500))
    assert ok and len(bc.pending_tx) == 5
    assert all(t.fee != 6000 for t in bc.pending_tx)       # exactly the cheapest one left
    assert sorted(t.fee for t in bc.pending_tx) == [6500, 7000, 8000, 9000, 12000]


def test_only_the_last_nonce_of_a_sender_is_given_up(monkeypatch):
    bc = pool(monkeypatch, size=4)
    bc._add_transaction(tx("a", 1, 5000)); bc._add_transaction(tx("a", 2, 9000))   # a's first is the cheapest, not last
    bc._add_transaction(tx("b", 1, 7000)); bc._add_transaction(tx("c", 1, 8000))
    assert bc._add_transaction(tx("new", 1, 20000))[0]
    left = {(t.sender, t.nonce) for t in bc.pending_tx}
    assert ("a", 1) in left and ("b", 1) not in left      # b (7000) went, not a's nonce 1 (it would strand a's nonce 2)


def test_own_queue_and_locked_payments_are_never_victims(monkeypatch):
    bc = pool(monkeypatch, size=2, locked={("x", 1)})
    bc._add_transaction(tx("x", 1, 1000)); bc._add_transaction(tx("y", 1, 2000))
    assert bc._add_transaction(tx("y", 2, 99999)) == (False, "Mempool full")           # only own tx and a locked one
    assert bc._add_transaction(tx("z", 1, 99999))[0]
    assert {t.sender for t in bc.pending_tx} == {"x", "z"}                               # the locked payment stayed


def test_replace_by_fee_works_in_a_full_pool(monkeypatch):
    bc = pool(monkeypatch, size=2)
    bc._add_transaction(tx("a", 1, 5000)); bc._add_transaction(tx("b", 1, 5000))
    ok, msg = bc._add_transaction(tx("a", 1, 6000))
    assert ok and msg.startswith("RBF") and len(bc.pending_tx) == 2


def test_a_full_pool_refuses_a_cheap_newcomer_without_validating_it(monkeypatch):
    bc = pool(monkeypatch, size=2)
    bc._add_transaction(tx("a", 1, 5000)); bc._add_transaction(tx("b", 1, 5000))
    calls = []
    bc.validate_tx = lambda t, readd=False: (calls.append(t), (True, "ok"))[1]
    ok, msg = bc._add_transaction(tx("c", 1, 4000))
    assert not ok and msg.startswith("Mempool full (min fee rate") and calls == []   # answered at once under a flood


def test_the_same_transaction_sent_again_is_a_duplicate_not_an_rbf(monkeypatch):
    bc = pool(monkeypatch, size=5)
    t = tx("a", 1, 5000)
    assert bc._add_transaction(t)[0]
    assert bc._add_transaction(tx("a", 1, 5000)) == (False, "Duplicate transaction")
