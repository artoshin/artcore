"""ArtCoin -- Property-based tests (Hypothesis)

In a large system like Bitcoin Core, checking "things that must hold
for any input" (invariants) against many random values -- on top of unit
tests -- helps find edge cases nobody specifically thought of. This
checks the most important consensus invariants: hash determinism,
serialization round-trips, unit conversion, and the UTXO balance never
going negative.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from hypothesis import given, strategies as st, settings, assume, HealthCheck

from artcoin.core.models import Transaction, Block, merkle_root
from artcoin.core.units import art_to_artoshi, artoshi_to_art, artoshi_to_str, ARTOSHI
from artcoin.core.utxo import UTXOSet


# -- Transaction: serialization round-trip, hash determinism ------------------

@given(
    sender=st.text(min_size=4, max_size=64),
    recipient=st.text(min_size=4, max_size=64),
    amount=st.integers(min_value=0, max_value=21_000_000 * ARTOSHI),
    fee=st.integers(min_value=0, max_value=ARTOSHI),
    nonce=st.integers(min_value=0, max_value=2**32),
    timestamp=st.integers(min_value=0, max_value=2**32),
)
@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_tx_roundtrip_and_hash_determinism(sender, recipient, amount, fee, nonce, timestamp):
    tx = Transaction(sender=sender, recipient=recipient, amount=amount,
                     fee=fee, nonce=nonce, timestamp=timestamp)
    # Round-trip: the object restored via to_dict -> from_dict must give the identical hash
    tx2 = Transaction.from_dict(tx.to_dict())
    assert tx.tx_hash() == tx2.tx_hash()
    # Hash determinism: computing twice with the same values gives the identical result
    assert tx.tx_hash() == tx.tx_hash()
    # A hash is always 64 hex characters (SHA-256)
    h = tx.tx_hash()
    assert len(h) == 64
    int(h, 16)   # verify it's valid hex
    # the amount/fee/nonce/timestamp consensus fields must stay int
    assert isinstance(tx.amount, int) and isinstance(tx.fee, int)
    assert isinstance(tx.timestamp, int)


@given(amount=st.integers(min_value=0, max_value=21_000_000 * ARTOSHI))
@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_tx_amount_change_changes_hash(amount):
    tx1 = Transaction(sender="A", recipient="B", amount=amount, fee=0, nonce=1, timestamp=1)
    tx2 = Transaction(sender="A", recipient="B", amount=amount + 1, fee=0, nonce=1, timestamp=1)
    assert tx1.tx_hash() != tx2.tx_hash()


# -- Block hash determinism -----------------------------------------------------

@given(
    index=st.integers(min_value=0, max_value=10**7),
    prev_hash=st.text(alphabet="0123456789abcdef", min_size=64, max_size=64),
    timestamp=st.integers(min_value=0, max_value=2**32),
    nonce=st.integers(min_value=0, max_value=2**32),
    difficulty=st.integers(min_value=0, max_value=64),
)
@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_block_hash_deterministic(index, prev_hash, timestamp, nonce, difficulty):
    b1 = Block(index=index, transactions=[], previous_hash=prev_hash,
              timestamp=timestamp, nonce=nonce, miner="M", difficulty=difficulty,
              merkle_root="0"*64)
    b2 = Block(index=index, transactions=[], previous_hash=prev_hash,
              timestamp=timestamp, nonce=nonce, miner="M", difficulty=difficulty,
              merkle_root="0"*64)
    assert b1.compute_hash() == b2.compute_hash()

    b3 = Block(index=index, transactions=[], previous_hash=prev_hash,
              timestamp=timestamp, nonce=nonce + 1, miner="M", difficulty=difficulty,
              merkle_root="0"*64)
    assert b1.compute_hash() != b3.compute_hash()


# -- Unit conversion: art_to_artoshi / artoshi_to_art round-trip ---------------

@given(artoshi=st.integers(min_value=0, max_value=21_000_000 * ARTOSHI))
@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_artoshi_roundtrip_exact(artoshi):
    """artoshi -> ART string -> artoshi must round-trip EXACTLY (lossless)."""
    art_str = artoshi_to_str(artoshi)
    back    = art_to_artoshi(art_str)
    assert back == artoshi


@given(artoshi=st.integers(min_value=1, max_value=21_000_000 * ARTOSHI))
@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_art_to_artoshi_never_invents_value(artoshi):
    """art_to_artoshi must never produce a value larger than the input (truncation only)."""
    art_val = artoshi_to_art(artoshi)
    result  = art_to_artoshi(art_val)
    assert result <= artoshi


# -- Merkle root: order sensitivity, determinism -------------------------------

@given(st.lists(st.text(alphabet="0123456789abcdef", min_size=64, max_size=64),
                min_size=1, max_size=50))
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_merkle_deterministic(hashes):
    assert merkle_root(hashes) == merkle_root(hashes)
    assert len(merkle_root(hashes)) == 64


@given(st.lists(st.text(alphabet="0123456789abcdef", min_size=64, max_size=64),
                min_size=2, max_size=20, unique=True))
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_merkle_order_sensitive(hashes):
    reversed_hashes = list(reversed(hashes))
    assume(reversed_hashes != hashes)
    assert merkle_root(hashes) != merkle_root(reversed_hashes)


# -- UTXO invariants: balance never negative, matches unspent sum ----------------

@given(st.lists(
    st.tuples(st.integers(min_value=0, max_value=99), st.integers(min_value=1, max_value=10**12)),
    min_size=0, max_size=50))
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_utxo_balance_never_negative_and_matches_unspent(ops):
    us = UTXOSet()
    owner = "ART1test"
    for i, (spend_flag, amount) in enumerate(ops):
        us.add(f"tx{i}", 0, owner, amount, i)
        if spend_flag % 2 == 0:
            # Attempt to spend a random one of the previous UTXOs
            us.spend(f"tx{i}", 0)

    bal = us.get_balance(owner)
    assert bal >= 0
    unspent_sum = sum(u.amount for u in us.get_utxos(owner))
    assert bal == unspent_sum
