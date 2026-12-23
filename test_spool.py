"""Shielded staking pools: deposit, ring-signature withdraw / transfer, the reward stream, and the epoch settlement hand-over."""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core import ringsig, shield, spool
from artcoin.core.assets import check_invariants
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.state_hash import state_hash, state_view
from artcoin.validator.registry import ValidatorInfo, ValidatorRegistry
from artcoin.wallet.wallet import Wallet

ART = 10 ** 8


class Env:
    def __init__(self):
        RegtestConfig.apply()
        C.COINBASE_MATURITY = 3
        C.RULES_V16_HEIGHT = 10 ** 9       # deposits active at once (the rules before v16; test_spool_queue.py has the new ones)
        C.SPOOL_INITIAL_PRICE = ART        # these tests count in whole ART per share; the shipped price (0.01 ART) has its own test below
        self.bc = Blockchain(testnet=True)
        self.miner, self.alice, self.bob, self.relay, self.val = (Wallet(n) for n in ("miner", "alice", "bob", "relay", "val"))
        for _ in range(90):
            assert self.bc.submit_block(mine_instant(self.bc, self.miner.address))[0]
        for w, amount in ((self.alice, 1500.0), (self.bob, 300.0), (self.relay, 300.0)):
            assert self.bc.add_transaction(self.miner.create_tx(self.bc, w.address, amount, fee=0.001))[0]
            self.step([])
        # a registered validator (the registry rules themselves are tested elsewhere)
        self.bc.registry.validators[self.val.address] = ValidatorInfo(
            address=self.val.address, stake=1024.0, nft_ids=[], nft_boost=0, registered_at=0, ema_bond=1024.0)

    def step(self, txs):
        for tx in txs:
            ok, msg = self.bc.add_transaction(tx)
            assert ok, msg
        blk = mine_instant(self.bc, self.miner.address)
        ok, msg = self.bc.submit_block(blk)
        assert ok, msg
        assert check_invariants(self.bc.assets) == [], check_invariants(self.bc.assets)
        return blk

    def deposit(self, w, denom, n=1):
        notes = [shield.new_note(denom) for _ in range(n)]
        for note in notes:
            self.step([w.spool_deposit_tx(self.bc, self.val.address, note)])
        return notes

    def pks(self, denom):
        t = self.bc.assets.t["spool"]
        v = self.val.address
        return {i: t[f"n:{v}:{denom}:{i}"] for i in range(t.get(f"c:{v}:{denom}", 0))}

    def withdraw_payload(self, note, to, rfee=0, relayer=None, **kw):
        return spool.build_withdraw(note, self.val.address, self.pks(note["denom"]), self.bc.chain_id, to, rfee,
                                    (relayer or self.relay).address, **kw)

    def shares(self):
        return self.bc.assets.t["spool"].get(f"s:{self.val.address}", 0)


@pytest.fixture
def env():
    return Env()


def test_deposit_buys_shares_at_the_price_and_moves_art_into_custody(env):
    bal = env.bc.get_balance(env.alice.address)
    [note] = env.deposit(env.alice, 100)
    assert env.shares() == 100 and env.bc.assets.custody_art() == 100 * C.SPOOL_INITIAL_PRICE
    assert env.bc.get_balance(env.alice.address) < bal - 100 * ART + 1
    assert spool.price(env.bc.assets, env.val.address) == C.SPOOL_INITIAL_PRICE
    assert spool.pool_list(env.bc.assets) == [env.val.address]
    assert "spool" in env.bc.assets.view()


def test_a_deposit_must_pay_exactly_shares_times_price_and_name_a_live_validator(env):
    note = shield.new_note(10)
    tx = env.alice.asset_tx(env.bc, "spool_deposit", {"validator": env.val.address, "denom": 10, "pk": note["pk"]}, amount=10 * ART - 1)
    assert "must burn exactly" in env.bc.add_transaction(tx)[1]
    ghost = env.alice.spool_deposit_tx(env.bc, Wallet("nobody").address, note)
    assert "not available" in env.bc.add_transaction(ghost)[1]
    bad = dict(note, denom=7)
    assert not env.bc.add_transaction(env.alice.asset_tx(env.bc, "spool_deposit", {"validator": env.val.address, "denom": 7, "pk": note["pk"]},
                                                         amount=7 * ART))[0]
    env.bc.registry.validators[env.val.address].exited = True
    assert "not available" in env.bc.add_transaction(env.alice.spool_deposit_tx(env.bc, env.val.address, note))[1]


def test_a_pool_with_few_notes_lets_every_owner_out_with_a_smaller_ring(env):
    notes = env.deposit(env.alice, 10, 3)                                 # 3 notes < a full ring of 16
    fresh = Wallet("fresh")
    p = env.withdraw_payload(notes[1], fresh.address, 0)
    assert p["ring"] == [0, 1, 2]                                         # the whole pool is the ring
    env.step([env.relay.spool_withdraw_tx(env.bc, p)])
    assert env.bc.get_balance(fresh.address) == 10 * ART and env.shares() == 20
    solo = env.deposit(env.alice, 1000)[0]                                # a pool with ONE note of that size: a ring of one
    p2 = env.withdraw_payload(solo, fresh.address, 0)
    assert p2["ring"] == [0]
    env.step([env.relay.spool_withdraw_tx(env.bc, p2)])
    assert env.bc.get_balance(fresh.address) == 10 * ART + 1000 * ART


def test_relayer_fee_double_spend_redirect_and_forgery(env):
    notes = env.deposit(env.alice, 10, 2)
    fresh = Wallet("fresh")
    relay_before = env.bc.get_balance(env.relay.address)
    p = env.withdraw_payload(notes[0], fresh.address, ART // 100)
    tx = env.relay.spool_withdraw_tx(env.bc, p)
    assert not env.bc.add_transaction(env.relay.spool_withdraw_tx(env.bc, dict(p, to=Wallet("thief").address)))[0]
    assert not env.bc.add_transaction(env.alice.spool_withdraw_tx(env.bc, p))[0]                 # other relayer: signature names the relayer
    assert not env.bc.add_transaction(env.relay.spool_withdraw_tx(env.bc, dict(p, rfee=10 * ART + 1)))[0]
    env.step([tx])
    assert env.bc.get_balance(fresh.address) == 10 * ART - ART // 100
    assert env.bc.get_balance(env.relay.address) == relay_before + ART // 100 - tx.fee
    again = env.withdraw_payload(notes[0], Wallet("x").address)
    ok, msg = env.bc.add_transaction(env.relay.spool_withdraw_tx(env.bc, again))
    assert not ok and "already spent" in msg
    forged = copy.deepcopy(env.withdraw_payload(notes[1], fresh.address))
    forged["s"][0] = "11" * 32
    assert "signature" in env.bc.add_transaction(env.relay.spool_withdraw_tx(env.bc, forged))[1].lower()


def test_transfer_hands_a_note_to_someone_else_inside_the_pool(env):
    [mine] = env.deposit(env.alice, 100)
    theirs = shield.new_note(100)                                         # the recipient's key (e.g. a stealth-derived one)
    before = (env.shares(), env.bc.assets.custody_art(), env.bc.assets.t["spool"][f"m:{env.val.address}:100"])
    p = spool.build_transfer(mine, env.val.address, env.pks(100), env.bc.chain_id, theirs["pk"], env.relay.address)
    env.step([env.relay.spool_transfer_tx(env.bc, p)])
    assert (env.shares(), env.bc.assets.custody_art(), env.bc.assets.t["spool"][f"m:{env.val.address}:100"]) == before    # nothing moved but ownership
    # the old key can no longer be used, the new one can
    again = spool.build_transfer(mine, env.val.address, env.pks(100), env.bc.chain_id, shield.new_note(100)["pk"], env.relay.address)
    assert "already spent" in env.bc.add_transaction(env.relay.spool_transfer_tx(env.bc, again))[1]
    fresh = Wallet("fresh")
    w = spool.build_withdraw(theirs, env.val.address, env.pks(100), env.bc.chain_id, fresh.address, 0, env.relay.address)
    env.step([env.relay.spool_withdraw_tx(env.bc, w)])
    assert env.bc.get_balance(fresh.address) == 100 * ART


def test_the_reward_stream_is_time_weighted_and_the_reward_part_is_minted_and_matures(env):
    early = env.deposit(env.alice, 100)[0]
    spool.stream_add(env.bc.assets, env.val.address, 10 * ART, {})        # an epoch settlement hands the pool 10 ART
    C.EPOCH_BLOCKS = 10                                                   # (the stream lasts this many blocks: shortened for the test)
    env.bc.assets.t["spool"][f"l:{env.val.address}"] = 10
    p0 = spool.price(env.bc.assets, env.val.address)
    for _ in range(5):
        env.step([])
    mid = spool.price(env.bc.assets, env.val.address)
    assert mid > p0
    late = env.deposit(env.bob, 100)[0]                                   # joins half way, at the higher price
    paid_late = env.bc.assets.t["spool"][f"a:{env.val.address}"] - 100 * C.SPOOL_INITIAL_PRICE
    for _ in range(6):
        env.step([])
    t = env.bc.assets.t["spool"]
    assert t[f"t:{env.val.address}"] == 0 and f"l:{env.val.address}" in t
    assert t.get("streaming", "") == ""                                   # the stream is over
    fresh_e, fresh_l = Wallet("fe"), Wallet("fl")
    sh, a_, r_ = t[f"s:{env.val.address}"], t[f"a:{env.val.address}"], t[f"r:{env.val.address}"]
    want_principal, want_reward = 100 * a_ // sh, 100 * r_ // sh
    env.step([env.relay.spool_withdraw_tx(env.bc, env.withdraw_payload(early, fresh_e.address))])
    env.step([env.relay.spool_withdraw_tx(env.bc, env.withdraw_payload(late, fresh_l.address))])
    got_e = env.bc.utxo.get_balance(fresh_e.address)
    got_l = env.bc.utxo.get_balance(fresh_l.address)
    cost_e, cost_l = 100 * C.SPOOL_INITIAL_PRICE, paid_late
    gain_e, gain_l = got_e - cost_e, got_l - cost_l
    assert gain_e > gain_l > 0                                            # the early holder earned more: the late one only from when it joined
    assert gain_e + gain_l <= 10 * ART                                    # nobody got more than the pool was given
    assert gain_e + gain_l >= 10 * ART - 2 * ART // 100                   # (and almost all of it was shared out)
    # the reward part is MINTED: it matures like a claim, the principal does not
    assert env.bc.get_immature(fresh_e.address) == want_reward > 0
    assert env.bc.get_balance(fresh_e.address) == want_principal          # exactly the principal part is spendable now


def test_epoch_settlement_gives_the_pool_a_time_weighted_part(env):
    """min(shares at the start, at the end) x price at the start decides the pool's weight; a whale that arrives late adds none."""
    E = C.EPOCH_BLOCKS
    reg = ValidatorRegistry()
    reg.validators["V"] = ValidatorInfo(address="V", stake=1024.0, nft_ids=[], nft_boost=0, registered_at=0, ema_bond=1024.0)
    reg.validators["V"].commission = 0.0
    reg.epoch_boundary(E - 1, {"V": (100, 10 ** 8)})                                   # epoch 1 starts with 100 shares at 1 ART
    reg.epoch_boundary(2 * E - 1, {"V": (100 + 10_000, 10 ** 8)})                      # a whale arrived DURING epoch 1
    reg.epochs[1] = {"pool": 1000 * ART, "heights": 144, "attested": {"V": 144}}
    reg.settle_epoch(1)
    got = reg.take_pool_rewards()["V"]
    own = reg.staker_rewards["V"]
    # weights: self stake 1024 ART vs pool 100 ART (the whale's 10 000 do not count)
    assert abs(got / (got + own * ART) - 100 / (1024 + 100)) < 1e-6
    assert reg.take_pool_rewards() == {}                                               # taken once


def test_state_view_and_snapshot_roundtrip_keep_the_pool(env):
    from artcoin.core.assets import AssetState
    env.deposit(env.alice, 10, 2)
    spool.stream_add(env.bc.assets, env.val.address, ART, {})
    clone = AssetState.from_dict(env.bc.assets.view())
    assert clone.view() == env.bc.assets.view() and check_invariants(clone) == []
    h = state_hash(env.bc)
    env.step([])
    assert state_hash(env.bc) != h                                         # the stream changes the state every block


def test_the_stake_cap_covers_pool_deposits_too(env):
    """A pool must not be a way around the per-validator cap: the same room arithmetic as for public delegation, pool money included."""
    other = Wallet("other")
    env.bc.registry.validators[other.address] = ValidatorInfo(
        address=other.address, stake=1024.0, nft_ids=[], nft_boost=0, registered_at=0, ema_bond=1024.0)
    C.STAKE_CAP_MIN_VALIDATORS = 2
    C.STAKE_CAP_PCT = 0.6
    reg = env.bc.registry
    v = env.val.address
    assert reg._stake_room_sat(v, lambda a: spool.pool_value(env.bc.assets, a)) == 51_200_000_000        # 512 ART: two equal validators, cap 60 %
    big = shield.new_note(1000)
    ok, msg = env.bc.add_transaction(env.alice.spool_deposit_tx(env.bc, v, big))                         # 1000 ART > 512 ART
    assert not ok and "stake cap" in msg
    env.deposit(env.alice, 100)                                                                          # 100 ART fits
    assert reg._stake_room_sat(v, lambda a: spool.pool_value(env.bc.assets, a)) == 41_200_000_000        # and the room shrinks (412 ART)
    assert "stake cap" in env.bc.add_transaction(env.alice.spool_deposit_tx(env.bc, v, shield.new_note(1000)))[1]
    env.deposit(env.alice, 100, 4)                                                                       # 4 x 100 would be 400 ART < ... one by one


def test_a_new_pool_starts_at_one_hundredth_of_an_art_per_share():
    """The shipped price: a share is 0.01 ART, so the smallest note stays affordable for decades while the price only rises."""
    import importlib, artcoin.core.constants as consts
    fresh = importlib.reload(consts)                       # the constants as shipped (conftest restores the module afterwards)
    assert fresh.SPOOL_INITIAL_PRICE == ART // 100
    # 10,000 shares (the biggest note) cost 100 ART, 1 share costs 0.01 ART
    assert max(fresh.SPOOL_DENOMS) * fresh.SPOOL_INITIAL_PRICE == 100 * ART
