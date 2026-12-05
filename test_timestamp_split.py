""" a fresh testnet split into three chains for good.

1. Block producers stamped prev+1, so with more than one block per second the timestamps ran ahead of the clock until
   peers refused the blocks as "too far in the future" (testnet MAX_FUTURE_DRIFT = 5 s).
2. A reorg replay that hit such a block blacklisted the whole heavier branch for ever, so once a fork grew past the
   finality depth the nodes could never converge again.
"""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.security import min_next_timestamp, validate_timestamp
from artcoin.wallet.wallet import Wallet
from test_multinode_convergence import digest, relay


def test_min_next_timestamp_matches_the_validation_rule():
    for prev, last in [(100, []), (100, [100]), (105, [100, 101, 102, 103, 104, 105]),
                       (50, [10, 20, 30, 40, 50, 50, 50, 50, 50, 50, 50]), (7, [3, 8])]:
        t = min_next_timestamp(prev, last)
        assert validate_timestamp(t, prev, last)[0] or t > time.time()      # t itself passes (ignoring the clock)
        if t - 1 >= prev:
            assert not validate_timestamp(t - 1, prev, last)[0]            # ...and nothing smaller does


def test_fast_blocks_do_not_run_ahead_of_the_clock(monkeypatch):
    RegtestConfig.apply()
    now = [1_800_000_000]
    monkeypatch.setattr(time, "time", lambda: now[0])
    bc, w = Blockchain(testnet=True), Wallet("fast")
    for _ in range(60):                                   # 60 blocks in the same second
        blk = bc.create_candidate(w.address)             # the node's own candidate (mine_instant forces prev+1)
        blk.hash = blk.compute_hash()
        assert bc.submit_block(blk)[0]
    # prev+1 put the tip 60 s ahead; the median rule needs ~1 s per 6 blocks
    assert bc.last_block.timestamp - now[0] <= 11, bc.last_block.timestamp - now[0]


def test_future_block_in_a_reorg_is_not_blacklisted(monkeypatch):
    RegtestConfig.apply()
    real = time.time
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    wa, wb = Wallet("ma"), Wallet("mb")
    blk = mine_instant(a, wa.address); assert a.submit_block(blk)[0]; relay(a, b, blk)
    for _ in range(2):
        x = mine_instant(b, wb.address); assert b.submit_block(x)[0]
    branch = []
    for _ in range(4):
        x = mine_instant(a, wa.address); assert a.submit_block(x)[0]; branch.append(x)
    # B's clock is 1000 s behind and its drift tight: A's newest blocks look "from the future"
    monkeypatch.setattr(C, "MAX_FUTURE_DRIFT", 5)
    monkeypatch.setattr(time, "time", lambda: real() - 1000)
    full = [blk.to_dict() for blk in a.chain]
    ok, msg = b.try_replace_chain(full)                  # the sync path (P2P resync / POST /node/sync)
    assert not ok and "not yet acceptable" in msg, msg
    assert b.height == 3
    assert not b.__dict__.get("_bad_blocks"), "a time-dependent failure must not blacklist the branch"
    # the clock catches up: the same branch is adopted
    monkeypatch.setattr(time, "time", real)
    ok, msg = b.try_replace_chain(full)
    assert ok, msg
    assert digest(a) == digest(b)


class _Wire:
    """One end of an in-process link: what this peer object is sent is handled by the OTHER network."""
    def __init__(self, q, other_net):
        self.q, self.other_net, self.other_end = q, other_net, None
        self.addr = ("10.0.0.9", 6001); self.misbehavior_score = 0; self.expected_blocks = 0; self.sync_until = None
        self.handshaked = True
    def send(self, cmd, payload):
        self.q.append((self.other_net, self.other_end, cmd, payload)); return True
    def force_close(self): pass


def test_fork_deeper_than_30_blocks_converges_over_p2p(monkeypatch):
    """Two nodes forked 80 blocks back (inside the 144-block reorg limit) used to ask each other for the last 30 blocks
    for ever; with the doubling look-back the lighter node finds the fork point and reorgs."""
    from artcoin.network.p2p import P2PNetwork
    RegtestConfig.apply()
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    wa, wb = Wallet("fa"), Wallet("fb")
    for _ in range(5):
        x = mine_instant(a, wa.address); assert a.submit_block(x)[0]; relay(a, b, x)
    for _ in range(90):
        assert a.submit_block(mine_instant(a, wa.address))[0]
    for _ in range(80):
        assert b.submit_block(mine_instant(b, wb.address))[0]
    na, nb = P2PNetwork("127.0.0.1", 0, chain_ref=[a]), P2PNetwork("127.0.0.1", 0, chain_ref=[b])
    q = []
    b_in_a, a_in_b = _Wire(q, nb), _Wire(q, na)         # b_in_a: how A sees B (sending to it reaches B)
    b_in_a.other_end, a_in_b.other_end = a_in_b, b_in_a
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    nb._on_block(a_in_b, {"block": a.last_block.to_dict()})   # B hears A's tip: an orphan for B
    steps = 0
    while q and steps < 20000:
        net, peer, cmd, payload = q.pop(0)
        net._handlers[cmd](peer, payload)
        clock[0] += 0.01
        if not q and digest(a) != digest(b):
            clock[0] += 6                                   # past the 5 s fork-request throttle: hear the tip again
            nb._on_block(a_in_b, {"block": a.last_block.to_dict()})
        steps += 1
    assert digest(a) == digest(b), (a.height, b.height)
