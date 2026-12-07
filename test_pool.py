"""Mining pool end to end: a regtest node, the pool server and two pool miners.

Blocks found through the pool pay the coinbase to the pool and the ArtNFT to the member whose share completed the
block; once the blocks are mature the PPLNS split is paid with one art_multisend transaction."""
import importlib.util
import os
import threading
import time

import pytest
from werkzeug.serving import make_server

from artcoin.core import constants as C
from artcoin.core.regtest import mine_instant
from artcoin.network.node import create_node
from artcoin.pool import server as P
from test_assets import Env

ROOT = os.path.dirname(os.path.abspath(__file__))


def _miner_module():
    spec = importlib.util.spec_from_file_location("standalone_miner", os.path.join(ROOT, "artcoin", "miner", "standalone.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.fixture
def live(tmp_path):
    e = Env()
    out = create_node([e.bc], set(), e.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    srv = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield e, f"http://127.0.0.1:{srv.server_port}", tmp_path
    srv.shutdown()


def test_pool_pays_members_and_gives_the_artnft_to_the_finder(live):
    e, url, tmp = live
    sm = _miner_module()
    pw = sm.generate_wallet("pool")
    sm.save_wallet(pw, str(tmp / "pool.json"))
    m1, m2 = e.bob.address, e.carol.address
    pool = P.Pool(url, str(tmp / "pool.json"), fee_bps=100, min_payout=1, maturity=C.COINBASE_MATURITY,
                  state_path=str(tmp / "state.json"))
    srv = P.serve(pool, "127.0.0.1", 0)
    port = srv.server_address[1]
    assert pool.refresh()
    h0 = e.bc.height

    got = {}
    for addr in (m1, m2):
        got[addr] = sm.pool_mine("127.0.0.1", port, addr, max_shares=2, quiet=True)
    assert got == {m1: 2, m2: 2}
    deadline = time.time() + 10
    while len(pool.state["blocks"]) < 4 and time.time() < deadline:
        time.sleep(0.1)
    blocks = pool.state["blocks"]
    assert len(blocks) == 4 and e.bc.height == h0 + 4                # regtest: every share is a block
    for b in blocks:
        blk = e.bc.chain[b["height"]]
        assert blk.transactions[0].recipient == pool.address          # the ART reward goes to the pool
        assert blk.miner == b["finder"]                               # the ArtNFT to the member who found it
        assert e.bc.nfts[next(n for n in e.bc.nfts if e.bc.nfts[n].block_idx == b["height"])].owner == b["finder"]

    for _ in range(C.COINBASE_MATURITY + 1):                          # let the pool's coinbases mature
        assert e.bc.submit_block(mine_instant(e.bc, e.miner.address))[0]
    pool.mature()
    assert all(b["status"] == "confirmed" for b in pool.state["blocks"])
    bal = dict(pool.state["balances"])
    assert set(bal) == {m1, m2} and bal[m1] == bal[m2]                 # equal work, equal split
    reward = sum(b["reward"] for b in blocks)
    assert sum(bal.values()) <= reward - reward * 100 // 10_000        # minus the 1 % pool fee

    before = {a: e.bc.get_balance(a) for a in bal}
    pool.pay()
    assert pool.state["payouts"] and not pool.state["balances"]
    assert e.bc.submit_block(mine_instant(e.bc, e.miner.address))[0]
    txs = e.bc.chain[-1].transactions
    assert any(t.tx_type == "art_multisend" and t.sender == pool.address for t in txs)
    for a, v in bal.items():
        assert e.bc.get_balance(a) - before[a] == v
    srv.shutdown()


def test_share_checks():
    class FakePool:
        template = {"index": 5, "previous_hash": "00" * 32, "merkle_root": "11" * 32, "timestamp": 1, "difficulty": 0}
    prefix, suffix = P.header_parts(FakePool.template, "ART1x")
    assert prefix.endswith(b'"nonce":') and suffix.startswith(b",")
    assert P.block_target(0) == P.MAX_TARGET
