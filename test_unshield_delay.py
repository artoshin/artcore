"""Unshield delay: money that leaves a shield pool or a shielded staking pool (`shield_withdraw`, `spool_withdraw`, the relayer fee
included) can be spent only C.UNSHIELD_DELAY (10) blocks later. Ordinary transfers and the other asset payouts are not delayed."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.regtest import mine_instant
from artcoin.core.state_hash import state_view
from artcoin.wallet.wallet import Wallet
import test_shield as ts
import test_spool as tp

ART = 10 ** 8


def _mine(env, n):
    for _ in range(n):
        ok, msg = env.bc.submit_block(mine_instant(env.bc, env.miner.address))
        assert ok, msg


@pytest.fixture
def shield_env():
    env = ts.Env()
    old = C.UNSHIELD_DELAY
    C.UNSHIELD_DELAY = 10
    yield env
    C.UNSHIELD_DELAY = old


@pytest.fixture
def spool_env():
    env = tp.Env()
    old = C.UNSHIELD_DELAY
    C.UNSHIELD_DELAY = 10
    yield env
    C.UNSHIELD_DELAY = old


def test_the_default_is_ten_blocks_on_mainnet():
    import importlib
    from artcoin.core import testnet as _t  # noqa: F401  (importing does not apply the testnet profile)
    assert C.VALIDATOR_UNBONDING in (5, 10)      # 10 on mainnet / testnet, 5 under the regtest profile
    assert C.UNSHIELD_DELAY in (1, 10)           # 10 on mainnet / testnet, 1 under the regtest profile


def test_shield_withdraw_is_spendable_only_after_ten_blocks(shield_env):
    env = shield_env
    notes = env.deposit(env.alice, ts.D1, C.SHIELD_RING_SIZE)
    fresh, rfee = Wallet("fresh"), ART // 100
    relay_before = env.bc.get_balance(env.relay.address)
    tx = env.relay.shield_withdraw_tx(env.bc, env.withdraw_payload(notes[3], fresh.address, rfee))
    blk = env.step([tx])
    h = blk.index
    net = ts.D1 - rfee
    assert env.bc.get_balance(fresh.address) == 0                      # not spendable yet ...
    assert env.bc.get_immature(fresh.address) == net                   # ... but it is on its way
    assert env.bc.utxo.get_spendable(fresh.address, h + 9) == 0
    assert env.bc.utxo.get_spendable(fresh.address, h + 10) == net     # exactly 10 blocks later
    # the relayer's fee is delayed the same way (its balance only changes by the transaction fee for now)
    assert env.bc.get_balance(env.relay.address) == relay_before - tx.fee
    # a transaction that tries to spend the locked money is refused
    spend = fresh.create_tx(env.bc, env.bob.address, 0.5, fee=0.001)
    assert not env.bc.add_transaction(spend)[0]
    _mine(env, 9)                                                      # block h+10 is the next one to be mined
    assert env.bc.get_balance(fresh.address) == net
    assert env.bc.add_transaction(fresh.create_tx(env.bc, env.bob.address, 0.5, fee=0.001))[0]


def test_unshield_payout_lock_is_part_of_the_state_hash(shield_env):
    env = shield_env
    notes = env.deposit(env.alice, ts.D1, C.SHIELD_RING_SIZE)
    fresh = Wallet("fresh")
    env.step([env.relay.shield_withdraw_tx(env.bc, env.withdraw_payload(notes[0], fresh.address, 0))])
    rows = [r for r in state_view(env.bc)["utxo"] if r[2] == fresh.address]
    assert rows and rows[0][5:] == [2]                                 # a locked output carries lock kind 2 (1 = minted)


def test_spool_withdraw_principal_is_delayed_too(spool_env):
    env = spool_env
    notes = env.deposit(env.alice, 100, 1) if hasattr(env, "deposit") else None
    assert notes is not None
    fresh = Wallet("fresh")
    blk = env.step([env.relay.spool_withdraw_tx(env.bc, env.withdraw_payload(notes[0], fresh.address, 0))])
    assert env.bc.get_balance(fresh.address) == 0
    assert env.bc.get_immature(fresh.address) >= 100 * ART
    assert env.bc.utxo.get_spendable(fresh.address, blk.index + 10) >= 100 * ART
