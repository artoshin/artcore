"""Every constant is classified, and every consensus constant is part of the parameter hash that peers compare."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.consensus_params import (DERIVED, LOCAL_ONLY, canonical_text, consensus_params, export_dict, params_hash)


def test_every_uppercase_constant_is_classified():
    """A constant added to constants.py must be put in one of three places on purpose: exported (= consensus, hashed), LOCAL_ONLY (node
    policy that may differ between nodes) or DERIVED (a form of something already exported). Forgetting is how a node ends up on other
    rules without anyone noticing."""
    exported = set(consensus_params())
    names = {n for n in dir(C) if n.isupper()}
    unclassified = names - exported - set(LOCAL_ONLY) - set(DERIVED)
    assert not unclassified, f"classify these constants in artcoin/core/consensus_params.py: {sorted(unclassified)}"
    assert not (set(DERIVED) & exported) and not (set(DERIVED) & set(LOCAL_ONLY))


def test_local_policy_is_not_hashed_but_everything_else_is():
    base = params_hash()
    text = canonical_text(consensus_params())
    for k in LOCAL_ONLY:
        assert f'"{k}"' not in text
    for k in consensus_params():
        if k in LOCAL_ONLY:
            continue
        assert f'"{k}":' in text, k
    # changing any single consensus constant changes the hash
    for k in consensus_params():
        if k in LOCAL_ONLY or not hasattr(C, k):
            continue
        old = getattr(C, k)
        if not isinstance(old, int) or isinstance(old, bool):
            continue
        setattr(C, k, old + 1)
        try:
            assert params_hash() != base, f"{k} is not covered by the parameter hash"
        finally:
            setattr(C, k, old)
    assert params_hash() == base


def test_rules_version_and_shield_notes_are_part_of_it():
    p = consensus_params()
    assert p["RULES_VERSION"] == C.RULES_VERSION
    assert [p[f"SHIELD_DENOM_ART_{i}"] for i in range(len(C.SHIELD_DENOMS_ART))] == list(C.SHIELD_DENOMS_ART)
    C.RULES_VERSION += 1
    try:
        assert params_hash() != "x" and f'"RULES_VERSION":{C.RULES_VERSION}' in canonical_text(consensus_params())
    finally:
        C.RULES_VERSION -= 1


def test_the_export_writes_big_integers_as_strings_the_hash_text_is_unchanged():
    e = export_dict()
    assert e["MAX_TOKEN_SUPPLY"] == str(C.MAX_TOKEN_SUPPLY)
    assert all(isinstance(v, (int, str)) for v in e.values())
    assert f'"MAX_TOKEN_SUPPLY":{C.MAX_TOKEN_SUPPLY}' in canonical_text(consensus_params())
