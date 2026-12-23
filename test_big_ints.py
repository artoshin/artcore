"""An integer in a memo must fit 128 bits on both nodes. Python has no limit and Rust read such a number as "not an integer": one fair mint
with "end": 10^40 was valid here and invalid there, and the network split. (golden_chain_assets_wide.json replays the same in Rust.)"""
import json
import os
import re

import pytest

from artcoin.core.actions import _json
from test_assets import Env
from test_custody_ids import FAIR

HERE = os.path.dirname(os.path.abspath(__file__))


class T:
    def __init__(self, memo):
        self.memo = memo


@pytest.mark.parametrize("n,ok", [(2 ** 127 - 1, True), (-2 ** 127, True), (2 ** 127, False), (-2 ** 127 - 1, False), (10 ** 40, False)])
def test_the_limit(n, ok):
    for v in ({"a": n}, {"a": [1, {"b": n}]}):
        assert (_json(T(json.dumps(v))) == v) is ok
        assert (_json(T(json.dumps(v))) is None) is not ok
    assert _json(T('{"a":true,"b":1e40}')) == {"a": True, "b": 1e40}


@pytest.mark.parametrize("key", ["start", "end", "premine_unlock"])
def test_a_fair_mint_with_a_huge_height_is_refused(key):
    env = Env()
    d = dict(FAIR, **{key: 10 ** 40})
    assert "Invalid" in env.reject(env.alice.asset_tx(env.bc, "token_fair_create", d, 0))


def test_the_golden_chain_has_such_numbers():
    text = open(os.path.join(HERE, "docs", "golden_chain_assets_wide.json")).read()
    assert max(len(x) for x in re.findall(r"\d{39,}", text)) >= 40 and str(2 ** 127) in text and str(2 ** 127 - 1) in text
