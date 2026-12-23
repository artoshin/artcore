"""Review of release77: what a block's hash does not cover must not decide whether the block is accepted.

* a copy of an honest block with another transaction list (no proof of work needed) got the honest block's hash blacklisted
  when its branch was tried: the node stayed on its own fork for good;
* the size limit counted display data every node adds itself: a block of exactly MAX_BLOCK_BYTES could not be synced any more;
* index 4.0 / nonce "x" / null: accepted by Python (index: half-applied), refused by Rust;
* a rescue signature made twice for the SAME message revealed two sets of one-time values.
Every case runs on the Python chain and, when the module is installed, on the Rust one."""
import copy
import json
import time

import pytest

from artcoin.core import constants as C, rescue
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, Transaction, merkle_root
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.state_hash import state_hash
from artcoin.validator.guard import AttestGuard
from artcoin.wallet.wallet import Wallet

try:
    import artcoin_core as rc
except ImportError:
    rc = None


@pytest.fixture(autouse=True)
def _regtest():
    RegtestConfig.apply()


def rt(b):
    return Block.from_dict(json.loads(json.dumps(b.to_dict())))


class Rust:
    """The Rust fork-choice chain behind the two calls the tests use."""

    def __init__(self):
        from artcoin.core.consensus_params import consensus_params
        self.fc = rc.ForkChain({k: int(v) for k, v in consensus_params().items()}, True)

    def submit_block(self, b):
        txs = [(t.sender, t.recipient, t.amount, t.fee, t.nonce, t.timestamp, t.tx_type, t.memo, t.signature, t.public_key,
                t.chain_id) for t in b.transactions]
        kind = self.fc.submit_block((b.index, b.previous_hash, b.timestamp, b.nonce, b.miner, b.difficulty, b.merkle_root,
                                     b.hash, txs), len(json.dumps(b.to_dict())), int(time.time()))
        return kind in ("extended", "reorg"), kind

    height = property(lambda self: self.fc.height())
    tip = property(lambda self: self.fc.tip_hash())


class Python(Blockchain):
    def __init__(self):
        super().__init__(testnet=True)

    tip = property(lambda self: self.last_block.hash)


NODES = [Python, pytest.param(Rust, marks=pytest.mark.skipif(rc is None, reason="artcoin_core not installed"))]


def _race(node_cls, n_tx=0):
    """(network, victim, the network's block 4): both share blocks 1-3, the victim is on its own block 4."""
    net, victim, a, v = Python(), node_cls(), Wallet("a"), Wallet("v")
    side = Python()
    for _ in range(3):
        b = mine_instant(net, a.address)
        for c in (net, victim, side):
            assert c.submit_block(rt(b))[0]
    assert victim.submit_block(mine_instant(side, v.address))[0]
    for _ in range(n_tx):
        assert net.add_transaction(a.create_tx(net, v.address, 1.0, fee=0.001))[0]
    b4 = mine_instant(net, a.address)
    assert net.submit_block(rt(b4))[0]
    return net, victim, b4, a


def _other_body(b):
    b.transactions = [copy.deepcopy(b.transactions[0])]
    b.transactions[0].amount += 1


def _no_transactions(b):
    b.transactions = b.transactions[:1]


def _repeat_last(b):                       # 3 transactions: repeating the last one keeps the merkle root (CVE-2012-2459)
    b.transactions = b.transactions + [copy.deepcopy(b.transactions[-1])]


def _longer_signature(b):                  # bytes.fromhex skips spaces: still valid, but the minimum fee grows with the length
    b.transactions[1].signature = b.transactions[1].signature[:2] + " " * 60_000 + b.transactions[1].signature[2:]


@pytest.mark.parametrize("node", NODES)
@pytest.mark.parametrize("mutate", [_other_body, _no_transactions, _repeat_last, _longer_signature])
def test_a_mutated_copy_cannot_shadow_or_blacklist_the_real_block(node, mutate):
    net, victim, b4, a = _race(node, n_tx=2)
    evil = rt(b4)
    mutate(evil)
    assert evil.hash == evil.compute_hash() == b4.hash            # the attacker did no work
    assert not victim.submit_block(evil)[0]
    victim.submit_block(rt(b4))                                    # the honest copy
    for _ in range(3):
        b = mine_instant(net, a.address)
        assert net.submit_block(rt(b))[0]
        victim.submit_block(rt(b))
    assert (victim.height, victim.tip) == (net.height, net.last_block.hash)


def _coinbase_junk(field):
    def f(b):
        setattr(b.transactions[0], field, "ab" * 50_000)
    f.__name__ = "coinbase_" + field
    return f


def _spaced(field, junk):
    def f(b):
        t = b.transactions[1]
        setattr(t, field, junk(getattr(t, field)))
    f.__name__ = "tx_" + field
    return f


@pytest.mark.parametrize("node", NODES)
@pytest.mark.parametrize("mutate", [_coinbase_junk("signature"), _coinbase_junk("public_key"), _spaced("signature", lambda s: s + " " * 200),
                                    _spaced("public_key", lambda s: s[:2] + "\n" + s[2:]), _spaced("signature", str.upper),
                                    _spaced("public_key", str.upper)])
@pytest.mark.parametrize("extends", [True, False])
def test_nobody_can_add_junk_to_a_copy_of_a_real_block(node, mutate, extends):
    """The fields no hash covers have one spelling: the copy is refused, on the tip and as a competing block, the real one is not."""
    net, victim, b4, a = _race(node, n_tx=2)
    if extends:
        victim = node()
        for b in net.chain[1:4]:
            assert victim.submit_block(rt(b))[0]
    evil = rt(b4)
    mutate(evil)
    assert evil.hash == evil.compute_hash() == b4.hash
    assert not victim.submit_block(evil)[0]
    r = victim.submit_block(rt(b4))
    assert r[0] is extends
    b = mine_instant(net, a.address)
    assert net.submit_block(rt(b))[0]
    victim.submit_block(rt(b))
    assert (victim.height, victim.tip) == (net.height, net.last_block.hash)


@pytest.mark.parametrize("node", NODES)
def test_the_size_limit_does_not_depend_on_display_data(node):
    net, w = Python(), Wallet("m")
    b = mine_instant(net, w.address)

    def seal(memo):
        b.transactions[0].memo = memo
        b.merkle_root = merkle_root([t.tx_hash() for t in b.transactions])
        b.hash = b.compute_hash()
        return b.consensus_size()
    n = C.MAX_BLOCK_BYTES - seal("")
    assert seal("x" * (n + 1)) == C.MAX_BLOCK_BYTES + 1 and not node().submit_block(rt(b))[0]
    assert seal("x" * n) == C.MAX_BLOCK_BYTES and net.submit_block(rt(b))[0]
    served = net.chain[1]                                          # now with art_score and nft
    assert len(json.dumps(served.to_dict())) > C.MAX_BLOCK_BYTES
    assert node().submit_block(rt(served))[0]


@pytest.mark.parametrize("field,value", [("index", 1.0), ("index", True), ("nonce", "x"), ("nonce", 1.5), ("nonce", None),
                                         ("nonce", 10 ** 60), ("timestamp", "5"), ("difficulty", 0.0)])
def test_header_integers_are_integers(field, value):
    bc, w = Python(), Wallet("m")
    before = state_hash(bc)
    b = mine_instant(bc, w.address)
    setattr(b, field, value)
    b.hash = b.compute_hash()
    ok, msg = bc.submit_block(b)
    assert not ok and "integer" in msg and state_hash(bc) == before and bc.height == 0
    with pytest.raises(ValueError):
        rt(b)


@pytest.mark.parametrize("field,value", [("amount", 5.0), ("amount", "5"), ("fee", None), ("nonce", True), ("timestamp", 2 ** 127)])
def test_transaction_integers_are_integers(field, value):
    d = Wallet("a").create_attestation("x" * 16, 1, "0" * 64).to_dict()
    assert Transaction.from_dict(d)
    with pytest.raises(ValueError):
        Transaction.from_dict({**d, field: value})


def test_an_error_while_a_block_is_applied_restores_the_state(monkeypatch):
    bc, w = Python(), Wallet("m")
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    before = (bc.height, state_hash(bc))
    monkeypatch.setattr(bc.fee_market, "update", lambda *_: (_ for _ in ()).throw(TypeError("boom")))
    ok, msg = bc.submit_block(mine_instant(bc, w.address))
    assert not ok and "state restored" in msg and (bc.height, state_hash(bc)) == before
    assert bc.submit_block(mine_instant(bc, w.address))[0] and bc.height == 4


def test_peers_get_the_validated_block_not_the_senders_text():
    from test_p2p_protocol import P2PNetwork
    net = P2PNetwork("127.0.0.1", 0, [Python()], testnet=True)
    sent = []
    net.broadcast_except = lambda cmd, payload, peer: sent.append((cmd, payload))
    b = mine_instant(net.chain_ref[0], Wallet("m").address)
    peer = type("P", (), {"addr": ("127.0.0.1", 1), "misbehavior_score": 0, "sync_until": None, "height": 0})()
    net._on_block(peer, {"block": {**b.to_dict(), "junk": "y" * 1000}, "more": 1})
    assert sent and set(sent[0][1]) == {"block"} and "junk" not in sent[0][1]["block"]


def test_a_rescue_signature_of_the_same_message_is_always_the_same():
    m = rescue.master_secret(bytes(range(32)))
    a, b = rescue.sign(m, b"move everything to ART2..."), rescue.sign(m, b"move everything to ART2...")
    assert a == b and rescue.verify(rescue.public_key(m), b"move everything to ART2...", a)
    assert rescue.sign(m, b"other") != a


def test_the_guard_remembers_void_promises_after_a_restart(tmp_path):
    p = str(tmp_path / "g.json")
    g = AttestGuard(p)
    assert g.record_ilock("V", "S", 1, "a" * 64, 10)
    g.mark_void("V", "S", 1)
    g2 = AttestGuard(p)
    assert g2.locked_by("V") == {} and not g2.record_ilock("V", "S", 1, "b" * 64, 11)
