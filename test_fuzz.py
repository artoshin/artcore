"""ArtCoin -- Fuzz tests for deserialization (Step 5: reliability)

Data arriving over the network (Transaction/Block JSON, P2P wire
messages) must NEVER be trusted external input. One malformed message
must never take down the whole node -- the point here isn't "what should
be returned for bad input", but proving that "bad input never crashes
the node, and only ever raises an expected type of exception".
"""
import sys, os, json, random
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from hypothesis import given, strategies as st, settings, HealthCheck

from artcoin.core.models import Transaction, Block
from artcoin.network.p2p import encode_msg, decode_msg, MAGIC

ALLOWED_EXC = (KeyError, ValueError, TypeError, AttributeError,
              IndexError, OverflowError)


# -- Transaction.from_dict fuzz -------------------------------------------------

@given(st.dictionaries(
    keys=st.sampled_from(["sender","recipient","amount","fee","nonce",
                          "timestamp","tx_type","memo","signature",
                          "public_key","chain_id","extra_junk"]),
    values=st.one_of(
        st.none(), st.text(max_size=50), st.integers(),
        st.floats(allow_nan=True, allow_infinity=True),
        st.lists(st.integers(), max_size=5), st.booleans()),
    max_size=12))
@settings(max_examples=500, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_transaction_from_dict_never_crashes_uncontrolled(d):
    try:
        tx = Transaction.from_dict(d)
        # If it succeeds, the consensus fields must at least be int
        assert isinstance(tx.amount, int)
        assert isinstance(tx.fee, int)
        assert isinstance(tx.nonce, int)
        assert isinstance(tx.timestamp, int)
    except ALLOWED_EXC:
        pass   # An expected type of error -- allowed


# -- Block.from_dict fuzz -------------------------------------------------------

@given(st.dictionaries(
    keys=st.sampled_from(["index","transactions","previous_hash","timestamp",
                          "nonce","miner","difficulty","merkle_root","hash",
                          "art_score","nft","extra_junk"]),
    values=st.one_of(
        st.none(), st.text(max_size=50), st.integers(),
        st.floats(allow_nan=True, allow_infinity=True),
        st.lists(st.dictionaries(st.text(max_size=10), st.integers(), max_size=3), max_size=3),
        st.booleans()),
    max_size=12))
@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_block_from_dict_never_crashes_uncontrolled(d):
    try:
        Block.from_dict(d)
    except ALLOWED_EXC:
        pass


# -- P2P wire message fuzz: random bytes must never crash decode_msg ------------

@given(st.binary(min_size=0, max_size=200))
@settings(max_examples=500, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_decode_msg_random_bytes_never_crashes(data):
    result = decode_msg(data)
    assert result is None or isinstance(result, tuple)


@given(st.binary(min_size=24, max_size=24).map(lambda b: MAGIC + b[4:]))
@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
def test_decode_msg_valid_magic_random_rest_never_crashes(data):
    """Magic bytes correct, but everything else fully random -- decode_msg must not crash."""
    result = decode_msg(data)
    assert result is None or isinstance(result, tuple)


def test_decode_msg_truncated_body():
    """checksum correct but the body is truncated (a message cut off over the network)."""
    full = encode_msg("ping", {"nonce": 1})
    for cut in range(len(full)):
        assert decode_msg(full[:cut]) in (None,) or isinstance(decode_msg(full[:cut]), tuple)


def test_decode_msg_oversized_length_field_rejected():
    """Length header claims a false value (DoS: an attempt to over-allocate memory)."""
    cmd_bytes = b"block".ljust(12, b"\x00")
    fake_length = (10**9).to_bytes(4, "little")   # falsely claims 1GB
    checksum = b"\x00\x00\x00\x00"
    data = MAGIC + cmd_bytes + fake_length + checksum + b"tiny"
    assert decode_msg(data) is None   # exceeds MAX_MSG_SIZE, so immediately rejected


# -- Wallet.from_dict / load() malformed file fuzz -------------------------------

def test_wallet_load_malformed_json(tmp_path):
    from artcoin.wallet.wallet import Wallet
    p = tmp_path / "bad_wallet.json"
    p.write_text("{not valid json!!")
    with pytest.raises((json.JSONDecodeError, ValueError)):
        Wallet.load(str(p))


def test_wallet_load_missing_fields(tmp_path):
    from artcoin.wallet.wallet import Wallet
    p = tmp_path / "wallet.json"
    p.write_text(json.dumps({"label": "x"}))   # missing address/keys
    with pytest.raises(KeyError):
        Wallet.load(str(p))
