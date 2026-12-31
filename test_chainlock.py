"""v4 ChainLocks and equivocation slashing (docs/27-chainlocks.md).

A block attested (in blocks of the chain) by validators holding more than 2/3 of the lock weight and at least CHAINLOCK_DEPTH
blocks deep is LOCKED: a node never reorganises below it, however much proof of work the other branch carries, and follows a
branch that carries a lock. Lock weight = (100 + nft_boost) x bonded stake, no validator above 1/3. A validator that signs two different
blocks at one height is slashed by anyone with a `validator_slash` transaction."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.nft import ArtNFT
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.validator import registry as registry_mod
from artcoin.validator.guard import AttestGuard
from artcoin.validator.registry import ValidatorInfo
from artcoin.wallet.wallet import Wallet
from test_multinode_convergence import relay

ART = 10 ** 8


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    RegtestConfig.apply()
    monkeypatch.setattr(registry_mod, "MIN_ACTIVE_BLOCKS", 0)
    monkeypatch.setattr(C, "CHAINLOCK_MIN_VALIDATORS", 3)
    monkeypatch.setattr(C, "COINBASE_MATURITY", 1)
    yield


def _mine(bc, who):
    blk = mine_instant(bc, who)
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    return blk


def _validators(*chains, n=4, boosts=None, stakes=None):
    """n validators injected into every chain's registry (the registration rules are tested elsewhere)."""
    ws = [Wallet(f"lockval{i}") for i in range(n)]
    for bc in chains:
        for i, w in enumerate(ws):
            stake = (stakes or [1024] * n)[i]
            bc.registry.validators[w.address] = ValidatorInfo(
                address=w.address, stake=float(stake), nft_ids=[], nft_boost=(boosts or [0] * n)[i], registered_at=0,
                ema_bond=float(stake))
        bc._record_lock_weights()                 # the lock weights of this height now include them (rules v13 history)
    return ws


def _attest(bc, ws, height):
    for w in ws:
        ok, msg = bc.add_attestation(w.create_attestation(bc.chain_id, height, bc.chain[height].hash))
        assert ok, msg


def _anchor_now(bc):
    """Validators are injected into the registry (not registered on chain), so a branch replay must start from a state copy
    that already holds them: take an in-memory anchor at the current tip."""
    bc.__dict__["_anchors"] = [(bc.height, bc.last_block.hash, json.dumps(bc._state_snapshot_dict(), separators=(",", ":")))]


def _attested_block(bc, miner, ws):
    """Mine a block, have the validators `ws` attest it; their attestations go into the next block."""
    tip = _mine(bc, miner)
    if ws:
        _attest(bc, ws, tip.index)
    return tip


def test_no_locks_below_the_minimum_validator_count_and_weights_are_boosted_and_capped(monkeypatch):
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    _validators(bc, n=2)
    assert bc.lock_weights() == {} and not bc.chainlock_status()["enabled"]
    bc2 = Blockchain(testnet=True)
    for _ in range(8):
        _mine(bc2, m.address)
    ws = _validators(bc2, n=4, boosts=[0, 50, 100, 0], stakes=[100, 100, 100, 100])
    w = bc2.lock_weights()
    # raw (100 + boost) x stake = 100 : 150 : 200 : 100; the 200 holds more than 30 % of 550 and is capped at 150 (rules v17)
    assert [w[x.address] for x in ws] == [100 * 100 * ART, 150 * 100 * ART, 150 * 100 * ART, 100 * 100 * ART]
    assert "30 %" in bc2.chainlock_status()["quorum"]
    monkeypatch.setattr(C, "RULES_V17_HEIGHT", bc2.height + 1)              # before its height: 1/3, that is 175
    assert bc2.lock_weights()[ws[2].address] == 175 * 100 * ART and "1/3" in bc2.chainlock_status()["quorum"]


def test_v17_whichever_validator_is_offline_the_others_can_lock():
    import random
    cap, rnd = Blockchain.cap_lock_weights, random.Random(17)
    m = lambda *v: {f"v{i}": x for i, x in enumerate(v)}
    assert cap(m(100, 150, 200, 100), 3, 10) == m(100, 150, 150, 100)          # the same numbers as forks.rs
    assert cap(m(1_000_000, 100, 100, 100), 3, 10) == m(128, 100, 100, 100)
    assert cap(m(5000, 5000, 5000, 7), 3, 10) == m(21, 21, 21, 7)
    for i in range(20_000):
        num, den = ((3, 10), (1, 3))[i % 2]
        ws = m(*(int(10 ** rnd.uniform(0, 4 if i % 4 < 2 else 20)) for _ in range(rnd.randint(4, 12))))
        w = cap(ws, num, den)
        c, t = max(w.values()), sum(w.values())
        assert den * c <= num * t and all(w[a] == min(ws[a], c) for a in ws)
        if c < max(ws.values()):                                                # capped: c is the largest that fits
            assert den * (c + 1) > num * sum(min(x, c + 1) for x in ws.values())
        if den == 10:
            assert all(3 * (t - x) > 2 * t for x in w.values()), "one offline: the others can lock"
        assert 3 * sum(sorted(w.values())[-2:]) <= 2 * t, "two never can"


@pytest.mark.parametrize("v17", [True, False])
def test_v17_locks_go_on_while_the_largest_validator_is_offline(monkeypatch, v17):
    """Testnet 4, 23 December: one validator held 1/3, so while it was offline the other three had exactly 2/3: no lock."""
    monkeypatch.setattr(C, "RULES_V17_HEIGHT", 1 if v17 else 10 ** 9)
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    ws = _validators(bc, n=4, stakes=[50_000, 1000, 1000, 1000])
    tip = _attested_block(bc, m.address, ws[1:])
    for _ in range(C.CHAINLOCK_DEPTH):
        _mine(bc, m.address)
    assert bc.locked_height == (tip.index if v17 else 0)


def test_chainlock_status_counts_validators_below_the_minimum():
    """GitHub issue 4: with fewer validators than a lock needs, /chainlock said 0 as if none were registered."""
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    assert bc.chainlock_status()["eligible_validators"] == 0
    _validators(bc, n=1)
    s = bc.chainlock_status()
    assert (s["enabled"], s["validators"], s["eligible_validators"], s["total_weight"]) == (False, 0, 1, 0)


def test_cap_lock_weights_keeps_every_validator_at_or_below_a_third():
    cap = Blockchain.cap_lock_weights
    assert cap({"a": 5, "b": 5, "c": 5}) == {"a": 5, "b": 5, "c": 5}
    # the testnet of 6 Dec 2026: one validator held 99.3 % of the weight
    w = cap({"v1": 495 * 5030, "v2": 305 * 40, "v3": 290 * 20})
    assert w == {"v1": 5800, "v2": 5800, "v3": 5800}
    w = cap({"a": 1000, "b": 1000, "c": 10, "d": 10})
    assert 3 * max(w.values()) <= sum(w.values()) and w["c"] == 10 and w["a"] == w["b"]
    for ws in ({"a": 7}, {"a": 7, "b": 1}, {"a": 9, "b": 3, "c": 2, "d": 1, "e": 1}):
        w = cap(ws)
        assert all(3 * v <= sum(w.values()) for v in w.values())


def test_a_lock_needs_more_than_two_thirds_and_the_lock_depth():
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    ws = _validators(bc, n=4)
    two = _attested_block(bc, m.address, ws[:2])          # 2 of 4 = 1/2: never locked
    tip = _attested_block(bc, m.address, ws[:3])          # 3 of 4 = 3/4 > 2/3
    for _ in range(C.CHAINLOCK_DEPTH - 1):
        _mine(bc, m.address)
        assert bc.locked_height == 0, "nothing is locked before it is CHAINLOCK_DEPTH blocks deep"
    _mine(bc, m.address)
    assert bc.locked_height == tip.index and bc.chainlock_status()["locked_hash"] == tip.hash
    assert bc.chainlock_status()["depth"] == C.CHAINLOCK_DEPTH and two.index < tip.index


def test_attestations_waiting_in_the_pool_do_not_lock():
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    ws = _validators(bc, n=4)
    tip = _mine(bc, m.address)
    _attest(bc, ws, tip.index)
    assert bc.locked_height == 0


def test_a_locked_block_is_never_replaced_by_a_heavier_branch():
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    ma, mb = Wallet("ma"), Wallet("mb")
    for _ in range(8):
        relay(a, b, _mine(a, ma.address))
    ws = _validators(a, b, n=4)
    tip = _attested_block(a, ma.address, ws[:3])
    for _ in range(C.CHAINLOCK_DEPTH):
        _mine(a, ma.address)
    assert a.locked_height == tip.index
    # B mines a private, heavier branch from block 8 (it never saw block 9)
    branch = [_mine(b, mb.address) for _ in range(C.CHAINLOCK_DEPTH + 6)]
    results = [relay(b, a, blk) for blk in branch]
    assert not any(ok for ok, _ in results), results
    assert a.chain[tip.index].hash == tip.hash and a.locked_height == tip.index
    ok, msg = a.try_replace_chain([blk.to_dict() for blk in b.chain])
    assert not ok and "ChainLocked" in msg


def test_a_dominant_validator_cannot_lock_alone_so_an_ordinary_race_settles_by_work():
    """The split of 6 Dec 2026: two miners found block N at once; the node of a validator holding 99 % of the weight attested
    its own block N and locked it within seconds, so it refused the heavier chain for good."""
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    ma, mb = Wallet("ma"), Wallet("mb")
    for _ in range(8):
        relay(a, b, _mine(a, ma.address))
    ws = _validators(a, b, n=3, boosts=[395, 205, 190], stakes=[5030, 40, 20])
    _anchor_now(a)
    _anchor_now(b)
    for _ in range(C.CHAINLOCK_DEPTH + 2):                # A: the big validator attests every block of its own branch
        _attested_block(a, ma.address, ws[:1])
    assert a.locked_height == 0
    branch = [_mine(b, mb.address) for _ in range(C.CHAINLOCK_DEPTH + 4)]
    for blk in branch:
        relay(b, a, blk)
    assert a.last_block.hash == b.last_block.hash, "the heavier chain wins: A re-joined the network"


def test_a_node_follows_a_lighter_branch_that_carries_a_lock():
    """Two halves of a split network: L holds the validators, H more hash power. When they meet again H follows L's locked
    branch and L refuses H's heavier one, so both end on the same chain."""
    lo, hi, lo2 = Blockchain(testnet=True), Blockchain(testnet=True), Blockchain(testnet=True)
    ml, mh = Wallet("ml"), Wallet("mh")
    for _ in range(8):
        blk = _mine(lo, ml.address)
        relay(lo, hi, blk)
        relay(lo, lo2, blk)
    ws = _validators(lo, hi, lo2, n=4)
    for bc in (lo, hi, lo2):
        _anchor_now(bc)
    for _ in range(C.CHAINLOCK_DEPTH + 2):
        _attested_block(lo, ml.address, ws)
    assert lo.locked_height > 8
    for _ in range(C.CHAINLOCK_DEPTH + 8):                # more blocks = more work, no validators on this side
        _mine(hi, mh.address)
    assert len(hi.chain) > len(lo.chain)
    for blk in hi.chain[9:]:
        ok, _ = relay(hi, lo, blk)
        assert not ok
    results = [relay(lo, hi, blk) for blk in lo.chain[9:]]
    assert any(ok for ok, _ in results), results
    assert hi.last_block.hash == lo.last_block.hash and hi.locked_height == lo.locked_height
    # the full-chain path (sync) follows the lock too
    for _ in range(C.CHAINLOCK_DEPTH + 9):
        _mine(lo2, mh.address)
    ok, msg = lo2.try_replace_chain([blk.to_dict() for blk in lo.chain])
    assert ok, msg


def test_the_guard_never_signs_two_blocks_at_one_height(tmp_path):
    path = str(tmp_path / "g.json")
    g = AttestGuard(path)
    assert g.record("V", 10, "aa" * 32) and g.record("V", 10, "aa" * 32)
    assert not g.record("V", 10, "bb" * 32) and not g.check("V", 10, "bb" * 32)
    g2 = AttestGuard(path)                                    # survives a restart
    assert not g2.check("V", 10, "bb" * 32) and g2.check("V", 11, "bb" * 32)
    open(path, "w").write("{broken")
    with pytest.raises(RuntimeError):
        AttestGuard(path)


def _slash_env():
    bc = Blockchain(testnet=True)
    m, rep = Wallet("m"), Wallet("reporter")
    for _ in range(12):
        _mine(bc, m.address)
    ok, msg = bc.add_transaction(m.create_tx(bc, rep.address, 5.0, fee=0.001))
    assert ok, msg
    _mine(bc, m.address)
    ws = _validators(bc, n=4)
    bad = ws[0]
    v = bc.registry.validators[bad.address]
    for i in range(10):                                       # 10 locked NFTs
        nid = f"lockednft{i}"
        bc.nfts[nid] = ArtNFT(nft_id=nid, block_idx=1, block_height=1, miner=m.address, art_score=0.5, art_hash="00" * 32,
                              symmetry_score=0.5, entropy_score=0.5, era=0, rarity="Common", boost_pct=5, owner=bad.address,
                              staked_to=bad.address)
        v.nft_ids.append(nid)
    v.total_earned = 3.0
    bc.registry.staker_rewards[bad.address] = 1.5
    return bc, m, rep, ws, bad


def test_double_signing_is_slashed_by_anyone_with_the_evidence():
    bc, m, rep, ws, bad = _slash_env()
    h = bc.height
    att_a = bad.create_attestation(bc.chain_id, h, bc.chain[h].hash)
    att_b = bad.create_attestation(bc.chain_id, h, "ab" * 32)    # a block of some other branch
    stake_sat = 1024 * ART
    tx = rep.validator_slash_tx(bc, att_a, att_b)
    ok, msg = bc.add_transaction(tx)
    assert ok, msg
    _mine(bc, m.address)
    v = bc.registry.validators[bad.address]
    assert v.slash_count == 1 and v.exited and not v.active and v.reputation == 0
    assert bc.registry.slashed[bad.address] == stake_sat * C.SLASH_BPS // 10_000
    # the rest of its stake unbonds; the cut stays locked for ever
    own = [e for e in bc.registry.unbonding_queue if e["staker"] == bad.address]
    assert sum(round(e["amount"] * ART) for e in own) == stake_sat - stake_sat * C.SLASH_BPS // 10_000
    assert bc.registry.locked_of(bad.address) >= stake_sat * C.SLASH_BPS // 10_000
    # its locked NFTs are burned, its unclaimed rewards went to the reporter
    assert not any(f"lockednft{i}" in bc.nfts for i in range(10))
    assert round(bc.registry.staker_rewards[rep.address] * ART) == round(4.5 * ART)
    assert bc.registry.staker_rewards.get(bad.address, 0) == 0 and v.total_earned == 0
    # it can never come back, and it cannot be slashed twice
    ok, msg = bc.registry.register(bad.address, [], [], bc.nfts, bc.height, lambda a: 10 ** 9)
    assert not ok and "slashed" in msg
    ok, msg = bc.add_transaction(rep.validator_slash_tx(bc, att_a, att_b))
    assert not ok and "already slashed" in msg


@pytest.mark.parametrize("case", ["same_hash", "bad_sig", "two_validators", "other_chain"])
def test_bad_evidence_is_refused(case):
    bc, m, rep, ws, bad = _slash_env()
    h = bc.height
    a = bad.create_attestation(bc.chain_id, h, bc.chain[h].hash)
    if case == "same_hash":
        b = bad.create_attestation(bc.chain_id, h, bc.chain[h].hash)
    elif case == "other_chain":
        b = bad.create_attestation("ffffffffffffmain", h, "ab" * 32)
    else:
        b = bad.create_attestation(bc.chain_id, h, "ab" * 32)
    tx = rep.validator_slash_tx(bc, a, b)
    d = json.loads(tx.memo)
    if case == "bad_sig":
        d["b"]["sig"] = ws[1].create_attestation(bc.chain_id, h, "ab" * 32).signature
    if case == "two_validators":
        d["validator"] = ws[1].address
    tx.memo = json.dumps(d, separators=(",", ":"), sort_keys=True)
    tx.signature = rep.sign(tx.tx_hash())
    ok, msg = bc.add_transaction(tx)
    assert not ok, msg
    assert bc.registry.validators[bad.address].slash_count == 0


def test_operator_can_accept_a_deeper_heavier_chain_after_a_long_partition_but_never_below_a_lock(monkeypatch):
    """M2: POST /node/sync {"force_deep": true} -> try_replace_chain(force_deep=True)."""
    monkeypatch.setattr(C, "MAX_REORG_DEPTH", 5)
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    ma, mb = Wallet("ma"), Wallet("mb")
    for _ in range(3):
        relay(a, b, _mine(a, ma.address))
    for _ in range(8):
        _mine(a, ma.address)                                   # partition: A mines 8 ...
    for _ in range(12):
        _mine(b, mb.address)                                   # ... B mines 12 (heavier)
    cand = [blk.to_dict() for blk in b.chain]
    ok, msg = a.try_replace_chain(cand)
    assert not ok and "finality depth" in msg
    ok, msg = a.try_replace_chain(cand, force_deep=True)
    assert ok, msg
    assert a.last_block.hash == b.last_block.hash


def test_the_mainnet_minimum_of_four_any_three_lock_and_three_validators_lock_nothing(monkeypatch):
    """Mainnet (release68): CHAINLOCK_MIN_VALIDATORS = 4. With four, any three lock (one may be offline); with three in
    the set there are no locks at all, as before with fewer than seven."""
    import re as _re
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "artcoin", "core", "constants.py")).read()
    assert _re.search(r"^CHAINLOCK_MIN_VALIDATORS = 4\b", src, _re.M)
    monkeypatch.setattr(C, "CHAINLOCK_MIN_VALIDATORS", 4)
    m = Wallet("m4")
    for skip in range(4):                                   # each validator offline in turn: the other three lock
        bc = Blockchain(testnet=True)
        for _ in range(8):
            _mine(bc, m.address)
        ws = _validators(bc, n=4)
        tip = _attested_block(bc, m.address, [w for i, w in enumerate(ws) if i != skip])
        for _ in range(C.CHAINLOCK_DEPTH):
            _mine(bc, m.address)
        assert bc.locked_height == tip.index, skip
    bc = Blockchain(testnet=True)
    for _ in range(8):
        _mine(bc, m.address)
    ws = _validators(bc, n=3)
    assert bc.lock_weights() == {} and not bc.chainlock_status()["enabled"]
    tip = _attested_block(bc, m.address, ws)
    for _ in range(C.CHAINLOCK_DEPTH):
        _mine(bc, m.address)
    assert bc.locked_height == 0
