"""ArtCoin -- Full validator lifecycle integration tests.

Every step is a SIGNED TRANSACTION confirmed by a block (core/actions.py):
register -> stake -> mine (epoch rewards) -> claim -> unstake -> unbonding
unlock -> exit -- tests the whole flow at the Blockchain level (not just ValidatorRegistry alone), since this is
exactly where correctness of the ART <-> artoshi bridge can be verified.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant, mine_attested, do_action
from artcoin.core.units import art_to_artoshi, artoshi_to_art
from artcoin.wallet.wallet import Wallet


def _chain_at_validator_phase():
    RegtestConfig.apply()   # VALIDATOR_PHASE_START=5, STAKE_MIN=10 ART
    bc = Blockchain(testnet=True)
    w = Wallet("validator")
    for _ in range(6):
        blk = mine_instant(bc, w.address)
        ok, msg = bc.submit_block(blk)
        assert ok, msg
    return bc, w


def inject_nfts(bc, w, n, rarity="Common", boost=5, tag="x"):
    """Test shortcut: put `n` NFTs straight into the owner's holdings."""
    from artcoin.core.nft import ArtNFT
    ids = []
    for i in range(n):
        nft = ArtNFT.create(f"{tag}{w.address}{i}{rarity}"*3, i, w.address, 0.5, 0,
                            rarity, boost, timestamp=0)
        bc.nfts[nft.nft_id] = nft
        ids.append(nft.nft_id)
    return ids


def _register_validator(bc, w, rarity="Common", boost=5, name="", *attesters):
    """Register `w` as a validator through a signed validator_register tx
    (10 NFTs burned + 10 locked + 10 ART burned). Returns the locked NFT ids."""
    burn = inject_nfts(bc, w, 10, tag="b")
    lock = inject_nfts(bc, w, 10, rarity, boost, tag="l")
    tx = w.validator_register_tx(bc, burn, lock, name=name)
    ok, msg = do_action(bc, w.address, tx, *attesters)
    assert ok, msg
    assert bc.registry.get_info(w.address) is not None
    return lock


def _fund(bc, miner, to, art):
    ok, msg = bc.add_transaction(miner.create_tx(bc, to.address, art, fee=0.001))
    assert ok, msg
    assert bc.submit_block(mine_instant(bc, miner.address))[0]


def test_register_validator_burns_10_locks_10_and_gives_the_boost():
    bc, w = _chain_at_validator_phase()
    bal0 = bc.get_balance(w.address)
    lock = _register_validator(bc, w, "Mythic", 50)
    v = bc.registry.get_info(w.address)
    assert v.nft_boost == 500                        # 10 Mythic = +500% (the maximum)
    assert v.nft_ids == lock
    assert all(bc.nfts[i].staked_to == w.address for i in lock)
    assert sum(1 for n in bc.nfts.values() if n.owner == w.address and not n.staked_to) \
        == sum(1 for n in bc.nfts.values() if n.owner == w.address) - 10
    # spendable = old balance + the block reward (w mined it, so the fee comes
    # back) - 10 ART burned - stake locked
    stake = C.VALIDATOR_STAKE_MIN
    reg_tx = [t for t in bc.last_block.transactions if t.tx_type == "validator_register"][0]
    assert reg_tx.amount == C.VALIDATOR_BURN
    assert bc.get_balance(w.address) == (bal0 + bc.block_reward(bc.last_block.index)
                                         - C.VALIDATOR_BURN - stake)


def test_register_validator_fails_before_phase():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)   # height=0, VALIDATOR_PHASE_START=5
    w = Wallet("early")
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    burn, lock = inject_nfts(bc, w, 10, tag="b"), inject_nfts(bc, w, 10, tag="l")
    ok, msg = bc.add_transaction(w.validator_register_tx(bc, burn, lock))
    assert not ok and ("phase" in msg or "not started" in msg)


def test_register_validator_fails_insufficient_balance():
    bc, w2 = _chain_at_validator_phase()
    poor = Wallet("poor")   # 0 balance: cannot even pay the fee
    burn, lock = inject_nfts(bc, poor, 10, tag="b"), inject_nfts(bc, poor, 10, tag="l")
    ok, msg = bc.add_transaction(poor.validator_register_tx(bc, burn, lock))
    assert not ok


def test_register_validator_needs_exactly_10_burned_and_10_locked():
    bc, w = _chain_at_validator_phase()
    ids = inject_nfts(bc, w, 25)
    for burn, lock in ((ids[:9], ids[10:20]), (ids[:10], ids[10:19]), (ids[:11], ids[11:21]),
                       (ids[:10], ids[5:15])):             # overlapping lists
        ok, msg = bc.add_transaction(w.validator_register_tx(bc, burn, lock))
        assert not ok, (len(burn), len(lock))
    assert bc.registry.get_info(w.address) is None
    assert len(bc.nfts) >= 25                              # nothing was burned


def test_nfts_cannot_be_registered_by_someone_who_does_not_own_them():
    bc, w = _chain_at_validator_phase()
    thief = Wallet("thief")
    _fund(bc, w, thief, 100)
    ids = inject_nfts(bc, w, 20)                           # owned by w
    ok, msg = bc.add_transaction(thief.validator_register_tx(bc, ids[:10], ids[10:]))
    assert not ok and "not your" in msg.lower()


def test_locked_nfts_cannot_be_sent_or_merged_and_are_released_on_exit():
    bc, w = _chain_at_validator_phase()
    lock = _register_validator(bc, w)
    other = Wallet("buyer")
    ok, msg = bc.add_transaction(w.nft_transfer_tx(bc, other.address, lock[0]))
    assert not ok and "locked" in msg.lower()
    # the exit releases them (they can then be sold)
    ok, msg = do_action(bc, w.address, w.validator_exit_tx(bc))
    assert ok, msg
    assert all(bc.nfts[i].staked_to == "" for i in lock)
    ok, msg = do_action(bc, w.address, w.nft_transfer_tx(bc, other.address, lock[0]))
    assert ok, msg
    assert bc.nfts[lock[0]].owner == other.address


def test_stake_deducts_from_stakers_spendable_balance():
    bc, w = _chain_at_validator_phase()
    _register_validator(bc, w)

    staker = Wallet("staker")
    _fund(bc, w, staker, 100.0)
    bal_before = bc.get_balance(staker.address)
    assert bal_before > 0

    tx = staker.stake_tx(bc, w.address, 20.0)
    ok, msg = do_action(bc, w.address, tx)
    assert ok, msg

    bal_after = bc.get_balance(staker.address)
    assert bal_before - bal_after == art_to_artoshi(20.0) + tx.fee   # locked, not moved
    assert bc.utxo.get_balance(staker.address) == bal_before - tx.fee   # still owned


def test_delegator_minimum_is_1_art():
    bc, w = _chain_at_validator_phase()
    _register_validator(bc, w)
    staker = Wallet("small")
    _fund(bc, w, staker, 50.0)
    ok, msg = bc.add_transaction(staker.stake_tx(bc, w.address, 0.5))
    assert not ok and "minimum" in msg.lower()
    ok, msg = do_action(bc, w.address, staker.stake_tx(bc, w.address, 1.0))
    assert ok, msg


def test_full_reward_distribution_and_claim_cycle():
    bc, w = _chain_at_validator_phase()
    _register_validator(bc, w)
    staker = Wallet("staker2")
    _fund(bc, w, staker, 100.0)
    ok, msg = do_action(bc, w.address, staker.stake_tx(bc, w.address, 20.0), w)
    assert ok, msg

    # active only after MIN_ACTIVE_BLOCKS (100); then two full epochs pass so
    # at least one is settled with the validator attesting every block
    for _ in range(100 + 2 * C.EPOCH_BLOCKS + 4):
        assert bc.submit_block(mine_attested(bc, w.address, w))[0]

    pending = bc.get_pending_rewards(staker.address)
    assert pending["staker_rewards"] > 0, "staker accumulated no rewards at all"
    owed = pending["staker_rewards"]

    bal0 = bc.get_balance(staker.address)
    claim = staker.claim_tx(bc)
    ok, msg = do_action(bc, w.address, claim, w)
    assert ok, msg
    assert bc.get_balance(staker.address) == bal0 + art_to_artoshi(owed) - claim.fee

    # nothing left: a second claim is refused
    ok, msg = bc.add_transaction(staker.claim_tx(bc))
    assert not ok and "nothing" in msg.lower()


def test_unstake_unbonds_then_unlocks_without_minting():
    bc, w = _chain_at_validator_phase()
    _register_validator(bc, w)
    staker = Wallet("staker3")
    _fund(bc, w, staker, 100.0)
    ok, msg = do_action(bc, w.address, staker.stake_tx(bc, w.address, 15.0))
    assert ok, msg
    supply, supply_height = bc.utxo.total_supply(), bc.height
    ok, msg = do_action(bc, w.address, staker.unstake_tx(bc, w.address, 15.0))
    assert ok, msg

    status = bc.registry.get_unbonding_status(staker.address)
    assert len(status) == 1
    unlock_h = status[0]["unlock_block"]
    locked_now = bc.registry.locked_of(staker.address)
    assert locked_now == art_to_artoshi(15.0)          # still locked while unbonding

    max_iters = 500
    while bc.height < unlock_h and max_iters > 0:
        bc.submit_block(mine_instant(bc, w.address))
        max_iters -= 1
    assert bc.height >= unlock_h
    bc.submit_block(mine_instant(bc, w.address))
    assert bc.registry.locked_of(staker.address) == 0  # spendable again
    assert not any(t.tx_type == "unstake_release" for b in bc.chain for t in b.transactions)
    # unlocking mints nothing: the supply grew only by the block rewards mined since
    grown = bc.utxo.total_supply() - supply
    rewards = sum(bc.block_reward(i) for i in range(supply_height + 1, bc.height + 1))
    assert grown == rewards


def test_exit_unbonds_the_validator_and_every_delegator():
    bc, w = _chain_at_validator_phase()
    lock = _register_validator(bc, w)
    d = Wallet("delegator")
    _fund(bc, w, d, 100.0)
    ok, msg = do_action(bc, w.address, d.stake_tx(bc, w.address, 30.0))
    assert ok, msg
    own = bc.registry.self_stake(bc.registry.get_info(w.address))
    assert own == 10.0

    ok, msg = do_action(bc, w.address, w.validator_exit_tx(bc))
    assert ok, msg
    v = bc.registry.get_info(w.address)
    assert v.exited is True and v.nft_ids == []
    assert all(bc.nfts[i].staked_to == "" for i in lock)
    q = {(e["staker"], e["amount"]) for e in bc.registry.unbonding_queue}
    assert (w.address, 10.0) in q and (d.address, 30.0) in q      # delegator is NOT stranded
    assert d.address not in bc.registry.staker_balances.get(w.address, {})
    assert bc.registry.locked_of(d.address) == art_to_artoshi(30.0)
