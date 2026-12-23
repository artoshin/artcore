"""Rules v16 of the private staking pools (C.RULES_V16_HEIGHT): a deposit waits for the epoch settlement, joins at a price that includes
everything the pool still has to stream, and gets back what it did not need. Python and Rust agree on golden_chain_spool_queue.json
(tools/gen_spool_queue_golden.py makes more of them from other seeds)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import test_shield
from test_spool import ART, Env as OldEnv
from artcoin.core import constants as C
from artcoin.core import shield, spool
from artcoin.core.assets import AssetState, check_invariants
from artcoin.core.state_hash import state_hash
from artcoin.explorer.server import create_explorer
from artcoin.wallet.wallet import Wallet


class Env(OldEnv):
    def __init__(self):
        super().__init__()
        C.RULES_V16_HEIGHT = 1
        C.EPOCH_BLOCKS = 12
        self.v = self.val.address
        self.t = lambda k: self.bc.assets.t["spool"].get(f"{k}:{self.v}", 0)

    def put(self, w, denom, pct=100, note=None):
        note = note or shield.new_note(denom)
        self.step([w.spool_deposit_tx(self.bc, self.v, note, budget_pct=pct)])
        return note

    def settle(self):
        """Up to and including the next settlement block."""
        self.step([])
        while self.bc.height % C.EPOCH_BLOCKS != C.ATTEST_WINDOW - 1:
            self.step([])

    def join(self, w, denom, **kw):
        n = self.put(w, denom, **kw)
        while f"p:{n['pk']}" in self.bc.assets.t["spool"] and self.t("y"):
            self.step([])
        return n

    def pks(self, denom):
        return spool.ring_notes(self.bc.assets.t["spool"], self.v, denom)

    def leave(self, note):
        to = Wallet("out")
        self.step([self.relay.spool_withdraw_tx(self.bc, self.withdraw_payload(note, to.address))])
        return self.bc.utxo.get_balance(to.address)

    def reward(self, art):
        spool.stream_add(self.bc.assets, self.v, art * ART, {})


@pytest.fixture
def env():
    return Env()


def test_a_deposit_waits_joins_at_the_settlement_and_the_rest_comes_back(env):
    before = env.bc.utxo.get_balance(env.alice.address)
    n = env.put(env.alice, 100)                                            # twice the price: 200 ART
    assert env.shares() == 0 and (env.t("x"), env.t("y")) == (200 * ART, 100) and env.bc.assets.custody_art() == 200 * ART
    assert spool.active_at(env.bc.height) > env.bc.height and env.pks(100) == {}
    env.settle()
    assert env.shares() == 100 and env.t("a") == 100 * ART and (env.t("x"), env.t("y")) == (0, 0)
    assert env.bc.assets.custody_art() == 100 * ART and env.pks(100) == {0: n["pk"]}
    paid = before - env.bc.utxo.get_balance(env.alice.address)
    assert 100 * ART <= paid < 100 * ART + ART                             # the shares and the network fee
    assert env.bc.get_balance(env.alice.address) == env.bc.utxo.get_balance(env.alice.address)      # the change is ordinary money
    assert env.leave(n) == 100 * ART


def test_a_newcomer_takes_nothing_of_a_reward_that_is_still_streaming(env):
    """Before: 10 shares that earned 10 ART kept 0.91 of it when 100 shares were bought right after the settlement."""
    a = env.join(env.bob, 10)
    env.reward(10)
    b = env.join(env.alice, 100, pct=300)
    for _ in range(C.EPOCH_BLOCKS):
        env.step([])
    paid_b = env.t("a") - 10 * ART
    got_a, got_b = env.leave(a), env.leave(b)
    assert abs(got_a - 20 * ART) <= ART // 10 ** 6 and got_a <= 20 * ART + 200
    assert paid_b - 200 <= got_b <= paid_b + 200


def test_a_newcomer_takes_nothing_of_the_epoch_he_joined_in(env, monkeypatch):
    """The reward of an epoch is known a few blocks after its end. A deposit made during the epoch pays for it."""
    a = env.join(env.bob, 10)
    b = env.put(env.alice, 100, pct=400)
    real = type(env.bc.registry).take_pool_rewards
    given = []

    def rewards(self):
        real(self)
        out = {} if given else {env.v: 10 * ART}
        given.append(1)
        return out
    monkeypatch.setattr(type(env.bc.registry), "take_pool_rewards", rewards)
    env.settle()
    assert env.shares() == 110
    for _ in range(C.EPOCH_BLOCKS):
        env.step([])
    paid_b = env.t("a") - 10 * ART
    assert abs(env.leave(a) - 20 * ART) <= 200 and abs(env.leave(b) - paid_b) <= 200


def test_the_stream_of_an_empty_pool_goes_back_to_the_validators(env):
    """Before: one share bought into an emptied pool received everything it still had to stream."""
    a = env.join(env.alice, 1000, pct=0)
    env.step([])
    env.reward(100)
    assert env.t("t") > 0
    ep = env.bc.registry.epochs
    num = (env.bc.height + 1) // C.EPOCH_BLOCKS
    ep[num] = ep.get(num, {"pool": 0, "heights": 1, "attested": {}})
    pool = ep[num]["pool"]
    env.leave(a)
    assert env.t("t") == 0 and env.bc.assets.t["spool"]["streaming"] == ""
    assert ep[num]["pool"] - pool >= 100 * ART                             # (plus this block's own share)
    env.join(env.bob, 1)
    for _ in range(C.EPOCH_BLOCKS):
        env.step([])
    assert spool.price(env.bc.assets, env.v) == C.SPOOL_INITIAL_PRICE


def test_too_small_a_budget_or_a_validator_that_left_returns_everything(env):
    env.join(env.alice, 10)
    env.reward(100)                                                        # the entry price is now 11 ART
    low = shield.new_note(1)
    tx = env.bob.asset_tx(env.bc, "spool_deposit", {"validator": env.v, "denom": 1, "pk": low["pk"]}, amount=ART)
    assert "must carry" in env.bc.add_transaction(tx)[1]
    before = env.bc.utxo.get_balance(env.bob.address)
    n = env.put(env.bob, 1, pct=0)
    env.reward(100)                                                        # dearer than the budget when it would join
    env.settle()
    assert env.shares() == 10 and env.t("x") == 0 and f"p:{n['pk']}" not in env.bc.assets.t["spool"]
    assert before - env.bc.utxo.get_balance(env.bob.address) < ART // 100  # only the fee
    n = env.put(env.bob, 1, note=n)                                        # the key is free again
    env.bc.registry.validators[env.v].exited = True
    env.settle()
    assert env.shares() == 10 and env.t("x") == 0 and check_invariants(env.bc.assets) == []


def test_the_weight_of_an_epoch_counts_waiting_deposits_once(env):
    a = env.join(env.alice, 100)
    n = (env.bc.height + 1) // C.EPOCH_BLOCKS + 1
    env.put(env.bob, 100)
    while (env.bc.height + 1) % C.EPOCH_BLOCKS:
        env.step([])
    b = env.bc.registry.boundaries
    assert b[n]["pool"][env.v][0] == 200 and env.t("g") == 100             # bob is in from the start of epoch n
    env.leave(a)                                                           # before bob's shares are active
    assert env.t("w") == 100
    env.settle()
    env.put(env.alice, 100)                                               # waiting shares of the NEXT epoch hide nothing
    while (env.bc.height + 1) % C.EPOCH_BLOCKS:
        env.step([])
    assert env.bc.registry._time_weights(n)[2][env.v] == 100 * b[n]["pool"][env.v][1]


def test_rings_leave_out_the_notes_of_an_emptied_pool(env):
    old = [env.join(env.alice, 10) for _ in range(3)]
    for o in old:
        env.leave(o)
    new = env.join(env.bob, 10)
    assert list(env.pks(10)) == [3]
    every = {i: env.bc.assets.t["spool"][f"n:{env.v}:10:{i}"] for i in range(4)}
    bad = spool.build_withdraw(new, env.v, every, env.bc.chain_id, Wallet("x").address, 0, env.relay.address)
    assert not env.bc.add_transaction(env.relay.spool_withdraw_tx(env.bc, bad))[0]
    row = create_explorer([env.bc]).test_client().get(f"/spool/notes/{env.v}/10").get_json()
    assert (row["first"], row["total"], row["live"], [x["index"] for x in row["notes"]]) == (3, 1, 1, [3])
    assert env.leave(new) == 10 * ART


def test_the_same_for_the_shield_pool():
    env = test_shield.Env()
    d = test_shield.D1
    for n in env.deposit(env.alice, d, 3):
        env.step([env.relay.shield_withdraw_tx(env.bc, env.withdraw_payload(n, Wallet("z").address, 0, allow_small_ring=True))])
    [new] = env.deposit(env.alice, d, 1)
    assert list(env.pks(d)) == [3]
    row = create_explorer([env.bc]).test_client().get(f"/shield/notes/{d}").get_json()
    assert (row["first"], row["total"], [x["index"] for x in row["notes"]]) == (3, 1, [3])
    env.step([env.relay.shield_withdraw_tx(env.bc, env.withdraw_payload(new, Wallet("y").address, 0, allow_small_ring=True))])


def test_waiting_deposits_are_in_the_state_the_cap_and_the_api(env):
    n = env.put(env.alice, 100)
    clone = AssetState.from_dict(env.bc.assets.view())
    assert clone.view() == env.bc.assets.view() and check_invariants(clone) == []
    from artcoin.core import private_cap
    assert private_cap.spool_custody_sat(env.bc.assets) == 200 * ART == spool.pool_value(env.bc.assets, env.v)
    h = state_hash(env.bc)
    cl = create_explorer([env.bc]).test_client()
    w = cl.get("/spool/waiting").get_json()
    assert w["total"] == 1 and w["waiting"][0]["pk"] == n["pk"] and w["waiting"][0]["active_at"] == spool.active_at(env.bc.height)
    p = cl.get(f"/spool/pool/{env.v}").get_json()
    assert p["queued"] and p["waiting_shares"] == 100 and p["waiting_art"] == 200 * ART
    assert state_hash(env.bc) == h
    while env.bc.height < w["waiting"][0]["active_at"]:
        assert env.shares() == 0
        env.step([])
    assert env.shares() == 100
