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
    assert pool.state["pending"] and not pool.state["balances"] and not pool.state["payouts"]   # in flight, durable
    assert e.bc.submit_block(mine_instant(e.bc, e.miner.address))[0]
    txs = e.bc.chain[-1].transactions
    assert any(t.tx_type == "art_multisend" and t.sender == pool.address for t in txs)
    for a, v in bal.items():
        assert e.bc.get_balance(a) - before[a] == v
    for _ in range(P.PAYOUT_CONFIRMATIONS):
        assert e.bc.submit_block(mine_instant(e.bc, e.miner.address))[0]
    pool.pay()                                                        # deep enough: recorded as paid
    assert pool.state["payouts"] and pool.state["pending"] is None and pool.state["paid"] == bal
    srv.shutdown()


def test_share_checks():
    class FakePool:
        template = {"index": 5, "previous_hash": "00" * 32, "merkle_root": "11" * 32, "timestamp": 1, "difficulty": 0}
    prefix, suffix = P.header_parts(FakePool.template, "ART1x")
    assert prefix.endswith(b'"nonce":') and suffix.startswith(b",")
    assert P.block_target(0) == P.MAX_TARGET


# -- duplicate shares (pool-wide, by hash) -----------------------------------------------------------------------------

def _fake_pool(tmp, **kw):
    sm = _miner_module()
    pw = sm.generate_wallet("pool")
    sm.save_wallet(pw, str(tmp / "pool.json"))
    tmpl = {"index": 5, "previous_hash": "00" * 32, "merkle_root": "11" * 32, "timestamp": 1,
            "difficulty": 0x1f00ffff, "transactions": [{"amount": 50 * 10 ** 8}]}
    pool = P.Pool("http://127.0.0.1:1", str(tmp / "pool.json"), state_path=str(tmp / "state.json"),
                  http_get=kw.get("get", lambda path: tmpl), http_post=kw.get("post", lambda path, d: {"ok": True}),
                  payer=kw.get("payer"))
    pool.template = tmpl
    return pool, tmpl


class _FakeConn:
    """Conn.submit without a socket."""
    def __init__(self, pool, address):
        self.pool, self.address, self.target = pool, address, P.MAX_TARGET
        self.jobs, self.window, self.sent = {}, (time.time(), 0), []

    def write(self, obj):
        self.sent.append(obj)

    def add_job(self, jid):
        prefix, suffix = P.header_parts(self.pool.template, self.address)
        self.jobs[jid] = {"template": self.pool.template, "prefix": prefix, "suffix": suffix}


for _name in ("submit", "_vardiff"):
    setattr(_FakeConn, _name, getattr(P.Conn, _name))


def test_one_solution_is_credited_once_across_connections_and_job_ids(tmp_path):
    pool, _ = _fake_pool(tmp_path)
    addr = "ART1" + "ab" * 38
    conns = [_FakeConn(pool, addr) for _ in range(20)]               # 20 connections of one address: same header
    for i, c in enumerate(conns):
        c.add_job(f"1-{i}")
        c.add_job(f"1-{i}-again")                                    # the same template under a second job id
    assert conns[0].submit([addr, "1-0", 7]) is True
    dup = 0
    for i, c in enumerate(conns):
        for jid in (f"1-{i}", f"1-{i}-again"):
            try:
                c.submit([addr, jid, 7])
            except ValueError as e:
                assert "duplicate" in str(e)
                dup += 1
    assert dup == 40 and len(pool.shares) == 1                         # was: 20 (or 8) shares for one solution
    other = "ART1" + "cd" * 38                                        # another address hashes another header
    c2 = _FakeConn(pool, other)
    c2.add_job("1-x")
    assert c2.submit([other, "1-x", 7]) is True and len(pool.shares) == 2
    pool.template = dict(pool.template, previous_hash="22" * 32)       # a new tip: the set starts again
    c3 = _FakeConn(pool, addr)
    c3.add_job("2-0")
    assert c3.submit([addr, "2-0", 7]) is True


# -- payouts: never lost, never twice -----------------------------------------------------------------------------------

class _Node:
    """A node that can lose a transaction, time out, or mine it."""
    def __init__(self):
        self.mempool, self.mined, self.confirm = {}, {}, 0
        self.nonce, self.posts = 0, 0
        self.timeout_next = False
        self.height = 100

    def get(self, path):
        if path == "/stats":
            return {"height": self.height}
        if path.startswith("/tx/"):
            h = path[4:]
            if h in self.mined:
                return {"block_idx": 10, "confirmations": self.confirm}
            if h in self.mempool:
                return {"status": "pending"}
            return {"error": "TX not found"}
        if path.startswith("/address/"):
            return {"nonce": self.nonce, "balance": 10 ** 15, "next_nonce": self.nonce + 1 + len(self.mempool)}
        return {}

    def post(self, path, t):
        self.posts += 1
        self.mempool[t["hash"]] = t
        if self.timeout_next:                    # accepted, but the answer never arrives
            self.timeout_next = False
            return {}
        return {"ok": True}

    def mine_all(self):
        for h, t in self.mempool.items():
            self.mined[h] = t
            self.nonce = max(self.nonce, t["nonce"])
        self.mempool.clear()


def _pool_with_node(tmp_path):
    node = _Node()
    signed = []

    def payer(outputs, total):                   # what _sign_multisend returns, without a wallet
        n = node.nonce + 1
        h = f"{len(signed):064x}"
        t = {"hash": h, "nonce": n, "outputs": outputs}
        signed.append(t)
        return t, h, n
    pool, _ = _fake_pool(tmp_path, get=node.get, post=node.post, payer=payer)
    pool.min_payout = 1
    pool.state["balances"] = {"ART1" + "aa" * 38: 5 * 10 ** 8, "ART1" + "bb" * 38: 3 * 10 ** 8}
    return pool, node, signed


def test_a_timed_out_payout_is_not_signed_again(tmp_path):
    pool, node, signed = _pool_with_node(tmp_path)
    want = dict(pool.state["balances"])
    node.timeout_next = True
    pool.pay()                                    # accepted by the node, answer lost
    assert len(signed) == 1 and pool.state["pending"] and not pool.state["balances"]
    for _ in range(3):
        pool.pay()                                # pending in the mempool: nothing new is signed
    assert len(signed) == 1
    node.mine_all()
    node.confirm = P.PAYOUT_CONFIRMATIONS
    pool.pay()
    assert pool.state["paid"] == want and pool.state["pending"] is None and len(pool.state["payouts"]) == 1
    assert len(signed) == 1                       # paid once


def test_a_payout_the_node_lost_is_sent_again_unchanged(tmp_path):
    pool, node, signed = _pool_with_node(tmp_path)
    want = dict(pool.state["balances"])
    pool.pay()
    t0 = signed[0]
    node.mempool.clear()                          # dropped / lost (restart, eviction)
    pool.pay()
    assert node.mempool == {t0["hash"]: t0} and len(signed) == 1     # the same signed transaction
    node.mine_all()
    node.confirm = P.PAYOUT_CONFIRMATIONS
    pool.pay()
    assert pool.state["paid"] == want


def test_a_payout_whose_nonce_was_used_elsewhere_gives_the_balances_back_only_later(tmp_path):
    pool, node, signed = _pool_with_node(tmp_path)
    want = dict(pool.state["balances"])
    pool.pay()
    node.mempool.clear()
    node.nonce = signed[0]["nonce"]               # the operator spent that nonce by hand: this payout can never be mined
    pool.pay()
    assert pool.state["pending"]["unminable_at"] == 100 and not pool.state["balances"]      # noted, not given back yet
    node.height += P.PAYOUT_CONFIRMATIONS - 1
    pool.pay()
    assert pool.state["pending"] and not pool.state["balances"]
    node.height += 1
    pool.pay()
    assert pool.state["pending"] is None and pool.state["balances"] == want and not pool.state["paid"]


def test_a_payout_mined_between_the_two_questions_is_not_paid_twice(tmp_path):
    """/tx answers "not found", then the payout is mined, then /address shows its nonce used (review of release66)."""
    pool, node, signed = _pool_with_node(tmp_path)
    want = dict(pool.state["balances"])
    pool.pay()
    real_get = node.get
    raced = {"done": False}

    def racing_get(path):
        if path.startswith("/address/") and not raced["done"]:
            raced["done"] = True
            node.mine_all()                       # mined right after /tx said "not found"
        return real_get(path)
    node.mempool[signed[0]["hash"]] = signed[0]
    pool._get = lambda path: (racing_get(path) if not path.startswith("/tx/") or raced["done"]
                              else {"error": "TX not found"})
    pool.pay()
    assert pool.state["pending"] and not pool.state["balances"]       # NOT restored
    node.confirm = P.PAYOUT_CONFIRMATIONS
    pool._get = node.get
    pool.pay()
    assert pool.state["pending"] is None and pool.state["paid"] == want and not pool.state["balances"]


def test_a_quiet_miner_is_not_disconnected_by_a_job_being_sent(tmp_path):
    import socket
    pool, _ = _fake_pool(tmp_path)
    srv = P.serve(pool, "127.0.0.1", 0)
    s_ = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=30)
    try:
        f = s_.makefile("rw")
        f.write('{"id":1,"method":"mining.authorize","params":["ART1' + "ab" * 38 + '","x"]}\n'); f.flush()
        deadline = time.time() + 5
        while not pool.conns and time.time() < deadline:
            time.sleep(0.05)
        c = next(iter(pool.conns))
        import struct
        sec, _us = struct.unpack("ll", c.connection.getsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, 16))
        assert sec == P.WRITE_TIMEOUT                                   # a timeout on sends only...
        c.write({"id": None, "method": "mining.notify", "params": []})
        assert c.connection.gettimeout() is None                       # ...reads stay blocking: a quiet miner stays
    finally:
        s_.close()
        srv.shutdown()


def test_the_payout_in_flight_and_the_pplns_window_survive_a_restart(tmp_path):
    pool, node, signed = _pool_with_node(tmp_path)
    pool.credit("ART1" + "cc" * 38, P.MAX_TARGET >> 10)
    pool.pay()
    again, _ = _fake_pool(tmp_path, get=node.get, post=node.post)
    assert again.state["pending"]["hash"] == signed[0]["hash"]
    assert list(again.shares) == list(pool.shares)



def test_connections_per_ip_are_capped(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(P, "MAX_CONNS_PER_IP", 2)
    pool, _ = _fake_pool(tmp_path)
    srv = P.serve(pool, "127.0.0.1", 0)
    port = srv.server_address[1]
    socks = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(3)]
    try:
        socks[2].settimeout(5)
        line = socks[2].makefile().readline()
        assert "too many connections" in line
        deadline = time.time() + 5
        while len(pool.conns) < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert len(pool.conns) == 2
    finally:
        for s_ in socks:
            s_.close()
        srv.shutdown()


# -- blocks whose answer was lost, the window, long lines -------------------------------------------------------------

@pytest.mark.parametrize("answer", [{}, {"ok": False, "msg": "Block already known"}, {"ok": True}])
def test_a_found_block_is_paid_by_what_the_chain_says_not_by_the_answer(tmp_path, answer):
    """The node takes the block and the answer is lost (or the second node of the list already has it): members were never paid."""
    chain = {}

    def get(path):
        return {"height": 500} if path == "/stats" else chain.get(path, {}) if path.startswith("/block/") else {}
    pool, t = _fake_pool(tmp_path, get=get, post=lambda path, d: answer)
    a, h = "ART1" + "ab" * 38, "cc" * 32
    pool.credit(a, P.MAX_TARGET >> 16)
    assert pool.found_block({"template": t}, 1, h, a) is bool(answer.get("ok"))
    pool.found_block({"template": t}, 1, h, a)                          # never twice
    assert [b["status"] for b in pool.state["blocks"]] == ["pending"]
    pool.mature()                                                       # the chain has nothing at that height yet: keep waiting
    assert pool.state["blocks"][0]["status"] == "pending" and not pool.state["balances"]
    chain["/block/5"] = {"hash": h}
    pool.mature()
    assert pool.state["blocks"][0]["status"] == "confirmed" and pool.state["balances"][a] == 50 * 10 ** 8 * 99 // 100
    pool.mature()
    assert pool.state["balances"][a] == 50 * 10 ** 8 * 99 // 100


def test_a_block_that_lost_is_not_paid(tmp_path):
    pool, t = _fake_pool(tmp_path, get=lambda p: {"height": 500} if p == "/stats" else {"hash": "dd" * 32}, post=lambda p, d: {})
    a = "ART1" + "ab" * 38
    pool.credit(a, P.MAX_TARGET >> 16)
    pool.found_block({"template": t}, 1, "cc" * 32, a)
    pool.mature()
    assert pool.state["blocks"][0]["status"] == "orphaned" and not pool.state["balances"]


def test_the_running_total_of_the_window_is_exact_and_saved(tmp_path, monkeypatch):
    pool, t = _fake_pool(tmp_path)
    for i in range(3000):
        pool.credit("ART1" + f"{i % 7:02x}" * 38, P.MAX_TARGET >> (i % 12))
        assert i % 500 or pool.total == sum(w for _, w in pool.shares)
    assert pool.total == sum(w for _, w in pool.shares) and len(pool.shares) > 1000
    pool.template = dict(t, difficulty=0)                               # an easy block: the window shrinks
    pool.credit("ART1" + "00" * 38, P.MAX_TARGET)
    assert pool.total == sum(w for _, w in pool.shares) and len(pool.shares) < 1000
    pool.save_window()
    assert not os.path.exists(pool.state_path)                          # not every two seconds
    monkeypatch.setattr(P, "SAVE_SECONDS", 0)
    pool.save_window()
    again, _ = _fake_pool(tmp_path)
    assert list(again.shares) == list(pool.shares) and again.total == pool.total


def test_a_line_without_an_end_closes_the_connection(tmp_path):
    import socket
    pool, _ = _fake_pool(tmp_path)
    srv = P.serve(pool, "127.0.0.1", 0)
    try:
        s = socket.create_connection(srv.server_address, timeout=5)
        s.sendall(b'{"id":1,"method":"mining.subscribe","params":[]}\n')
        assert b"nonce_start" in s.recv(4096)
        s.sendall(b"A" * (P.MAX_LINE + 1))                              # no newline
        try:
            assert s.recv(4096) == b""
        except ConnectionResetError:
            pass
    finally:
        srv.shutdown()
