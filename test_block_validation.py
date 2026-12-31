"""ArtCoin -- regression tests for the two critical consensus bugs (B1, B2)
and the block-level transaction rules.

B1  submit_block() never checked the transactions INSIDE a block, so a miner
    could put "victim -> attacker" (unsigned!) into its own block, mint money
    with negative amounts, or smuggle in staker_reward / unstake_release
    transactions. validate_tx() only guarded the mempool.
B2  tx_hash() concatenated its fields without separators, so a signed
    transaction's amount/fee could be re-split without invalidating the
    signature.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import json
import pytest

from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction, Block, merkle_root
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.units import art_to_artoshi
from artcoin.core import constants as C
from artcoin.wallet.wallet import Wallet


# -- helpers ------------------------------------------------------------------

def _chain():
    RegtestConfig.apply()
    return Blockchain(testnet=True)


def _mine(bc, addr, n=1):
    for _ in range(n):
        ok, msg = bc.submit_block(mine_instant(bc, addr))
        assert ok, msg


def _block_with(bc, miner_addr, txs, coinbase_amount=None):
    """A block the way an ATTACKER could assemble it: honest candidate header,
    but a transaction list of their own choosing (re-hashed, merkle fixed)."""
    cand = bc.create_candidate(miner_addr)
    cb = cand.transactions[0]
    if coinbase_amount is not None:
        cb.amount = coinbase_amount
    cand.transactions = [cb] + list(txs)
    cand.merkle_root = merkle_root([t.tx_hash() for t in cand.transactions])
    cand.timestamp = max(cand.timestamp, bc.last_block.timestamp + 1)
    cand.hash = cand.compute_hash()
    return cand


def _signed(w, bc, to, amount_art, fee_art=0.001, nonce=None, **over):
    nonce = nonce if nonce is not None else bc.account_nonces[w.address] + 1
    tx = Transaction(sender=w.address, recipient=to,
                     amount=art_to_artoshi(amount_art), fee=art_to_artoshi(fee_art),
                     nonce=nonce, public_key=w.public_key_hex,
                     chain_id=bc.chain_id, **over)
    tx.signature = w.sign(tx.tx_hash())
    return tx


# -- B1: forged / invalid transactions inside blocks --------------------------

def test_unsigned_theft_tx_in_block_rejected():
    """The reported attack: miner includes 'victim -> attacker 50 ART' with no signature."""
    bc = _chain()
    victim, attacker = Wallet("victim"), Wallet("attacker")
    _mine(bc, victim.address, 2)
    before_v = bc.get_balance(victim.address)

    theft = Transaction(sender=victim.address, recipient=attacker.address,
                        amount=art_to_artoshi(50), fee=0, nonce=1,
                        chain_id=bc.chain_id)          # NO signature, NO public key
    ok, msg = bc.submit_block(_block_with(bc, attacker.address, [theft]))
    assert not ok, "a block with an unsigned transfer must be rejected"
    assert bc.get_balance(victim.address) == before_v
    assert bc.get_balance(attacker.address) == 0


def test_forged_signature_wrong_key_rejected():
    """Signed by the attacker's key but claiming the victim as sender."""
    bc = _chain()
    victim, attacker = Wallet("victim"), Wallet("attacker")
    _mine(bc, victim.address, 2)
    tx = Transaction(sender=victim.address, recipient=attacker.address,
                     amount=art_to_artoshi(10), fee=art_to_artoshi(0.001), nonce=1,
                     public_key=attacker.public_key_hex, chain_id=bc.chain_id)
    tx.signature = attacker.sign(tx.tx_hash())
    ok, msg = bc.submit_block(_block_with(bc, attacker.address, [tx]))
    assert not ok and "does not match" in msg


def test_negative_amount_cannot_mint_money():
    """amount < 0 used to make UTXOSet._deduct() 'return change' = free money."""
    bc = _chain()
    w = Wallet("w")
    _mine(bc, w.address, 2)
    supply = bc.utxo.total_supply()
    tx = _signed(w, bc, Wallet("x").address, -5.0, fee_art=0.001)
    ok, msg = bc.submit_block(_block_with(bc, w.address, [tx]))
    assert not ok
    assert bc.utxo.total_supply() == supply
    ok, msg = bc.add_transaction(tx)               # mempool must refuse it too
    assert not ok


def test_overspend_rejected_even_with_valid_signature():
    bc = _chain()
    w = Wallet("w")
    _mine(bc, w.address, 1)                         # 50 ART
    tx = _signed(w, bc, Wallet("x").address, 1_000.0)
    ok, msg = bc.submit_block(_block_with(bc, w.address, [tx]))
    assert not ok and "Insufficient balance" in msg


def test_cumulative_overspend_inside_one_block_rejected():
    """Two txs that are each affordable but not together."""
    bc = _chain()
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 1)                         # 50 ART
    t1 = _signed(w, bc, x.address, 30.0, nonce=1)
    t2 = _signed(w, bc, x.address, 30.0, nonce=2)
    ok, msg = bc.submit_block(_block_with(bc, w.address, [t1, t2]))
    assert not ok and "Insufficient balance" in msg


def test_replayed_transfer_rejected_in_later_block():
    bc = _chain()
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 2)
    tx = _signed(w, bc, x.address, 1.0)
    ok, msg = bc.submit_block(_block_with(bc, w.address, [tx]))
    assert ok, msg
    ok, msg = bc.submit_block(_block_with(bc, w.address, [tx]))
    assert not ok                                   # same tx again


def test_replay_after_confirmed_hash_set_was_trimmed():
    """confirmed_tx_hashes is trimmed at 100k entries; the per-sender nonce
    rule must still stop a replay of an old transfer."""
    bc = _chain()
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 2)
    tx = _signed(w, bc, x.address, 1.0)
    ok, msg = bc.submit_block(_block_with(bc, w.address, [tx]))
    assert ok, msg
    bc.confirmed_tx_hashes.clear()                  # simulate the trim
    ok, msg = bc.submit_block(_block_with(bc, w.address, [tx]))
    assert not ok and "nonce" in msg.lower()


def test_empty_or_wrong_chain_id_rejected():
    bc = _chain()
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 2)
    for cid in ("", "otherchain00test"):
        tx = Transaction(sender=w.address, recipient=x.address,
                         amount=art_to_artoshi(1), fee=art_to_artoshi(0.001), nonce=1,
                         public_key=w.public_key_hex, chain_id=cid)
        tx.signature = w.sign(tx.tx_hash())
        assert not bc.add_transaction(tx)[0]
        assert not bc.submit_block(_block_with(bc, w.address, [tx]))[0]


def test_valid_transfer_still_confirms():
    bc = _chain()
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 2)
    tx = w.create_tx(bc, x.address, 3.0, fee=0.001)
    ok, msg = bc.add_transaction(tx)
    assert ok, msg
    _mine(bc, w.address, 1)
    assert bc.get_balance(x.address) == art_to_artoshi(3.0)


def test_injected_system_transactions_rejected():
    """The old node-issued money printers no longer exist at all: any block or
    mempool entry using them is refused (money is only created by the coinbase
    and by a signed `claim` of rewards the chain itself credited)."""
    bc = _chain()
    m = Wallet("miner")
    _mine(bc, m.address, 1)
    supply = bc.utxo.total_supply()
    for t in ("staker_reward", "unstake_release", "validator_reward"):
        mint = Transaction(sender="0" * 64, recipient=m.address,
                           amount=art_to_artoshi(1_000_000), fee=0, nonce=99,
                           tx_type=t)
        ok, msg = bc.submit_block(_block_with(bc, m.address, [mint]))
        assert not ok and "Unknown transaction type" in msg, (t, msg)
        assert not bc.add_transaction(mint)[0], t   # nor via /tx/receive
    assert bc.utxo.total_supply() == supply


def test_claim_mints_exactly_what_the_chain_credited_once():
    bc = _chain()
    m, s = Wallet("miner"), Wallet("staker")
    _mine(bc, m.address, 1)
    _mine(bc, s.address, 1)                        # the staker needs a little ART for the fee
    bc.registry.staker_rewards[s.address] = 5.0    # credited by an epoch settlement
    before = bc.get_balance(s.address)
    tx = s.claim_tx(bc)
    ok, msg = bc.add_transaction(tx)
    assert ok, msg
    _mine(bc, m.address, 1)
    assert bc.get_balance(s.address) == before + art_to_artoshi(5) - tx.fee
    assert bc.registry.staker_rewards[s.address] == 0.0
    ok, msg = bc.submit_block(_block_with(bc, m.address, [tx]))
    assert not ok                                  # cannot be paid out twice
    assert not bc.add_transaction(s.claim_tx(bc))[0]   # nothing left to claim
    # the explorer shows what it paid (a claim carries no amount): recorded, kept in the snapshot, and found from its
    # unspent payout for a claim mined before the record existed
    assert bc.claimed_amount(tx.tx_hash()) == art_to_artoshi(5)
    assert bc._state_snapshot_dict()["claimed"]
    bc.__dict__["_claimed"] = {}
    assert bc.claimed_amount(tx.tx_hash()) == art_to_artoshi(5)      # from the UTXO
    assert bc.claimed_amount("ab" * 32) is None


def test_supply_cap_applies_to_every_money_creating_type():
    bc = _chain()
    m = Wallet("miner")
    _mine(bc, m.address, 1)
    room = C.MAX_SUPPLY - bc.utxo.total_supply()
    bc.registry.staker_rewards[m.address] = (room + 1) / C.ARTOSHI    # more than may ever exist
    tx = m.claim_tx(bc)
    ok, msg = bc.submit_block(_block_with(bc, m.address, [tx]))
    assert not ok and "Supply cap" in msg


def test_coinbase_rules():
    bc = _chain()
    m = Wallet("m")
    _mine(bc, m.address, 1)
    # second coinbase
    extra = Transaction(sender="0" * 64, recipient=m.address, amount=1, fee=0,
                        nonce=len(bc.chain), tx_type="coinbase", memo="dup")
    ok, msg = bc.submit_block(_block_with(bc, m.address, [extra]))
    assert not ok and "coinbase" in msg.lower()
    # coinbase that is not first
    cand = bc.create_candidate(m.address)
    cand.transactions = list(reversed(cand.transactions + [Transaction(
        sender="0" * 64, recipient=m.address, amount=0, fee=0, nonce=5,
        tx_type="transfer", memo="x")]))
    cand.merkle_root = merkle_root([t.tx_hash() for t in cand.transactions])
    cand.hash = cand.compute_hash()
    assert not bc.submit_block(cand)[0]
    # inflated coinbase
    ok, msg = bc.submit_block(_block_with(bc, m.address, [],
                                          coinbase_amount=bc.block_reward() + 1))
    assert not ok and "Inflation" in msg


def test_unknown_tx_type_rejected():
    bc = _chain()
    m = Wallet("m")
    _mine(bc, m.address, 1)
    weird = Transaction(sender=m.address, recipient="x", amount=0, fee=0, nonce=1,
                        tx_type="mint_everything")
    assert not bc.submit_block(_block_with(bc, m.address, [weird]))[0]


def test_candidate_skips_invalid_mempool_entries():
    """A stale/invalid tx in the mempool must not poison every block we mine."""
    bc = _chain()
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 2)
    good = w.create_tx(bc, x.address, 1.0, fee=0.001)
    assert bc.add_transaction(good)[0]
    bad = _signed(Wallet("poor"), bc, x.address, 5.0)    # signed, but no funds
    bc.pending_tx.append(bad)                            # bypass the mempool check
    cand = bc.create_candidate(w.address)
    hashes = [t.tx_hash() for t in cand.transactions]
    assert good.tx_hash() in hashes and bad.tx_hash() not in hashes
    ok, msg = bc.submit_block(mine_instant(bc, w.address))
    assert ok, msg


# -- B1: restart/replay and reorg still work with the new rules ---------------

def test_persistence_roundtrip_keeps_consensus_state(tmp_path):
    RegtestConfig.apply()
    db = str(tmp_path / "chain.db")
    bc = Blockchain(testnet=True, db_path=db)
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 3)
    tx = w.create_tx(bc, x.address, 2.0, fee=0.001)
    assert bc.add_transaction(tx)[0]
    _mine(bc, w.address, 1)
    bc.flush_state(); bc.close()

    re = Blockchain.open_db(db, testnet=True)
    assert re.height == 4
    assert re.get_balance(x.address) == art_to_artoshi(2.0)
    assert re.account_nonces[w.address] == 1
    # transfer replayed after restart is refused
    assert not re.submit_block(_block_with(re, w.address, [tx]))[0]
    re.close()


def test_reorg_to_chain_with_unbacked_claim_is_refused():
    """A peer cannot mint money by handing us a longer chain that contains a
    `claim` of rewards the chain never credited: replayed from genesis, the
    claim finds nothing to pay."""
    RegtestConfig.apply()
    ours = Blockchain(testnet=True)
    theirs = Blockchain(testnet=True)
    m = Wallet("m")
    _mine(ours, m.address, 1)
    _mine(theirs, m.address, 2)
    theirs.registry.staker_rewards[m.address] = 1000.0     # state only THEY believe in
    ok, msg = theirs.add_transaction(m.claim_tx(theirs))
    assert ok, msg
    _mine(theirs, m.address, 2)
    assert any(t.tx_type == "claim" for b in theirs.chain for t in b.transactions)
    ok, msg = ours.try_replace_chain([b.to_dict() for b in theirs.chain])
    assert not ok and "Nothing to claim" in msg


# -- B2: tx_hash is unambiguous -----------------------------------------------

def _tx(**kw):
    base = dict(sender="ART1" + "a" * 72, recipient="ART1" + "b" * 72, amount=1,
                fee=1, nonce=1, timestamp=1_700_000_000, tx_type="transfer",
                memo="", chain_id="cid")
    base.update(kw)
    return Transaction(**base)


def test_tx_hash_field_boundaries_are_unambiguous():
    # the reported collision: amount/fee re-split
    a = _tx(amount=123456789, fee=15000)
    b = _tx(amount=1234567891, fee=5000)
    assert a.tx_hash() != b.tx_hash()
    # other boundary shifts the old concatenation could not tell apart
    assert _tx(amount=12, fee=3).tx_hash() != _tx(amount=1, fee=23).tx_hash()
    assert _tx(nonce=12, timestamp=3).tx_hash() != _tx(nonce=1, timestamp=23).tx_hash()
    assert _tx(recipient="ab", memo="c").tx_hash() != _tx(recipient="a", memo="bc").tx_hash()
    assert _tx(tx_type="transfer", memo="x").tx_hash() != _tx(tx_type="transferx", memo="").tx_hash()


def test_changing_amount_after_signing_invalidates_signature():
    bc = _chain()
    w = Wallet("w")
    _mine(bc, w.address, 2)
    tx = w.create_tx(bc, Wallet("x").address, 1.23456789, fee=0.00015)
    assert bc.validate_tx(tx)[0]
    # relay "moves" value between fields (old format: identical hash)
    tx.amount, tx.fee = int(str(tx.amount) + str(tx.fee)[:1]), int(str(tx.fee)[1:] or 0)
    assert not bc.validate_tx(tx)[0]


def test_tx_hash_known_vectors_match_js_spec():
    """docs/TX_HASH_SPEC.md: the wallet (JS) must reproduce these byte for byte."""
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "docs", "tx_hash_vectors.json")) as f:
        vectors = json.load(f)["vectors"]
    assert vectors
    for v in vectors:
        tx = Transaction(**v["tx"])
        assert tx.signing_payload().decode("utf-8") == v["payload"]
        assert tx.tx_hash() == v["hash"]


# -- C: smaller fixes ------------------------------------------------------------

def test_utxo_change_keys_are_deterministic():
    """Two nodes replaying the same blocks must end with byte-identical UTXO
    state (the change-output key used time.time())."""
    import copy
    bc = _chain()
    w, x = Wallet("w"), Wallet("x")
    _mine(bc, w.address, 3)
    tx = w.create_tx(bc, x.address, 7.0, fee=0.001)
    assert bc.add_transaction(tx)[0]
    _mine(bc, w.address, 1)
    replica = Blockchain(testnet=True)
    for blk in bc.chain[1:]:
        ok, msg = replica.submit_block(copy.deepcopy(blk))
        assert ok, msg
    assert bc.utxo.to_dict() == replica.utxo.to_dict()




def test_registry_rewards_are_exact_8_decimal_numbers():
    """Floor-quantised credits + re-rounded accumulators: no float noise, never
    more than the pool, and every claim converts to artoshi without loss."""
    from decimal import Decimal
    from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo
    reg = ValidatorRegistry()
    for i, (stake, com) in enumerate([(1024.0, 0.2), (1500.37, 0.333), (2048.01, 0.07)]):
        v = ValidatorInfo(address=f"V{i}", stake=stake, nft_ids=[], nft_boost=7 * i,
                          registered_at=0)
        v.commission = com
        reg.validators[f"V{i}"] = v
    reg.staker_balances["V1"]["S1"] = 333.33333333
    reg.staker_balances["V1"]["S2"] = 17.17171717
    paid = 0.0
    for _ in range(500):
        paid += reg.distribute_rewards(12.34567891, 10_000)
    assert paid <= 500 * 12.34567891 * 0.5 + 1e-9               # floor: never over-pays
    values = list(reg.staker_rewards.values()) + [v.total_earned for v in reg.validators.values()]
    for x in values:
        assert round(x, 8) == x                                  # exactly 8 decimals
        assert Decimal(repr(x)) == Decimal(repr(x)).quantize(Decimal("1e-8"))


def test_signed_request_from_before_node_restart_is_refused(monkeypatch):
    """The in-memory replay cache is empty after a restart; a request captured
    earlier must not become valid again."""
    import time
    from artcoin.network import node as N
    w = Wallet("w")
    ts = int(time.time())
    msg = f"validator_claim:{w.address}:{ts}"
    data = {"public_key": w.public_key_hex, "signature": w.sign(msg), "timestamp": ts}
    monkeypatch.setattr(N, "_PROC_START", time.time() + 5)      # "the node restarted after signing"
    ok, err = N._verify_request_signature(data, w.address, msg)
    assert not ok and "started" in err
    monkeypatch.setattr(N, "_PROC_START", time.time() - 60)
    N._SEEN_SIGS.clear()
    ok, err = N._verify_request_signature(data, w.address, msg)
    assert ok, err
    ok, err = N._verify_request_signature(data, w.address, msg)  # in-process replay
    assert not ok and "Replay" in err
