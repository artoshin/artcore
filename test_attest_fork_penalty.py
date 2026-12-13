"""A peer is not penalized for an attestation of a block on another branch (a short fork), only for a forged one."""
from types import SimpleNamespace

from artcoin.network import p2p
from artcoin.network.p2p import _forged_attestation


def test_fork_disagreements_are_not_forgeries():
    for msg in ("Attestation does not match the block at that height", "Attestation from a validator that was not active",
                "Attestation for block 15648 is outside the window", "Duplicate attestation", "Chain ID mismatch"):
        assert not _forged_attestation(msg), msg


def test_forgeries_are():
    for msg in ("Bad signature: invalid", "Invalid public key format", "Public key does not match sender address",
                "Signature and public key required"):
        assert _forged_attestation(msg), msg


def test_on_attest_does_not_penalize_a_fork(monkeypatch):
    hits = []
    node = SimpleNamespace(chain_ref=[SimpleNamespace(add_attestation=lambda tx: (False, "Attestation does not match the block at that height"))],
                           _penalize=lambda peer, pts, why: hits.append(why), broadcast_except=lambda *a: None)
    monkeypatch.setattr("artcoin.core.models.Transaction.from_dict", staticmethod(lambda d: object()))
    for _ in range(10):
        p2p.P2PNetwork._on_attest(node, object(), {"tx": {}})
    assert hits == []
    node.chain_ref[0].add_attestation = lambda tx: (False, "Bad signature: x")
    p2p.P2PNetwork._on_attest(node, object(), {"tx": {}})
    assert len(hits) == 1
