"""v4 ChainLocks and equivocation slashing (docs/27-chainlocks.md).

A block attested by validators holding >= 2/3 of the lock weight is LOCKED: a node never reorganises below it, however much
proof of work the other branch carries. Lock weight = (100 + nft_boost) x bonded stake. A validator that signs two different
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
    return ws


def _attest(bc, ws, height):
    for w in ws:
        ok, msg = bc.add_attestation(w.create_attestation(bc.chain_id, height, bc.chain[height].hash))
        assert ok, msg


def test_no_locks_below_the_minimum_validator_count_and_weight_includes_the_nft_boost():
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    _validators(bc, n=2)
    assert bc.lock_weights() == {} and not bc.chainlock_status()["enabled"]
    bc2 = Blockchain(testnet=True)
    for _ in range(8):
        _mine(bc2, m.address)
    ws = _validators(bc2, n=3, boosts=[0, 50, 500], stakes=[100, 100, 100])
    w = bc2.lock_weights()
    assert [w[x.address] for x in ws] == [100 * 100 * ART, 150 * 100 * ART, 600 * 100 * ART]


def test_two_thirds_of_the_weight_lock_a_block_and_a_heavier_branch_below_it_is_refused():
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    ma, mb = Wallet("ma"), Wallet("mb")
    for _ in range(8):
        relay(a, b, _mine(a, ma.address))
    ws = _validators(a, b, n=4)
    tip = _mine(a, ma.address)                 # block 9 on A
    # 2 of 4 equal validators = 1/2 of the weight: not locked
    _attest(a, ws[:2], tip.index)
    assert a.locked_height == 0
    _attest(a, ws[2:3], tip.index)             # 3 of 4 = 3/4 >= 2/3: locked
    assert a.locked_height == tip.index and a.chainlock_status()["locked_hash"] == tip.hash
    # B mines a private, heavier branch from block 8 (it never saw block 9)
    branch = [_mine(b, mb.address) for _ in range(4)]
    results = [relay(b, a, blk) for blk in branch]
    assert not any(ok for ok, _ in results), results      # (the same branch wins without the lock: next test)
    assert a.chain[tip.index].hash == tip.hash and a.locked_height == tip.index
    # the full-chain path (sync) refuses it too
    ok, msg = a.try_replace_chain([blk.to_dict() for blk in b.chain])
    assert not ok and "ChainLocked" in msg


def test_without_a_lock_the_heavier_branch_still_wins():
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    ma, mb = Wallet("ma"), Wallet("mb")
    for _ in range(8):
        relay(a, b, _mine(a, ma.address))
    _validators(a, b, n=4)
    _mine(a, ma.address)
    branch = [_mine(b, mb.address) for _ in range(3)]
    res = [relay(b, a, blk) for blk in branch]
    assert res[-1][0], res
    assert a.last_block.hash == b.last_block.hash


def test_the_nft_boost_counts_in_the_quorum():
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    ws = _validators(bc, n=3, boosts=[500, 0, 0])      # weights 600 : 100 : 100 -> the boosted one alone has 3/4
    tip = _mine(bc, m.address)
    _attest(bc, ws[:1], tip.index)
    assert bc.locked_height == tip.index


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
