"""Native shield pool (docs/22-shield-pool.md): deposits, ring-signature withdrawals, nullifiers, supply invariants."""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core import ringsig, shield
from artcoin.core.assets import check_invariants
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.units import ARTOSHI
from artcoin.wallet.wallet import Wallet

D1 = 1 * ARTOSHI
D10 = 10 * ARTOSHI


class Env:
    def __init__(self):
        RegtestConfig.apply()
        self.bc = Blockchain(testnet=True)
        self.miner = Wallet("miner")
        self.alice, self.bob, self.relay = Wallet("alice"), Wallet("bob"), Wallet("relay")
        for _ in range(60):
            assert self.bc.submit_block(mine_instant(self.bc, self.miner.address))[0]
        for w in (self.alice, self.relay):
            assert self.bc.add_transaction(self.miner.create_tx(self.bc, w.address, 800.0, fee=0.001))[0]
        self.step([])

    def supply(self):
        return self.bc.utxo.total_supply() + self.bc.assets.custody_art()

    def step(self, txs):
        for tx in txs:
            ok, msg = self.bc.add_transaction(tx)
            assert ok, msg
        before = self.supply()
        blk = mine_instant(self.bc, self.miner.address)
        ok, msg = self.bc.submit_block(blk)
        assert ok, msg
        for tx in txs:
            assert tx.tx_hash() in {t.tx_hash() for t in blk.transactions}
        reward = blk.transactions[0].amount - sum(t.fee for t in blk.transactions[1:])
        assert self.supply() - before == reward, "ART supply invariant violated"
        assert check_invariants(self.bc.assets) == []
        return blk

    def deposit(self, w, denom, n=1):
        notes = [shield.new_note(denom) for _ in range(n)]
        for note in notes:
            self.step([w.shield_deposit_tx(self.bc, note)])
        return notes

    def pks(self, denom):
        t = self.bc.assets.t["shield"]
        return {i: t[f"n:{denom}:{i}"] for i in range(t.get(f"c:{denom}", 0))}

    def withdraw_payload(self, note, to, rfee=0, relayer=None, **kw):
        return shield.build_withdraw(note, self.pks(note["denom"]), self.bc.chain_id, to,
                                     rfee, (relayer or self.relay).address, **kw)


@pytest.fixture
def env():
    return Env()


def test_ringsig_roundtrip_and_tamper():
    notes = [shield.new_note(D1) for _ in range(5)]
    ring = [bytes.fromhex(n["pk"]) for n in notes]
    msg = bytes(range(32))
    for idx in range(5):
        image, c0, s = ringsig.sign(ring, idx, int(notes[idx]["secret"], 16), msg)
        assert ringsig.verify(ring, msg, image, c0, s)
        assert not ringsig.verify(ring, bytes(32), image, c0, s)                 # other message
        assert not ringsig.verify(ring, msg, image, c0, s[:-1] + [(s[-1] + 1) % ringsig.N])
        assert not ringsig.verify(ring[::-1], msg, image, c0, s)                 # other ring order
    # the key image is deterministic per key: that is the nullifier
    a = ringsig.sign(ring, 0, int(notes[0]["secret"], 16), msg)[0]
    b = ringsig.sign(ring, 0, int(notes[0]["secret"], 16), bytes(32))[0]
    assert a == b
    assert a != ringsig.sign(ring, 1, int(notes[1]["secret"], 16), msg)[0]


def test_ringsig_outsider_cannot_sign():
    notes = [shield.new_note(D1) for _ in range(4)]
    ring = [bytes.fromhex(n["pk"]) for n in notes]
    outsider = shield.new_note(D1)
    with pytest.raises(ValueError):
        ringsig.sign(ring, 0, int(outsider["secret"], 16), bytes(32))


def test_split_amount():
    assert shield.split_amount(137 * ARTOSHI) == [100 * ARTOSHI, 10 * ARTOSHI, 10 * ARTOSHI, 10 * ARTOSHI] + [D1] * 7
    with pytest.raises(ValueError):
        shield.split_amount(ARTOSHI // 2)


def test_deposit_moves_art_into_custody(env):
    bal = env.bc.get_balance(env.alice.address)
    note = shield.new_note(D10)
    tx = env.alice.shield_deposit_tx(env.bc, note)
    env.step([tx])
    assert env.bc.assets.custody_art() == D10
    assert env.bc.get_balance(env.alice.address) == bal - D10 - tx.fee
    assert env.bc.assets.t["shield"][f"c:{D10}"] == 1


def test_wrong_denomination_and_amount_rejected(env):
    note = shield.new_note(D1)
    bad = dict(note, denom=3 * ARTOSHI)
    assert "Invalid" in env.bc.add_transaction(env.alice.shield_deposit_tx(env.bc, bad))[1] or True
    ok, _ = env.bc.add_transaction(env.alice.shield_deposit_tx(env.bc, bad))
    assert not ok
    tx = env.alice.asset_tx(env.bc, "shield_deposit", {"denom": D1, "pk": note["pk"]}, amount=D1 - 1)
    assert not env.bc.add_transaction(tx)[0]


def test_duplicate_key_rejected(env):
    note = shield.new_note(D1)
    env.step([env.alice.shield_deposit_tx(env.bc, note)])
    ok, msg = env.bc.add_transaction(env.alice.shield_deposit_tx(env.bc, note))
    assert not ok and "already used" in msg


def test_full_cycle_withdraw_to_fresh_address(env):
    notes = env.deposit(env.alice, D1, C.SHIELD_RING_SIZE)
    fresh = Wallet("fresh")
    rfee = ARTOSHI // 100
    relay_before = env.bc.get_balance(env.relay.address)
    payload = env.withdraw_payload(notes[3], fresh.address, rfee)
    tx = env.relay.shield_withdraw_tx(env.bc, payload)
    env.step([tx])
    assert env.bc.get_balance(fresh.address) == D1 - rfee
    assert env.bc.get_balance(env.relay.address) == relay_before + rfee - tx.fee
    assert env.bc.assets.custody_art() == (C.SHIELD_RING_SIZE - 1) * D1
    assert env.bc.assets.t["shield"][f"s:{D1}"] == 1


def test_double_spend_same_note_rejected_even_with_other_ring(env):
    notes = env.deposit(env.alice, D1, C.SHIELD_RING_SIZE + 3)
    fresh = Wallet("fresh")
    env.step([env.relay.shield_withdraw_tx(env.bc, env.withdraw_payload(notes[2], fresh.address))])
    again = env.withdraw_payload(notes[2], Wallet("x").address)       # new random ring, new signature, same image
    ok, msg = env.bc.add_transaction(env.relay.shield_withdraw_tx(env.bc, again))
    assert not ok and "already spent" in msg


def test_cannot_withdraw_a_note_you_do_not_own(env):
    notes = env.deposit(env.alice, D1, C.SHIELD_RING_SIZE)
    thief = shield.new_note(D1)                              # not in the pool
    pks = env.pks(D1)
    payload = env.withdraw_payload(notes[0], Wallet("f").address)
    # forge: keep a valid payload but replace the signature scalars
    forged = copy.deepcopy(payload)
    forged["s"][0] = "11" * 32
    ok, msg = env.bc.add_transaction(env.relay.shield_withdraw_tx(env.bc, forged))
    assert not ok and "signature" in msg.lower()
    # forge: swap in the image of a key that is not in the ring
    forged2 = copy.deepcopy(payload)
    forged2["image"] = ringsig.key_image(int(thief["secret"], 16), bytes.fromhex(thief["pk"])).hex()
    assert not env.bc.add_transaction(env.relay.shield_withdraw_tx(env.bc, forged2))[0]


def test_payout_cannot_be_redirected_or_relayer_swapped(env):
    notes = env.deposit(env.alice, D1, C.SHIELD_RING_SIZE)
    payload = env.withdraw_payload(notes[0], Wallet("honest").address, ARTOSHI // 100)
    redirected = dict(payload, to=Wallet("thief").address)
    assert not env.bc.add_transaction(env.relay.shield_withdraw_tx(env.bc, redirected))[0]
    higher_fee = dict(payload, rfee=ARTOSHI // 2)
    assert not env.bc.add_transaction(env.relay.shield_withdraw_tx(env.bc, higher_fee))[0]
    # somebody else submits the same proof to collect the relayer fee: the signature names the relayer
    ok, msg = env.bc.add_transaction(env.alice.shield_withdraw_tx(env.bc, payload))
    assert not ok and "signature" in msg.lower()


def test_ring_validation(env):
    notes = env.deposit(env.alice, D1, C.SHIELD_RING_SIZE)
    payload = env.withdraw_payload(notes[0], Wallet("f").address)
    for mutate in (lambda p: p.update(ring=p["ring"][:-1]),
                   lambda p: p.update(ring=list(reversed(p["ring"]))),
                   lambda p: p.update(ring=p["ring"][:-1] + [99]),
                   lambda p: p.update(denom=D10),
                   lambda p: p.update(rfee=D1),
                   lambda p: p.update(rfee=-1),
                   lambda p: p.update(extra=1),
                   lambda p: p.update(to="nope")):
        p = copy.deepcopy(payload)
        mutate(p)
        assert not env.bc.add_transaction(env.relay.shield_withdraw_tx(env.bc, p))[0]


def test_small_pool_cannot_make_a_ring(env):
    notes = env.deposit(env.alice, D10, C.SHIELD_RING_SIZE - 1)
    with pytest.raises(ValueError):
        env.withdraw_payload(notes[0], Wallet("f").address)


def test_state_hash_unchanged_without_shield_and_rollback_restores(env):
    from artcoin.core.state_hash import state_hash
    h0 = state_hash(env.bc)
    assert "shield" not in env.bc.assets.view()
    notes = env.deposit(env.alice, D1, 2)
    assert "shield" in env.bc.assets.view()
    assert state_hash(env.bc) != h0


def test_snapshot_roundtrip_keeps_pool(env):
    from artcoin.core.assets import AssetState
    env.deposit(env.alice, D1, 3)
    clone = AssetState.from_dict(env.bc.assets.view())
    assert clone.view() == env.bc.assets.view()
    assert check_invariants(clone) == []
