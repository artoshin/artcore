"""Consensus state must be a PURE FUNCTION OF THE CHAIN.

Regression for the reported split: one node transferred an NFT, mined a block
containing `nft_transfer`, and the other node rejected it ("not issued by this
node") -- the two nodes then diverged for good (heights 5 vs 3). NFT ownership
and the validator registry used to be local state changed by REST routes.

Now every state change is a transaction signed by its owner and applied by the
block state transition. These tests run TWO (and three) independent Blockchain
objects that only exchange blocks and prove they always agree.
"""
import sys, os, json, hashlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, Transaction, merkle_root
from artcoin.core.regtest import RegtestConfig, mine_instant, mine_attested
from artcoin.core.units import art_to_artoshi
from artcoin.wallet.wallet import Wallet


def digest(bc) -> str:
    """Hash of EVERYTHING that is consensus state."""
    snap = bc._state_snapshot_dict()
    snap.pop("mining_pool", None)            # local, not consensus
    snap.pop("prune_blocks", None)
    snap["account_nonces"] = {k: v for k, v in snap["account_nonces"].items() if v}   # a read made a 0 entry
    snap["tip"] = bc.last_block.hash
    return hashlib.sha256(json.dumps(snap, sort_keys=True, default=str).encode()).hexdigest()


def relay(src, dst, blk=None):
    """What the network does: hand the block over as JSON."""
    blk = blk or src.last_block
    return dst.submit_block(Block.from_dict(json.loads(json.dumps(blk.to_dict()))))


def mine_on(bc, peers, miner, *attesters):
    """`bc` mines a block (after its validators attested) and relays it to peers."""
    blk = mine_attested(bc, miner.address, *attesters)
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    for p in peers:
        ok, msg = relay(bc, p, blk)
        assert ok, f"peer rejected a valid block: {msg}"
    return blk


def pair():
    RegtestConfig.apply()
    return Blockchain(testnet=True), Blockchain(testnet=True)


def tx_to_all(tx, *nodes):
    for n in nodes:
        ok, msg = n.add_transaction(tx)
        assert ok, msg


# -- the reported bug -------------------------------------------------------------

def test_nft_transfer_mined_by_one_node_is_accepted_by_the_other():
    a, b = pair()
    m, buyer = Wallet("miner"), Wallet("buyer")
    for _ in range(3):
        mine_on(a, [b], m)
    nft_id = next(i for i, n in a.nfts.items() if n.owner == m.address)
    tx = m.nft_transfer_tx(a, buyer.address, nft_id)
    assert a.add_transaction(tx)[0]                     # only A has seen the tx...
    blk = mine_on(a, [b], m)                            # ...but B accepts A's block
    assert any(t.tx_type == "nft_transfer" for t in blk.transactions)
    assert a.height == b.height == 4
    assert a.nfts[nft_id].owner == b.nfts[nft_id].owner == buyer.address
    assert digest(a) == digest(b)
    # and the chain keeps going in lock-step afterwards (it used to say "Orphan block")
    mine_on(a, [b], m)
    mine_on(b, [a], m)
    assert a.height == b.height == 6 and digest(a) == digest(b)


def test_a_stolen_nft_transfer_is_rejected_by_every_node():
    a, b = pair()
    m, thief, victim = Wallet("m"), Wallet("thief"), Wallet("victim")
    for _ in range(3):
        mine_on(a, [b], m)
    nft_id = next(iter(a.nfts))
    ok, msg = a.add_transaction(thief.nft_transfer_tx(a, thief.address, nft_id))
    assert not ok                                        # not the owner / no funds
    # a miner that includes it anyway produces a block nobody accepts
    bad = thief.nft_transfer_tx(a, thief.address, nft_id)
    cand = a.create_candidate(m.address)
    cand.transactions.append(bad)
    cand.merkle_root = merkle_root([t.tx_hash() for t in cand.transactions])
    cand.hash = cand.compute_hash()
    assert not a.submit_block(cand)[0] and not b.submit_block(cand)[0]
    assert digest(a) == digest(b)


# -- every action converges ------------------------------------------------------------

def test_full_validator_lifecycle_converges_on_two_nodes():
    a, b = pair()
    m, v, d = Wallet("miner"), Wallet("validator"), Wallet("delegator")
    # v mines enough to own 20 real NFTs and the stake; node A and B only exchange blocks
    for _ in range(22):
        mine_on(a, [b], v)
    assert len([n for n in a.nfts.values() if n.owner == v.address]) >= 20
    owned = [i for i, n in a.nfts.items() if n.owner == v.address]
    tx_to_all(v.create_tx(a, d.address, 50.0, fee=0.001), a, b)      # relayed to every mempool
    mine_on(a, [b], m)

    # register (10 burned + 10 locked), delegate, then run a few epochs
    tx = v.validator_register_tx(a, owned[:10], owned[10:20], name="Alpha")
    tx_to_all(tx, a, b)      # relayed to every mempool
    mine_on(a, [b], m)
    assert a.registry.get_info(v.address) and b.registry.get_info(v.address)
    assert digest(a) == digest(b)
    tx_to_all(d.stake_tx(a, v.address, 20.0), a, b)      # relayed to every mempool
    mine_on(a, [b], m)
    for i in range(100 + 2 * C.EPOCH_BLOCKS + 4):
        mine_on(a if i % 2 == 0 else b, [b if i % 2 == 0 else a], m, v)   # BOTH nodes mine
    assert digest(a) == digest(b)
    assert a.registry.staker_rewards[d.address] > 0
    assert b.registry.staker_rewards[d.address] == a.registry.staker_rewards[d.address]

    # claim (mints on both), commission change, governance proposal + vote, exit
    tx_to_all(d.claim_tx(a), a, b)      # relayed to every mempool
    mine_on(a, [b], m, v)
    assert a.get_balance(d.address) == b.get_balance(d.address) > art_to_artoshi(40)
    tx_to_all(v.validator_commission_tx(a, 0.10), a, b)      # relayed to every mempool
    mine_on(b, [a], m, v)
    tx_to_all(v.propose_tx(a, "Raise the roof", "text"), a, b)      # relayed to every mempool
    mine_on(a, [b], m, v)
    pid = next(iter(a.governance.proposals))
    assert pid in b.governance.proposals
    tx_to_all(v.vote_tx(a, pid, "yes"), a, b)      # relayed to every mempool
    mine_on(b, [a], m, v)
    tx_to_all(v.validator_exit_tx(a), a, b)      # relayed to every mempool
    mine_on(a, [b], m)
    assert b.registry.get_info(v.address).exited
    assert all(b.nfts[i].staked_to == "" for i in owned[10:20])
    assert digest(a) == digest(b)


def test_nft_merge_is_deterministic_on_every_node():
    a, b = pair()
    m = Wallet("m")
    for _ in range(40):
        mine_on(a, [b], m)
    from artcoin.core.nft import MERGE_RULES
    commons = [i for i, n in a.nfts.items() if n.owner == m.address and n.rarity == "Common"]
    need = MERGE_RULES["Common"]
    if len(commons) < need:
        pytest.skip("not enough Common NFTs minted in this run")
    fee = C.ARTOSHI * 10
    tx = m.nft_merge_tx(a, commons[:need], fee)
    tx_to_all(tx, a)
    mine_on(a, [b], m)
    assert digest(a) == digest(b)
    merged_a = {i for i in a.nfts if i not in commons}
    assert all(i not in a.nfts for i in commons[:need])
    new_ids = [i for i, n in a.nfts.items() if n.rarity == "Uncommon" and n.parent_nft_ids]
    assert new_ids and all(i in b.nfts and b.nfts[i].to_dict() == a.nfts[i].to_dict() for i in new_ids)


def test_late_node_syncs_the_whole_history_and_agrees():
    """The old code refused every reorg once a validator existed. A node that
    joins later replays the chain from genesis and ends up in the same state."""
    a, b = pair()
    m, v = Wallet("m"), Wallet("v")
    for _ in range(22):
        mine_on(a, [b], v)
    owned = [i for i, n in a.nfts.items() if n.owner == v.address]
    tx_to_all(v.validator_register_tx(a, owned[:10], owned[10:20]), a)
    mine_on(a, [b], m)
    for _ in range(30):
        mine_on(a, [b], m, v)
    late = Blockchain(testnet=True)
    ok, msg = late.try_replace_chain([x.to_dict() for x in a.chain])
    assert ok, msg
    assert digest(late) == digest(a)


def test_a_fork_with_actions_resolves_to_the_longer_chain():
    a, b = pair()
    m, v = Wallet("m"), Wallet("v")
    for _ in range(3):
        mine_on(a, [b], v)
    nft_id = next(i for i, n in a.nfts.items() if n.owner == v.address)
    x, y = Wallet("x"), Wallet("y")
    # the two nodes mine different blocks at the same height
    tx_to_all(v.nft_transfer_tx(a, x.address, nft_id), a)
    blk_a = mine_attested(a, v.address)
    assert a.submit_block(blk_a)[0]
    tx_to_all(v.nft_transfer_tx(b, y.address, nft_id), b)
    blk_b = mine_attested(b, v.address)
    assert b.submit_block(blk_b)[0]
    assert a.nfts[nft_id].owner == x.address and b.nfts[nft_id].owner == y.address
    # B's side then grows longer; A switches over and its state follows the chain
    for _ in range(2):
        assert b.submit_block(mine_instant(b, m.address))[0]
    ok, msg = a.try_replace_chain([k.to_dict() for k in b.chain])
    assert ok, msg
    assert a.nfts[nft_id].owner == y.address
    assert digest(a) == digest(b)


# -- no more node-issued money / unauthorised state --------------------------------------

def test_legacy_node_issued_types_do_not_exist_anymore():
    a, b = pair()
    m = Wallet("m")
    mine_on(a, [b], m)
    for t in ("nft_transfer_node", "validator_reg", "staker_reward", "unstake_release",
              "nft_merge_fee", "governance_proposal", "validator_reward"):
        tx = Transaction(sender=m.address, recipient="0" * 64, amount=1, fee=1000,
                         nonce=1, tx_type=t, chain_id=a.chain_id,
                         public_key=m.public_key_hex)
        tx.signature = m.sign(tx.tx_hash())
        assert not a.add_transaction(tx)[0]


def test_claim_without_credited_rewards_is_rejected():
    a, b = pair()
    m = Wallet("m")
    for _ in range(3):
        mine_on(a, [b], m)
    ok, msg = a.add_transaction(m.claim_tx(a))
    assert not ok and "nothing" in msg.lower()


# -- unicode safety ----------------------------------------------------------------------

LONE_SURROGATE = "\ud800"


def _tx_with_memo(bc, w, memo):
    tx = Transaction(sender=w.address, recipient=Wallet("r").address, amount=1000, fee=100_000,
                     nonce=bc.account_nonces[w.address] + 1, tx_type="transfer", memo=memo,
                     public_key=w.public_key_hex, chain_id=bc.chain_id)
    tx.signature = "00" * 64
    return tx


def test_lone_surrogate_memo_is_rejected_not_a_crash():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("w")
    for _ in range(2):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    tx = _tx_with_memo(bc, w, "hi " + LONE_SURROGATE)
    ok, msg = bc.add_transaction(tx)                    # used to raise UnicodeEncodeError
    assert not ok and "utf-8" in msg.lower()
    # other text fields, too
    for field in ("sender", "recipient", "tx_type", "chain_id", "public_key", "signature"):
        t = _tx_with_memo(bc, w, "ok")
        setattr(t, field, LONE_SURROGATE)
        ok, msg = bc.add_transaction(t)
        assert not ok, field


def test_block_with_a_surrogate_tx_is_refused_without_an_exception():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("w")
    for _ in range(2):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    cand = bc.create_candidate(w.address)
    evil = _tx_with_memo(bc, w, LONE_SURROGATE)
    cand.transactions.append(evil)                       # hashing it would raise
    cand.merkle_root = "0" * 64
    cand.hash = cand.compute_hash()
    ok, msg = bc.submit_block(cand)                      # must not raise
    assert not ok and "utf-8" in msg.lower()
    # the same thing arriving as JSON (the "\ud800" escape is valid JSON)
    raw = json.dumps({**cand.to_dict()})                 # ensure_ascii escapes it
    blk = Block.from_dict(json.loads(raw))
    ok, msg = bc.submit_block(blk)
    assert not ok
    assert bc.height == 2                                # the node is intact


def test_rest_endpoints_answer_400_not_500_for_surrogates():
    from artcoin.network.node import _build_rest
    from artcoin.miner.miner import ArtMiner
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("w")
    for _ in range(2):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), {"active": False}, testnet=True)
    app.config["TESTING"] = True
    c = app.test_client()
    tx = _tx_with_memo(bc, w, LONE_SURROGATE).to_dict()
    r = c.post("/tx/receive", data=json.dumps(tx), content_type="application/json")
    assert r.status_code in (200, 400) and not r.get_json()["ok"]
    cand = bc.create_candidate(w.address)
    cand.transactions.append(Transaction.from_dict(tx))
    r = c.post("/blocks/receive", data=json.dumps(cand.to_dict()), content_type="application/json")
    assert r.status_code in (200, 400) and not r.get_json()["ok"]
    assert bc.height == 2
