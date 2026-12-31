"""Private-custody caps v4 (core/private_cap.py, docs/25-post-quantum.md 3.3) and the shield ring = min(16, notes) rule."""
import os, sys
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from artcoin.core import constants as C, private_cap, shield, spool
from artcoin.core.units import ARTOSHI as ART
from artcoin.core.regtest import RegtestConfig
from artcoin.wallet.wallet import Wallet
import test_spool as ts


def test_each_product_has_its_own_cap_of_five_percent():
    """Shipped (mainnet) constants, v4: 5 % + 5 % of 10.5 M, 15.75 M, 18.375 M ... (10 % together, never above 2.1 M ART)."""
    assert (C.SHIELD_CAP_BPS, C.SPOOL_CAP_BPS, C.HALVING_INTERVAL, C.BLOCK_REWARD) == (500, 500, 210_000, 50 * ART)
    expect = [525_000, 787_500, 918_750, 984_375]
    for cycle, want in enumerate(expect):
        for index in (cycle * C.HALVING_INTERVAL, cycle * C.HALVING_INTERVAL + 123, (cycle + 1) * C.HALVING_INTERVAL - 1):
            assert private_cap.shield_cap_sat(index) == want * ART == private_cap.spool_cap_sat(index), (cycle, index)
    caps = [private_cap.shield_cap_sat(c * C.HALVING_INTERVAL) for c in range(70)]
    assert caps == sorted(caps) and max(caps) <= 1_050_000 * ART and caps[-1] > 1_049_000 * ART
    # a cap of 0 basis points = none (regtest)
    C.SHIELD_CAP_BPS = 0
    assert private_cap.shield_cap_sat(0) is None


def test_mainnet_private_products_need_governance_and_block_210000():
    """ shield pool and private staking are NOT live from block 1 on mainnet (tiny early rings give no privacy); they switch on
    only after a governance vote, never before block 210,000 (docs/28-governance.md)."""
    assert C.SHIELD_ACTIVATION_HEIGHT == C.SPOOL_ACTIVATION_HEIGHT == 210_000 and C.FEATURE_GOVERNANCE


def _env(cap_art):
    """A regtest chain whose caps are exactly `cap_art` ART each in the first cycle (cycle 150 blocks = 7,500 ART; bps = cap / 7,500)."""
    env = ts.Env()
    C.HALVING_INTERVAL = 150
    C.SHIELD_CAP_BPS = C.SPOOL_CAP_BPS = cap_art * 10_000 // 7_500
    assert private_cap.shield_cap_sat(1) == cap_art * ART == private_cap.spool_cap_sat(1)
    return env


def test_the_two_caps_are_separate_so_staking_cannot_lock_the_shield_pool_out():
    env = _env(15)
    C.SPOOL_INITIAL_PRICE = ART                                 # whole ART per share, to keep the sums readable
    # 10 + 1 + 1 + 1 + 1 + 1 shares = 15 ART in a staking pool: the staking cap is full ...
    notes = env.deposit(env.alice, 10, 1)
    for _ in range(5):
        env.deposit(env.alice, 1, 1)
    assert private_cap.spool_custody_sat(env.bc.assets) == 15 * ART
    ok, msg = env.bc.add_transaction(env.alice.spool_deposit_tx(env.bc, env.val.address, shield.new_note(1)))
    assert not ok and private_cap.SPOOL_CAP_MESSAGE in msg, msg
    # ... and the shield pool still takes its own 15 ART (one shared cap, the shield pool was locked out here)
    for _ in range(15):
        env.step([env.alice.shield_deposit_tx(env.bc, shield.new_note(ART))])
    assert private_cap.shield_custody_sat(env.bc.assets) == 15 * ART
    ok, msg = env.bc.add_transaction(env.alice.shield_deposit_tx(env.bc, shield.new_note(ART)))
    assert not ok and private_cap.SHIELD_CAP_MESSAGE in msg, msg
    # leaving is always possible, and frees room again
    p = env.withdraw_payload(notes[0], Wallet("fresh").address, 0)
    env.step([env.relay.spool_withdraw_tx(env.bc, p)])
    assert private_cap.spool_custody_sat(env.bc.assets) == 5 * ART
    env.step([env.alice.spool_deposit_tx(env.bc, env.val.address, shield.new_note(1))])


def test_the_staking_cap_counts_rewards_streamed_and_streaming():
    """ what a note owner can take out = principal + reserve + stream (an earlier rule set counted the principal only)."""
    env = _env(15)
    C.SPOOL_INITIAL_PRICE = ART
    env.deposit(env.alice, 10, 1)
    st, V, u = env.bc.assets, env.val.address, {}
    spool.stream_add(st, V, 3 * ART, u)                         # an epoch's reward for the pool, about to stream in
    assert private_cap.spool_custody_sat(st) == 13 * ART
    for _ in range(C.EPOCH_BLOCKS):
        spool.block_hook(st, u)
    assert st.get(spool.TABLE, f"r:{V}") == 3 * ART and private_cap.spool_custody_sat(st) == 13 * ART
    assert private_cap.spool_exceeds(st, 1, 3 * ART) and not private_cap.spool_exceeds(st, 1, 2 * ART)


def test_the_cap_follows_the_halving_cycle():
    env = _env(15)
    assert private_cap.shield_cap_sat(149) == 15 * ART and private_cap.shield_cap_sat(150) == 15 * ART * 3 // 2
    assert not private_cap.shield_exceeds(env.bc.assets, 150, 22 * ART) and private_cap.shield_exceeds(env.bc.assets, 149, 16 * ART)


def test_the_ring_is_every_note_of_a_small_pool_and_the_wallet_refuses_it_unless_told():
    pks = {i: "02" + f"{i:064x}" for i in range(5)}
    assert shield.pick_ring(pks, 2) == [0, 1, 2, 3, 4]                       # <= 16 notes: all of them, never the sender's choice
    big = {i: "02" + f"{i:064x}" for i in range(40)}
    r = shield.pick_ring(big, 7)
    assert len(r) == 16 and 7 in r and r == sorted(set(r))
    note = shield.new_note(ART)
    notes_pks = {0: note["pk"], 1: shield.new_note(ART)["pk"]}
    with pytest.raises(shield.SmallRingError) as ex:
        shield.build_withdraw(note, notes_pks, "cid", Wallet("x").address, 0, Wallet("y").address)
    assert "anonymity set is 2 of 16" in str(ex.value)
    p = shield.build_withdraw(note, notes_pks, "cid", Wallet("x").address, 0, Wallet("y").address, allow_small_ring=True)
    assert p["ring"] == [0, 1]


def test_decoys_are_biased_towards_recent_notes():
    """M3: half of the decoys come from the newest notes, so a recently deposited real note does not stand out."""
    import random
    pks = {i: "02" + f"{i:064x}" for i in range(1000)}
    rng = random.Random(5)
    recent = 0
    for _ in range(200):
        ring = shield.pick_ring(pks, 500, rng=rng)
        assert len(ring) == 16 and 500 in ring and ring == sorted(set(ring))
        recent += sum(1 for i in ring if i >= 1000 - 100 and i != 500)
    assert recent / (200 * 15) > 0.4                 # uniform would give ~10 %
