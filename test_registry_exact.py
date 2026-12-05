"""L2 (decision): the Python registry keeps ART floats for its record fields, but every decision converts them with
fixed.to_sat / from_sat (integer artoshi maths). That is exact for every amount up to MAX_SUPPLY, which is what keeps the
Python reference and the integer Rust core identical (test_rust_parity.py). This test pins the property so a future change
that breaks it fails loudly."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hypothesis import given, settings, strategies as st

from artcoin.core import constants as C
from artcoin.core.fixed import from_sat, to_sat


@settings(max_examples=3000, deadline=None)
@given(st.integers(min_value=0, max_value=C.MAX_SUPPLY))
def test_artoshi_survive_the_float_round_trip(n):
    assert to_sat(from_sat(n)) == n


@settings(max_examples=1000, deadline=None)
@given(st.integers(min_value=0, max_value=C.MAX_SUPPLY // 2), st.integers(min_value=0, max_value=C.MAX_SUPPLY // 2))
def test_sums_made_in_artoshi_stay_exact(a, b):
    assert to_sat(from_sat(to_sat(from_sat(a)) + to_sat(from_sat(b)))) == a + b


def test_the_edges():
    for n in (0, 1, 10 ** 8 - 1, C.MAX_SUPPLY - 1, C.MAX_SUPPLY, 2 ** 51 - 1):
        assert to_sat(from_sat(n)) == n
