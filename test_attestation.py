"""Validator nodes: attestation-based validator rewards (docs/12-validator-nodes.md).

A validator earns its share of block N's validator pool only if its signed
attestation of block N is included in one of the next ATTEST_WINDOW blocks.
"""
import sys, os, builtins
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Transaction, merkle_root
from artcoin.core.regtest import RegtestConfig, mine_instant, mine_attested, attest_tip
from artcoin.core.units import artoshi_to_art
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest, run_attest_loop
from artcoin.validator.registry import ValidatorRegistry, ValidatorInfo
from artcoin.wallet.wallet import Wallet
import artcoin.validator.standalone as S
import test_validator_lifecycle as T


def _active():
    bc, w = T._chain_at_validator_phase()
    T._register_validator(bc, w)
    for _ in range(100):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert bc.registry.get_active(bc.height)
    return bc, w


def _credited(reg):
    return sum(reg.staker_rewards.values()) + sum(v.total_earned for v in reg.validators.values())


def _block_with(bc, miner, extra, coinbase=None):
    cand = bc.create_candidate(miner)
    if coinbase is not None:
        cand.transactions[0].amount = coinbase
    cand.transactions = cand.transactions + list(extra)
    cand.merkle_root = merkle_root([t.tx_hash() for t in cand.transactions])
    cand.timestamp = max(cand.timestamp, bc.last_block.timestamp + 1)
    cand.hash = cand.compute_hash()
    return cand


# -- NFT boost counts ONCE --------------------------------------------------------

def test_nft_boost_is_applied_once_not_squared():
    reg = ValidatorRegistry()
    a = ValidatorInfo(address="A", stake=1024.0, registered_at=0, nft_boost=0, ema_bond=1024.0)
    b = ValidatorInfo(address="B", stake=1024.0, registered_at=0, nft_boost=100, ema_bond=1024.0)  # x2 boost
    reg.validators.update({"A": a, "B": b})
    for _ in range(50):                      # let the EMA move
        reg.yuma_check("h", 0.5, 10_000)
    assert b.emission_weight() / a.emission_weight() == pytest.approx(2.0, rel=1e-9)
    reg.staker_balances["A"]["S"] = 0.0
    reg.stake("S", "B", 100.0, 10_000, lambda _a: 1e9)
    assert b.ema_bond < a.ema_bond * 1.2     # stake moved the bond by raw stake only


# -- Attestations are real, signed, checked --------------------------------------

def test_attestation_is_included_and_pays_after_the_window():
    bc, w = _active()
    for _ in range(C.ATTEST_WINDOW + 1):
        assert bc.submit_block(mine_attested(bc, w.address, w))[0]
    last = bc.last_block
    atts = [t for t in last.transactions if t.tx_type == "attestation"]
    assert len(atts) >= 1 and atts[0].sender == w.address
    assert atts[0].amount == 0 and atts[0].fee == 0


def test_forged_attestation_is_rejected():
    bc, w = _active()
    attacker = Wallet("attacker")
    tip = bc.last_block
    # signed by the attacker but claiming to be the validator
    tx = attacker.create_attestation(bc.chain_id, tip.index, tip.hash)
    tx.sender = w.address
    assert not bc.add_attestation(tx)[0]
    # right key, tampered block hash
    tx2 = w.create_attestation(bc.chain_id, tip.index, "00" * 32)
    assert not bc.add_attestation(tx2)[0]
    # signed for a different chain
    tx3 = w.create_attestation("otherchain", tip.index, tip.hash)
    assert not bc.add_attestation(tx3)[0]


def test_non_validator_cannot_attest():
    bc, w = _active()
    nobody = Wallet("nobody")
    tip = bc.last_block
    ok, msg = bc.add_attestation(nobody.create_attestation(bc.chain_id, tip.index, tip.hash))
    assert not ok and "not active" in msg
    # ... and a block that carries such an attestation is refused as a whole
    blk = _block_with(bc, w.address, [nobody.create_attestation(bc.chain_id, tip.index, tip.hash)])
    ok, msg = bc.submit_block(blk)
    assert not ok and "ttestation" in msg


def test_attestation_must_be_zero_value_and_unique():
    bc, w = _active()
    tip = bc.last_block
    tx = w.create_attestation(bc.chain_id, tip.index, tip.hash)
    assert bc.add_attestation(tx)[0]
    blk = _block_with(bc, w.address, [])
    assert bc.submit_block(blk)[0]
    # the same attestation again is a duplicate (already in the chain)
    assert not bc.add_attestation(tx)[0]
    # money in an attestation is refused
    tip = bc.last_block
    rich = Transaction(sender=w.address, recipient="0" * 64, amount=5, fee=0, nonce=tip.index,
                       timestamp=0, tx_type="attestation", memo=tip.hash,
                       public_key=w.public_key_hex, chain_id=bc.chain_id)
    rich.signature = w.sign(rich.tx_hash())
    assert not bc.add_attestation(rich)[0]


def test_attestation_cannot_come_through_the_public_tx_endpoint():
    bc, w = _active()
    tip = bc.last_block
    tx = w.create_attestation(bc.chain_id, tip.index, tip.hash)
    ok, msg = bc.add_transaction(tx)
    assert not ok


# -- The miner cannot take the validators' share ---------------------------------

def test_miner_cannot_keep_the_validator_share():
    bc, w = _active()
    assert bc.validator_pool_applies()
    full = bc.block_reward(len(bc.chain))
    ok, msg = bc.submit_block(_block_with(bc, w.address, [], coinbase=full))
    assert not ok and "Inflation" in msg
    # its own share is fine
    assert bc.submit_block(_block_with(bc, w.address, [], coinbase=full // 2))[0]


def test_without_validators_the_miner_gets_the_whole_reward():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        blk = mine_instant(bc, m.address)
        assert blk.transactions[0].amount == bc.block_reward(blk.index)
        assert bc.submit_block(blk)[0]


# -- Offline validators earn nothing, nothing extra is minted ----------------------

def test_offline_validator_earns_nothing():
    bc, w = _active()
    before = _credited(bc.registry)
    for _ in range(C.ATTEST_WINDOW + 5):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert _credited(bc.registry) == before


def test_two_validators_only_the_online_one_is_paid():
    bc, w1 = _active()
    w2 = Wallet("v2")
    # fund and register a second validator
    tx = w1.create_tx(bc, w2.address, 500.0, fee=0.001)
    assert bc.add_transaction(tx)[0]
    assert bc.submit_block(mine_attested(bc, w1.address, w1))[0]
    T._register_validator(bc, w2)
    for _ in range(100):
        assert bc.submit_block(mine_attested(bc, w1.address, w1))[0]
    assert len(bc.registry.get_active(bc.height)) == 2
    e1 = bc.registry.validators[w1.address].total_earned + bc.registry.staker_rewards.get(w1.address, 0)
    e2 = bc.registry.validators[w2.address].total_earned + bc.registry.staker_rewards.get(w2.address, 0)
    for _ in range(12):                               # w2 stays offline, w1 attests
        assert bc.submit_block(mine_attested(bc, w1.address, w1))[0]
    g1 = bc.registry.validators[w1.address].total_earned + bc.registry.staker_rewards.get(w1.address, 0) - e1
    g2 = bc.registry.validators[w2.address].total_earned + bc.registry.staker_rewards.get(w2.address, 0) - e2
    assert g1 > 0 and g2 == 0
    # the offline validator's share is NOT given to the online one (12 blocks * 25 ART would be 300)
    assert g1 < 12 * 25.0 - 1e-6


# -- REST + thin validator-node client ----------------------------------------------

@pytest.fixture
def rest(monkeypatch, tmp_path):
    bc, w = _active()
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), {"active": False}, testnet=True)
    app.config["TESTING"] = True
    client = app.test_client()

    def api(node, path, method="GET", data=None, timeout=10):
        r = client.get(path) if method == "GET" else client.post(path, json=data)
        return r.get_json() or {}
    monkeypatch.setattr(S, "api", api)
    f = str(tmp_path / "v.json"); w.save(f)
    return bc, w, f, client


def test_standalone_attestation_has_the_same_hash_as_the_wallet_one(rest):
    bc, w, f, _ = rest
    tip = bc.last_block
    mine = S.make_attestation(S.load_wallet(f), bc.chain_id, tip.index, tip.hash)
    theirs = w.create_attestation(bc.chain_id, tip.index, tip.hash)
    assert mine["signature"] and mine["memo"] == theirs.memo
    assert S.attestation_hash(w.address, tip.index, tip.hash, bc.chain_id) == theirs.tx_hash()
    assert bc.add_attestation(Transaction.from_dict(mine))[0]      # the node accepts the thin client's signature


def test_validator_node_client_round_trip(rest, capsys):
    bc, w, f, client = rest
    S.cmd_attest("n", f, once=True)
    assert "attested block" in capsys.readouterr().out
    assert bc.attestation_pool                                       # waiting for the next block
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert any(t.tx_type == "attestation" for t in bc.last_block.transactions)
    r = client.get(f"/attest/todo/{w.address}").get_json()
    assert r["ok"] and r["chain_id"] == bc.chain_id
    assert all(item["height"] >= bc.last_block.index - C.ATTEST_WINDOW for item in r["todo"])
    assert client.get("/attest/todo/nonsense").status_code == 400
    assert client.post("/attest", json={"x": 1}).status_code == 400


def test_attest_loop_runs_one_round(monkeypatch):
    bc, w = _active()
    import artcoin.network.node as N
    state = {"active": True}
    monkeypatch.setattr(N.time, "sleep", lambda s: state.update(active=False))
    run_attest_loop([bc], [w], state)
    assert bc.attestation_pool


# -- Persistence: the reward pipeline survives a restart -----------------------------

def test_epoch_state_survives_restart(tmp_path):
    RegtestConfig.apply()
    db = str(tmp_path / "chain.db")
    bc = Blockchain(testnet=True, db_path=db)
    w = Wallet("v")
    for _ in range(6):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    T._register_validator(bc, w)
    for _ in range(100):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    for _ in range(4):
        assert bc.submit_block(mine_attested(bc, w.address, w))[0]
    epochs = {k: dict(v) for k, v in bc.registry.epochs.items()}
    assert epochs
    bc.flush_state(); bc.close()

    re = Blockchain.open_db(db, testnet=True)
    assert re.registry.epochs == epochs
    assert re.attest_book == bc.attest_book
    # keep mining on the reopened node: it settles the epoch like an uninterrupted one would
    for _ in range(2 * C.EPOCH_BLOCKS):
        assert re.submit_block(mine_attested(re, w.address, w))[0]
    assert re.registry.staker_rewards[w.address] > 0
    re.close()
