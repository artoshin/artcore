"""state_hash: the digest the Rust core must reproduce after every block."""
import copy
import os
import re
import tempfile

import pytest

from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block
from artcoin.core.regtest import RegtestConfig, mine_instant, do_action
from artcoin.core.state_hash import state_hash, state_view, canonical_json
from artcoin.core.nft import ArtNFT
from artcoin.wallet.wallet import Wallet


def _chain(n=8):
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w = Wallet("sh-miner")
    for _ in range(n):
        ok, msg = bc.submit_block(mine_instant(bc, w.address))
        assert ok, msg
    return bc, w


def _inject_nfts(bc, w, n, tag):
    ids = []
    for i in range(n):
        nft = ArtNFT.create(f"{tag}{w.address}{i}" * 3, i, w.address, 0.5, 0,
                            "Common", 5, timestamp=0)
        bc.nfts[nft.nft_id] = nft
        ids.append(nft.nft_id)
    return ids


def _replay(src: Blockchain) -> Blockchain:
    dst = Blockchain(testnet=True)
    for blk in src.chain[1:]:
        ok, msg = dst.submit_block(Block.from_dict(copy.deepcopy(blk.to_dict())))
        assert ok, msg
    return dst


def test_format():
    bc, _ = _chain(2)
    h = state_hash(bc)
    assert re.fullmatch(r"[0-9a-f]{64}", h)


def test_changes_with_every_block():
    bc, w = _chain(3)
    seen = {state_hash(bc)}
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
        h = state_hash(bc)
        assert h not in seen
        seen.add(h)


def test_independent_replay_gives_identical_hash():
    bc, _ = _chain(10)
    other = _replay(bc)
    assert state_hash(other) == state_hash(bc)
    assert state_view(other) == state_view(bc)


def test_replay_with_validator_state_matches():
    bc, w = _chain(6)
    burn = _inject_nfts(bc, w, 10, "b")
    lock = _inject_nfts(bc, w, 10, "l")
    ok, msg = do_action(bc, w.address, w.validator_register_tx(bc, burn, lock, name="acme"))
    assert ok, msg
    assert state_view(bc)["registry"]["validators"][w.address]["name"] == "acme"
    h = state_hash(bc)
    # state_hash must not depend on dict insertion order
    bc.registry.validators = dict(reversed(list(bc.registry.validators.items())))
    bc.nfts = dict(reversed(list(bc.nfts.items())))
    assert state_hash(bc) == h


def test_snapshot_roundtrip_keeps_hash():
    bc, w = _chain(9)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "chain.db")
        bc.attach_store(path)
        bc.flush_state()
        h = state_hash(bc)
        bc.close()
        again = Blockchain.open_db(path, testnet=True)
        try:
            assert state_hash(again) == h
        finally:
            again.close()


def test_state_hash_detects_one_artoshi_difference():
    bc, w = _chain(4)
    h = state_hash(bc)
    key = next(k for k, u in bc.utxo._utxos.items() if not u.spent)
    bc.utxo._utxos[key].amount += 1
    assert state_hash(bc) != h


def test_state_view_has_no_floats():
    bc, w = _chain(7)
    burn = _inject_nfts(bc, w, 10, "b")
    lock = _inject_nfts(bc, w, 10, "l")
    assert do_action(bc, w.address, w.validator_register_tx(bc, burn, lock))[0]

    def walk(x):
        if isinstance(x, float):
            raise AssertionError("float in state view")
        if isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
    walk(state_view(bc))
    canonical_json(state_view(bc))       # allow_nan=False -> would raise on NaN/inf


def test_governance_state_is_hashed_as_integers_and_text():
    """ the governance view (proposals, feature switches, cooldowns) is integer / text only and part of the state hash."""
    bc, w = _chain(3)
    h0 = state_hash(bc)
    v = bc.governance.view()
    assert v["features"] == {"shield": {"active": False, "paused": False}, "spool": {"active": False, "paused": False}}
    canonical_json(v)
    bc.governance.features["shield"]["active"] = True
    assert state_hash(bc) != h0
    bc.governance.cooldown["spool:activate"] = 7
    h1 = state_hash(bc)
    bc.governance.cooldown["spool:activate"] = 8
    assert state_hash(bc) != h1
