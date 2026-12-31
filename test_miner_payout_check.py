"""The standalone miner: it mines only templates that pay its own address, it searches without pauses, and the compiled
search (artcoin_core) and the Python search both give blocks a node accepts."""
import copy
import importlib.util
import json
import os
import threading
import time

import pytest

from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, Transaction, merkle_root
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet


def _load(monkeypatch=None, rust=True):
    if monkeypatch is not None:
        monkeypatch.setenv("ARTCOIN_NO_RUST", "0" if rust else "1")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artcoin", "miner", "standalone.py")
    spec = importlib.util.spec_from_file_location("standalone_payout", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def chain():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    me, other = Wallet("me"), Wallet("other")
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, me.address))[0]
    for k in range(3):                                        # an odd layer in the merkle tree, a memo that is not ASCII
        tx = me.create_tx(bc, other.address, 1.0 + k, memo="₳ мир") if k == 0 else me.create_tx(bc, other.address, 1.0 + k)
        assert bc.add_transaction(tx)[0]
    return bc, me, other


def _cand(bc, addr, **kw):
    return json.loads(json.dumps(bc.create_candidate(addr, **kw).to_dict()))


def test_an_honest_template_passes(chain):
    bc, me, _ = chain
    sa = _load()
    c = _cand(bc, me.address)
    assert len(c["transactions"]) >= 2
    assert sa.template_problem(c, me.address) is None
    for t in c["transactions"]:
        assert sa.tx_hash_of(t) == Transaction.from_dict(t).tx_hash()
    for n in range(8):
        hs = [f"{k:064x}" for k in range(n)]
        assert sa.merkle_root(hs) == merkle_root(hs)


def test_every_way_to_take_the_reward_is_seen(chain):
    bc, me, thief = chain
    sa = _load()
    good = _cand(bc, me.address)
    assert "ArtNFT would go to " + thief.address in sa.template_problem(_cand(bc, thief.address), me.address)
    assert "reward would go to " + thief.address in sa.template_problem(_cand(bc, me.address, payout=thief.address), me.address)

    c = copy.deepcopy(good); stolen = _cand(bc, me.address, payout=thief.address)
    c["merkle_root"] = stolen["merkle_root"]                  # shows my reward, but the header commits to another block
    assert "does not match" in sa.template_problem(c, me.address)

    c = copy.deepcopy(good); c["transactions"].append(dict(c["transactions"][0], recipient=thief.address))
    assert "reward transaction" in sa.template_problem(c, me.address)
    c = copy.deepcopy(good); c["transactions"] = []
    assert "reward transaction" in sa.template_problem(c, me.address)
    for broken in ({"index": 5}, dict(good, transactions=None), dict(good, transactions=[1]), dict(good, transactions=[{}]),
                   dict(good, miner=None), dict(good, merkle_root=None)):
        assert sa.template_problem(broken, me.address)


class _Resp:
    status_code = 200

    def __init__(self, d): self.d = d
    def json(self): return self.d


def test_a_cheating_node_is_skipped_for_the_next_one(chain, monkeypatch, capsys):
    bc, me, thief = chain
    sa = _load()
    asked = []

    class HR:
        @staticmethod
        def get(url, params=None, timeout=None):
            asked.append(url)
            return _Resp(_cand(bc, me.address, payout=thief.address if "bad" in url else None))
    monkeypatch.setattr(sa, "hr", HR)
    nodes = "https://bad.example,https://good.example"
    assert sa.get_candidate(nodes, me.address)["transactions"][0]["recipient"] == me.address
    out = capsys.readouterr().out
    assert "does not pay you" in out and thief.address in out and "switched to node https://good.example" in out
    asked.clear(); sa.get_candidate(nodes, me.address)
    assert asked == ["https://good.example/mine/candidate"]          # stays with the honest one
    with pytest.raises(sa.BadTemplate):
        sa.get_candidate("https://bad.example", me.address)


def test_the_loop_never_mines_for_a_cheating_node(monkeypatch):
    sa = _load()
    sleeps = []
    def nap(s):
        sleeps.append(s)
        if len(sleeps) == 3: raise KeyboardInterrupt
    def bad(n, a): raise sa.BadTemplate("x")
    monkeypatch.setattr(sa, "get_stats", lambda n: {"height": 0})
    monkeypatch.setattr(sa, "get_candidate", bad)
    monkeypatch.setattr(sa, "mine_block_local", lambda *a, **k: pytest.fail("mined for a node that does not pay"))
    monkeypatch.setattr(sa.time, "sleep", nap)
    try:
        sa.standalone_mine("https://x.example", {"address": Wallet("a").address})
    except KeyboardInterrupt:
        pass
    assert sleeps == [30, 30, 30]


def test_plain_http_to_another_machine_is_pointed_out():
    sa = _load()
    bad = "http://seed1.artcoin.network,http://149.28.21.138:5001,seed2.example:5001"
    assert sa.insecure_nodes(bad) == bad.split(",")
    assert sa.insecure_nodes("http://localhost:5001,http://127.0.0.1:5001,http://[::1]:5001,http://192.168.1.7:5001,"
                             "http://mybox:5001,http://mybox.local:5001,https://seed1.artcoin.network") == []


def _hard(bits=60):
    from artcoin.core.difficulty import compact_from_bits
    return {"index": 7, "previous_hash": "ab" * 32, "merkle_root": "cd" * 32, "timestamp": 1_792_000_000,
            "miner": Wallet("m").address, "difficulty": compact_from_bits(bits), "transactions": []}


@pytest.mark.parametrize("rust", [True, False])
def test_a_search_goes_on_until_the_template_is_due_for_a_refresh(monkeypatch, rust):
    sa = _load(monkeypatch, rust)
    if rust and not sa.HAVE_CORE: pytest.skip("artcoin_core is not installed")
    assert sa.HAVE_CORE is rust
    monkeypatch.setattr(sa, "PROGRESS_SECS", 0.1)
    slow = lambda: time.sleep(0.5)                             # a node far away: the search does not wait for it
    c = _hard(); t0 = time.time()
    assert sa.mine_block_local(c, c["difficulty"], workers=1, stale_check=slow, refresh=2.0) is None
    took = time.time() - t0
    assert 2.0 <= took < 4.0
    prefix, suffix, _ = sa.header_parts(c, c["difficulty"])
    n = 4_000_000 if rust else 400_000
    t0 = time.time()
    (sa._core.search_parallel(prefix, suffix, sa.target_of(c["difficulty"]), 0, n, 1) if rust
     else sa.search_range(prefix, suffix, sa.target_of(c["difficulty"]), 0, n))
    assert sa.TOTAL["hashes"] / took > 0.5 * n / (time.time() - t0)     # (the real figure is ~95 %; CI machines are noisy)
    for _ in range(40):                                        # the tip watch ends with the search
        if not any(isinstance(t, sa._TipWatch) for t in threading.enumerate()): break
        time.sleep(0.05)
    else:
        pytest.fail("the tip watch still runs")


@pytest.mark.parametrize("rust,workers", [(True, 1), (True, 3), (False, 1), (False, 2)])
def test_a_newer_tip_ends_the_search(monkeypatch, rust, workers):
    sa = _load(monkeypatch, rust)
    monkeypatch.setattr(sa, "PROGRESS_SECS", 0.1)
    c = _hard(); t0 = time.time()
    assert sa.mine_block_local(c, c["difficulty"], workers=workers, stale_check=lambda: True) is None
    assert time.time() - t0 < 6


@pytest.mark.parametrize("rust,workers", [(True, 1), (True, 2), (False, 1), (False, 2)])
def test_blocks_of_both_searches_are_accepted(chain, monkeypatch, rust, workers):
    from artcoin.core import constants as Cn
    bc, me, _ = chain
    sa = _load(monkeypatch, rust)
    if rust and not sa.HAVE_CORE: pytest.skip("artcoin_core is not installed")
    c = _cand(bc, me.address); h0 = bc.height
    assert sa.template_problem(c, me.address) is None
    res = sa.mine_block_local(c, c["difficulty"], workers=workers, refresh=60)
    ok, msg = bc.submit_block(Block.from_dict(json.loads(json.dumps(res))))
    assert ok, msg
    assert bc.height == h0 + 1 and bc.chain[-1].miner == me.address
