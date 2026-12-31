"""Many validators: their attestations must not make a miner's own block larger than a block may be. The candidate took every
attestation of the pool without looking at the size, so from about 1,400 active validators on each block found would have been
refused by every node, its miner's included, and the chain would have stopped. Here a small block limit stands in for them."""
import pytest

from artcoin.core import constants as C
from artcoin.core.blockchain import ATTEST_TYPE, Blockchain
from artcoin.core.regtest import mine_instant
from artcoin.wallet.wallet import Wallet
from test_chainlock import _attest, _cfg, _mine, _validators  # noqa: F401


def _chain(n, monkeypatch, limit):
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(8):
        _mine(bc, m.address)
    ws = _validators(bc, n=n)
    monkeypatch.setattr(C, "MAX_BLOCK_BYTES", limit)
    return bc, m, ws


def test_the_chain_goes_on_when_the_attestations_do_not_fit(monkeypatch):
    bc, m, ws = _chain(90, monkeypatch, 40_000)                 # 90 x ~0.7 KB = 63 KB of attestations for a 40 KB block
    pay = Wallet("to").address
    seen = []
    for i in range(6):
        _attest(bc, ws, bc.height)
        if i == 0:
            ok, msg = bc.add_transaction(m.create_tx(bc, pay, 1))
            assert ok, msg
        b = mine_instant(bc, m.address)
        ok, msg = bc.submit_block(b)
        assert ok, msg
        att = [t for t in b.transactions if t.tx_type == ATTEST_TYPE]
        assert 20 < len(att) < 60 and b.consensus_size() <= 40_000
        seen.append({t.sender for t in att})
        if i == 0:
            assert any(t.recipient == pay for t in b.transactions), "payments keep a part of the block"
    assert len(set.union(*seen)) == 90, "not always the same validators are left out"


def test_nothing_changes_while_they_fit(monkeypatch):
    bc, m, ws = _chain(20, monkeypatch, 1_000_000)
    _attest(bc, ws, bc.height)
    b = mine_instant(bc, m.address)
    assert [t.sender for t in b.transactions if t.tx_type == ATTEST_TYPE] == sorted(w.address for w in ws)
