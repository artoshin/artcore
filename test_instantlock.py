"""InstantLock (rules v12, docs/31-instant-lock.md): validators holding more than 2/3 of the capped lock weight sign an ilock for
a payment; from then on no other transaction of that sender with that nonce enters the mempool, a block that contains one does
not become the tip (unless its branch carries a ChainLock), and a validator never attests such a block."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.instantlock import sign_ilock, attest_conflict
from artcoin.network.node import run_ilock_loop, _attest_contradicts
from artcoin.validator.guard import AttestGuard
from artcoin.wallet.wallet import Wallet
from test_chainlock import _cfg, _mine, _validators  # noqa: F401  (autouse config fixture)

ART = 10 ** 8


def _funded(n_val=4):
    bc = Blockchain(testnet=True)
    m, alice = Wallet("ilm"), Wallet("alice")
    for _ in range(6):
        _mine(bc, alice.address)
    vs = _validators(bc, n=n_val)
    return bc, m, alice, vs


def _transfer(bc, w, to, nonce, amount=ART, fee=5_000):
    from artcoin.core.models import Transaction
    t = Transaction(sender=w.address, recipient=to, amount=amount, fee=fee, nonce=nonce, timestamp=int(__import__("time").time()),
                    tx_type="transfer", memo="", public_key=w.public_key_hex, chain_id=bc.chain_id)
    t.signature = w.sign(t.tx_hash())
    return t


def _lock(bc, vs, tx):
    for v in vs:
        ok, msg = bc.add_ilock(sign_ilock(v, bc.chain_id, bc.height, tx.sender, tx.nonce, tx.tx_hash()))
        assert ok, msg


def test_lock_needs_two_thirds_and_blocks_a_double_spend_in_the_mempool():
    bc, m, alice, vs = _funded()
    shop, thief = Wallet("shop"), Wallet("thief")
    pay = _transfer(bc, alice, shop.address, 1)
    assert bc.add_transaction(pay)[0]
    _lock(bc, vs[:2], pay)                                # 2 of 4 equal weights = 1/2: not locked
    assert not bc.is_ilocked(pay) and bc.ilock_status(pay.tx_hash())["weight_pct"] == 50.0
    _lock(bc, vs[2:3], pay)                               # 3 of 4 = 3/4 > 2/3
    assert bc.is_ilocked(pay) and bc.ilock_status(pay.tx_hash())["locked"]
    # the same nonce to someone else, even with a 10x fee (replace-by-fee), is refused
    steal = _transfer(bc, alice, thief.address, 1, fee=20_000)
    ok, msg = bc.add_transaction(steal)
    assert not ok and "InstantLock" in msg
    # mined: the ilocks are kept for MAX_REORG_DEPTH blocks (a late ilock for another transaction may still be needed as
    # a validator's proof, rules v13), then forgotten
    _mine(bc, m.address)
    assert pay.tx_hash() in {t.tx_hash() for t in bc.chain[-1].transactions}
    assert (alice.address, pay.nonce) in bc.ilocks.by_key
    bc.ilocks.prune(lambda a: 10 ** 9, bc.height + C.MAX_REORG_DEPTH + 1)
    assert not bc.ilocks.by_key


def test_no_locks_without_enough_validators_or_before_activation(monkeypatch):
    bc, m, alice, vs = _funded(n_val=2)                   # below CHAINLOCK_MIN_VALIDATORS (3 in these tests)
    pay = _transfer(bc, alice, Wallet("s").address, 1)
    bc.add_transaction(pay)
    ok, msg = bc.add_ilock(sign_ilock(vs[0], bc.chain_id, bc.height, alice.address, 1, pay.tx_hash()))
    assert not ok and "not active" in msg
    bc2, _, alice2, vs2 = _funded()
    monkeypatch.setattr(C, "ILOCK_ACTIVATION_HEIGHT", 10_000)
    ok, msg = bc2.add_ilock(sign_ilock(vs2[0], bc2.chain_id, bc2.height, alice2.address, 1, "a" * 64))
    assert not ok and "not active" in msg


def test_forged_or_foreign_ilocks_are_refused():
    bc, m, alice, vs = _funded()
    stranger = Wallet("stranger")
    pay = _transfer(bc, alice, Wallet("s").address, 1)
    bc.add_transaction(pay)
    ok, msg = bc.add_ilock(sign_ilock(stranger, bc.chain_id, bc.height, alice.address, 1, pay.tx_hash()))
    assert not ok and "lock set" in msg
    good = sign_ilock(vs[0], bc.chain_id, bc.height, alice.address, 1, pay.tx_hash())
    bad = dict(good, tx="b" * 64)                         # signature no longer covers the message
    assert bc.add_ilock(bad) == (False, "Invalid ilock signature")
    assert bc.add_ilock(dict(good, chain_id="other"))[1] == "Chain ID mismatch"
    old = sign_ilock(vs[0], bc.chain_id, bc.height - C.MAX_REORG_DEPTH - 1, alice.address, 1, pay.tx_hash()) \
        if bc.height > C.MAX_REORG_DEPTH else sign_ilock(vs[0], bc.chain_id, bc.height + 5, alice.address, 1, pay.tx_hash())
    assert bc.add_ilock(old) == (False, "ilock height out of range")
    assert bc.add_ilock(good) == (True, "new") and bc.add_ilock(good) == (True, "known")


def test_a_validator_signing_two_transactions_for_one_nonce_is_recorded_as_evidence():
    bc, m, alice, vs = _funded()
    a, b = _transfer(bc, alice, Wallet("x").address, 1), _transfer(bc, alice, Wallet("y").address, 1)
    bc.add_ilock(sign_ilock(vs[0], bc.chain_id, bc.height, alice.address, 1, a.tx_hash()))
    bc.add_ilock(sign_ilock(vs[0], bc.chain_id, bc.height, alice.address, 1, b.tx_hash()))
    ev = bc.ilocks.equivocations[(vs[0].address, alice.address, 1)]
    assert {ev[0]["tx"], ev[1]["tx"]} == {a.tx_hash(), b.tx_hash()}


def test_todo_lists_only_lockable_transactions_in_nonce_order():
    bc, m, alice, vs = _funded()
    p1 = _transfer(bc, alice, Wallet("s").address, 1)
    p2 = _transfer(bc, alice, Wallet("s").address, 2)
    assert bc.add_transaction(p1)[0] and bc.add_transaction(p2)[0]
    todo = bc.ilock_todo(vs[0].address)
    assert [t["nonce"] for t in todo] == [1]               # nonce 2 waits until nonce 1 is locked (D4)
    _lock(bc, vs[:3], p1)
    assert [t["nonce"] for t in bc.ilock_todo(vs[3].address)] == [1, 2]
    assert [t["nonce"] for t in bc.ilock_todo(vs[0].address)] == [2]
    assert bc.ilock_todo(Wallet("nobody").address) == []


def test_a_block_against_a_lock_does_not_become_the_tip():
    bc, m, alice, vs = _funded()
    shop, thief = Wallet("shop"), Wallet("thief")
    pay = _transfer(bc, alice, shop.address, 1)
    bc.add_transaction(pay)
    _lock(bc, vs[:3], pay)
    # a dishonest miner's node, which never saw the lock, mines the double spend
    other = Blockchain(testnet=True)
    for b in bc.chain[1:]:
        assert other.submit_block(b)[0]
    steal = _transfer(other, alice, thief.address, 1, fee=50_000)
    assert other.add_transaction(steal)[0]
    from artcoin.core.regtest import mine_instant
    evil = mine_instant(other, m.address)
    assert steal.tx_hash() in {t.tx_hash() for t in evil.transactions}
    ok, msg = bc.submit_block(evil)
    assert not ok and "InstantLock" in msg and bc.height == evil.index - 1
    # the honest node keeps building with the payment
    _mine(bc, m.address)
    assert pay.tx_hash() in {t.tx_hash() for t in bc.chain[-1].transactions}


def test_validators_never_attest_a_block_against_their_lock(tmp_path):
    bc, m, alice, vs = _funded()
    pay = _transfer(bc, alice, Wallet("shop").address, 1)
    g = AttestGuard(str(tmp_path / "g.json"))
    assert g.record_ilock(vs[0].address, alice.address, 1, pay.tx_hash(), bc.height)
    assert not g.record_ilock(vs[0].address, alice.address, 1, "c" * 64, bc.height)       # one promise per nonce
    assert AttestGuard(str(tmp_path / "g.json")).locked_by(vs[0].address)[(alice.address, 1)]["tx"] == pay.tx_hash()
    promises = g.locked_by(vs[0].address)
    steal = _transfer(bc, alice, Wallet("thief").address, 1)
    bc.add_transaction(steal)                             # this node never saw a lock
    blk = _mine(bc, m.address)
    assert attest_conflict([blk], promises) == (alice.address, 1)
    assert _attest_contradicts(bc, blk.index, blk.hash, promises)
    child = _mine(bc, m.address)                          # descendants are refused too
    assert _attest_contradicts(bc, child.index, child.hash, promises)


def test_the_node_signer_locks_mempool_payments(tmp_path):
    import threading
    import time
    bc, m, alice, vs = _funded()
    pay = _transfer(bc, alice, Wallet("shop").address, 1)
    bc.add_transaction(pay)
    sent, state = [], {"active": True}
    th = threading.Thread(target=run_ilock_loop, args=([bc], vs, state, 0.02),
                          kwargs={"relay": sent.append, "guard": AttestGuard(str(tmp_path / "g.json"))}, daemon=True)
    th.start()
    t0 = time.time()
    while not bc.is_ilocked(pay) and time.time() - t0 < 5:
        time.sleep(0.02)
    state["active"] = False
    th.join(timeout=2)
    assert bc.is_ilocked(pay)
    assert {m_["validator"] for m_ in sent} == {v.address for v in vs}


def test_a_locked_payment_is_mined_first():
    bc, m, alice, vs = _funded()
    bob = Wallet("bob")
    for _ in range(3):
        _mine(bc, bob.address)
    pay = _transfer(bc, alice, Wallet("shop").address, 1, fee=5_000)          # the lowest fee in the mempool
    assert bc.add_transaction(pay)[0]
    rich = [_transfer(bc, bob, Wallet(f"r{i}").address, i + 1, fee=90_000) for i in range(5)]
    for t in rich:
        assert bc.add_transaction(t)[0]
    user = lambda blk: [t.tx_hash() for t in blk.transactions[1:] if t.tx_type == "transfer"]
    assert user(bc.create_candidate(m.address))[0] == rich[0].tx_hash()
    _lock(bc, vs[:3], pay)
    assert user(bc.create_candidate(m.address))[0] == pay.tx_hash()


def test_the_standalone_validator_signs_the_same_bytes_and_shares_the_guard_file(tmp_path):
    from artcoin.core.instantlock import ilock_tx, ilock_signature_ok
    from artcoin.validator import standalone as S
    v = Wallet("sa")
    w = {"address": v.address, "private_key_hex": v.private_key_hex, "public_key_hex": v.public_key_hex}
    txh = "d" * 64
    assert S.ilock_hash(v.address, 7, "ART1abc", 3, txh, "cid") == ilock_tx("cid", v.address, 7, "ART1abc", 3, txh).tx_hash()
    m = S.make_ilock(w, "cid", 7, "ART1abc", 3, txh)
    assert ilock_signature_ok("cid", v.address, m["pk"], 7, "ART1abc", 3, txh, m["sig"])
    # the standalone guard and the node guard read each other's file, attestations and promises alike
    path = str(tmp_path / "g.json")
    signed = S._guard_load(path)
    assert S._guard_record(path, signed, v.address, 5, "e" * 64)
    assert S._guard_record_ilock(path, signed, v.address, "ART1abc", 3, txh, 7)
    assert not S._guard_record_ilock(path, signed, v.address, "ART1abc", 3, "f" * 64, 7)
    g = AttestGuard(path)
    assert not g.record(v.address, 5, "1" * 64) and g.locked_by(v.address)[("ART1abc", 3)]["tx"] == txh
    assert g.record_ilock(v.address, "ART1abc", 4, txh, 8)
    again = S._guard_load(path)
    assert again[v.address][5] == "e" * 64 and "ART1abc:4" in again["_ilocks"][v.address]


# -- slashing evidence (consensus, rules v12) ------------------------------------------------------------------------------
from test_chainlock import _slash_env  # noqa: E402


def test_two_ilocks_for_one_nonce_are_slashed():
    bc, m, rep, ws, bad = _slash_env()
    a = sign_ilock(bad, bc.chain_id, bc.height, "ART1payer", 7, "a" * 64)
    b = sign_ilock(bad, bc.chain_id, bc.height, "ART1payer", 7, "b" * 64)
    ok, msg = bc.add_transaction(rep.ilock_slash_tx(bc, a, b))
    assert ok, msg
    _mine(bc, m.address)
    assert bc.registry.validators[bad.address].slash_count == 1


@pytest.mark.parametrize("case", ["same_tx", "bad_sig", "other_chain", "not_a_validator", "inactive"])
def test_bad_ilock_evidence_is_refused(case, monkeypatch):
    bc, m, rep, ws, bad = _slash_env()
    a = sign_ilock(bad, bc.chain_id, bc.height, "ART1payer", 7, "a" * 64)
    b = sign_ilock(bad, bc.chain_id, bc.height, "ART1payer", 7, "b" * 64)
    want = {"same_tx": "two different transactions", "bad_sig": "signature", "other_chain": "Chain ID",
            "not_a_validator": "not found", "inactive": "not active"}[case]
    if case == "same_tx":
        b = a
    elif case == "bad_sig":
        b = dict(b, sig=sign_ilock(rep, bc.chain_id, bc.height, "ART1payer", 7, "b" * 64)["sig"])
    elif case == "other_chain":
        a, b = (sign_ilock(bad, "ffffffffffffmain", bc.height, "ART1payer", 7, x * 64) for x in "ab")
        tx = rep.ilock_slash_tx(bc, a, b)
        tx.chain_id = "ffffffffffffmain"
    elif case == "not_a_validator":
        a, b = (sign_ilock(rep, bc.chain_id, bc.height, "ART1payer", 7, x * 64) for x in "ab")
    elif case == "inactive":
        monkeypatch.setattr(C, "ILOCK_ACTIVATION_HEIGHT", 10_000)
    if case != "other_chain":
        tx = rep.ilock_slash_tx(bc, a, b)
    from artcoin.core import actions
    import json as _json
    err = actions.slash_evidence_problem(bc, tx.chain_id, _json.loads(tx.memo), bc.height + 1)
    assert err and want.lower() in err.lower(), err


def test_attesting_a_block_against_ones_own_lock_is_slashed_also_for_descendants():
    bc, m, rep, ws, bad = _slash_env()
    payer = Wallet("payer")
    assert bc.add_transaction(m.create_tx(bc, payer.address, 3.0, fee=0.001))[0]
    _mine(bc, m.address)
    honest_pay = _transfer(bc, payer, Wallet("shop").address, 1)
    il = sign_ilock(bad, bc.chain_id, bc.height, payer.address, 1, honest_pay.tx_hash())   # promised to the shop...
    # ...and so did two more of the four validators: the lock formed (3/4 > 2/3), the evidence carries their ilocks
    lock = [sign_ilock(v, bc.chain_id, bc.height, payer.address, 1, honest_pay.tx_hash()) for v in ws[1:3]]
    steal = _transfer(bc, payer, Wallet("thief").address, 1)
    assert bc.add_transaction(steal)[0]                   # ...but this node never saw that lock
    conflict = _mine(bc, m.address)
    child = _mine(bc, m.address)
    for target, ok_ in ((child, True), (conflict, True), (bc.chain[conflict.index - 1], False)):
        att = bad.create_attestation(bc.chain_id, target.index, target.hash)
        tx = rep.ilock_attest_slash_tx(bc, il, att, lock=lock)
        from artcoin.core import actions
        import json as _json
        err = actions.slash_evidence_problem(bc, tx.chain_id, _json.loads(tx.memo), bc.height + 1)
        assert (err is None) == ok_, (target.index, err)
    # an attestation of a block of another branch is not evidence on this chain
    other = bad.create_attestation(bc.chain_id, child.index, "ab" * 32)
    err = actions.slash_evidence_problem(bc, bc.chain_id, _json.loads(rep.ilock_attest_slash_tx(bc, il, other, lock=lock).memo),
                                         bc.height + 1)
    assert err == "The attested block is not in this chain"
    att = bad.create_attestation(bc.chain_id, child.index, child.hash)
    # rules v13: a promise that never became a lock is not evidence -- without the other ilocks, or with too few of them
    for few, want in ((None, "Invalid validator_slash payload"), (lock[:1], "does not show a formed lock"),
                      (lock[:1] * 2, "names a validator twice"),
                      ([dict(lock[0], sig=lock[1]["sig"])], "Invalid lock signature")):
        ev = _json.loads(rep.ilock_attest_slash_tx(bc, il, att, lock=few).memo)
        err = actions.slash_evidence_problem(bc, bc.chain_id, ev, bc.height + 1)
        assert err and want in err, (few, err)
    assert bc.add_transaction(rep.ilock_attest_slash_tx(bc, il, att, lock=lock))[0]
    _mine(bc, m.address)
    assert bc.registry.validators[bad.address].slash_count == 1


# -- network scenario ---------------------------------------------------------------------------------------------------
def test_a_double_spend_after_a_lock_fails_even_with_more_hash_power():
    """Two honest nodes H1, H2 hold the validators' lock on a payment to the shop. An attacker miner A, which never saw the
    lock, mines the same nonce to itself and builds a heavier branch on it. The honest nodes never take that branch; their
    own branch (with the payment) gets a ChainLock, and A, on seeing it, follows the honest branch: the shop is paid."""
    from test_chainlock import _anchor_now, _attested_block
    from test_multinode_convergence import relay
    h1, h2, att = Blockchain(testnet=True), Blockchain(testnet=True), Blockchain(testnet=True)
    m, evil, payer = Wallet("hm"), Wallet("evil"), Wallet("payer2")
    for _ in range(6):
        blk = _mine(h1, payer.address)
        relay(h1, h2, blk)
        relay(h1, att, blk)
    vs = _validators(h1, h2, att, n=4)
    for bc in (h1, h2, att):
        _anchor_now(bc)
    shop = Wallet("shop2")
    pay = _transfer(h1, payer, shop.address, 1)
    for bc in (h1, h2):
        assert bc.add_transaction(pay)[0]
        _lock(bc, vs[:3], pay)                            # the ilocks reached the honest nodes
    steal = _transfer(att, payer, evil.address, 1, fee=500_000)
    assert att.add_transaction(steal)[0]
    for _ in range(C.CHAINLOCK_DEPTH + 6):                # the attacker's private, heavier branch with the double spend
        _mine(att, evil.address)
    assert steal.tx_hash() in {t.tx_hash() for b in att.chain[7:] for t in b.transactions}
    for blk in att.chain[7:]:
        relay(att, h1, blk)
        relay(att, h2, blk)
    for bc in (h1, h2):
        assert bc.height == 6, "an honest node took a branch that contradicts its InstantLock"
    # the honest side keeps mining; validators attest it (they never attest the attacker's blocks)
    for _ in range(C.CHAINLOCK_DEPTH + 2):
        blk = _attested_block(h1, m.address, vs)
        relay(h1, h2, blk)
    assert h1.locked_height > 6 and pay.tx_hash() in {t.tx_hash() for t in h1.chain[7].transactions}
    results = [relay(h1, att, blk) for blk in h1.chain[7:]]
    assert any(ok for ok, _ in results), results
    assert att.last_block.hash == h1.last_block.hash == h2.last_block.hash
    mined = {t.tx_hash() for b in att.chain for t in b.transactions}
    assert pay.tx_hash() in mined and steal.tx_hash() not in mined


def test_ilocks_travel_over_p2p_and_reach_new_peers():
    from artcoin.network.p2p import P2PNetwork
    bc, m, alice, vs = _funded()
    pay = _transfer(bc, alice, Wallet("shop").address, 1)
    bc.add_transaction(pay)
    net = P2PNetwork(host="127.0.0.1", port=0, chain_ref=[bc], testnet=True)

    class Peer:
        handshaked, addr = True, ("10.0.0.1", 1)
        def __init__(self):
            self.sent = []
        def send(self, cmd, payload):
            self.sent.append((cmd, payload))
    a, b = Peer(), Peer()
    net.peers = {"a": a, "b": b}
    msg = sign_ilock(vs[0], bc.chain_id, bc.height, alice.address, 1, pay.tx_hash())
    net._on_ilock(a, {"ilock": msg})
    assert bc.ilock_status(pay.tx_hash())["validators"] == 1
    assert b.sent == [("ilock", {"ilock": msg})] and a.sent == []          # relayed once, not back to the sender
    net._on_ilock(a, {"ilock": msg})
    assert len(b.sent) == 1                                                # a known ilock is not relayed again
    fresh = Peer()
    net._send_ilock_pool(fresh)                                            # a new peer gets what we hold
    assert [c for c, _ in fresh.sent] == ["ilock"]


def test_the_todo_feed_answers_at_once_while_instantlock_is_inactive():
    import time
    from artcoin.network.node import create_node
    bc, m, alice, vs = _funded(n_val=2)                   # below the minimum: not active
    out = create_node([bc], set(), m, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    for lim in list(app.extensions.get("limiter", [])):
        lim.enabled = False
    t0 = time.time()
    r = app.test_client().get(f"/ilock/todo/{vs[0].address}?wait=10").get_json()
    assert r["active"] is False and r["todo"] == [] and time.time() - t0 < 2


def test_a_long_poll_does_not_hold_the_chain_lock():
    """Regression: /ilock/todo waited 10 s holding the request-wide chain lock, and every other request waited behind it."""
    import threading
    import time
    from artcoin.network.node import create_node
    bc, m, alice, vs = _funded()                          # InstantLock active, nothing to lock: the poll waits
    out = create_node([bc], set(), m, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    for lim in list(app.extensions.get("limiter", [])):
        lim.enabled = False
    res = {}
    th = threading.Thread(target=lambda: res.update(r=app.test_client().get(f"/ilock/todo/{vs[0].address}?wait=3").get_json()))
    th.start()
    time.sleep(0.3)
    t0 = time.time()
    assert app.test_client().get("/stats").status_code == 200
    assert time.time() - t0 < 1.0, "a waiting /ilock/todo blocked another request"
    th.join()
    assert res["r"]["active"] is True and res["r"]["todo"] == []


# -- the attest-side conflict check matches the slashing rule exactly (testnet 3, block 25,027) -----------------------------
def test_conflict_check_window_and_user_transactions_only(tmp_path, monkeypatch):
    bc, m, alice, vs = _funded()
    pay = _transfer(bc, alice, Wallet("shop").address, 1)
    promises = {(alice.address, 1): {"tx": pay.tx_hash(), "h": bc.height}}
    steal = _transfer(bc, alice, Wallet("thief").address, 1)
    bc.add_transaction(steal)
    blk = _mine(bc, m.address)
    assert _attest_contradicts(bc, blk.index, blk.hash, promises)
    for _ in range(4):
        _mine(bc, m.address)
    monkeypatch.setattr(C, "MAX_REORG_DEPTH", 3)           # the conflicting block is now deeper than the slashing window
    assert attest_conflict(bc.chain, promises, bc.height) is None
    assert not _attest_contradicts(bc, bc.height, bc.chain[-1].hash, promises)
    assert attest_conflict(bc.chain, promises, blk.index + 2) == (alice.address, 1)
    # an attestation's nonce is a block height: a validator's own promise for that "nonce" is no conflict
    v = vs[0]
    att = v.create_attestation(bc.chain_id, 3, bc.chain[3].hash)
    fake = type("B", (), {"index": bc.height, "transactions": [bc.chain[-1].transactions[0], att]})()
    assert attest_conflict([fake], {(v.address, 3): {"tx": "a" * 64, "h": 0}}, bc.height) is None


def test_standalone_validator_reads_each_block_once_and_resumes_after_the_window(monkeypatch):
    from artcoin.validator import standalone as S
    S._BLK.clear()
    W = "ART1" + "v" * 70
    def tx(sender, nonce, kind="transfer", memo=""):
        return {"sender": sender, "recipient": "ART1" + "r" * 70, "amount": 1, "fee": 1, "nonce": nonce, "timestamp": 1,
                "tx_type": kind, "memo": memo, "chain_id": "c"}
    good, bad = tx("ART1alice", 1), dict(tx("ART1alice", 1), recipient="ART1" + "t" * 70)
    chain = []
    for h in range(0, 400):
        txs = [tx("0" * 64, 0, "coinbase")]
        if h == 100:
            txs.append(bad)                                 # contradicts the promise below
        if h == 50:
            txs.append(tx(W, 60, "attestation", "x" * 64))  # sender:nonce collides with a promise, but is an attestation
        chain.append({"index": h, "hash": f"{h:064x}", "previous_hash": f"{h - 1:064x}" if h else "", "transactions": txs})
    calls = []
    def api(node, path, *a, **k):
        if path.startswith("/ilock/votes/"):
            return {"ok": True, "proof_rule": False}          # (the promise still binds: rules v12, or the other side is small)
        calls.append(path)
        return chain[int(path.rsplit("/", 1)[1])]
    monkeypatch.setattr(S, "api", api)
    monkeypatch.setattr(S, "_REORG", 144)
    signed = {"_ilocks": {W: {"ART1alice:1": {"tx": S.tx_hash_of(good), "h": 90}, f"{W}:60": {"tx": "a" * 64, "h": 40}}}}
    assert S._block_tainted("n", signed, W, 99, chain[99]["hash"]) is None
    assert "contradicts" in S._block_tainted("n", signed, W, 100, chain[100]["hash"])
    assert "contradicts" in S._block_tainted("n", signed, W, 200, chain[200]["hash"])     # descendants too, in the window
    n = len(calls)
    assert "contradicts" in S._block_tainted("n", signed, W, 201, chain[201]["hash"])
    assert len(calls) == n + 1                                                              # only the new block is read
    assert S._block_tainted("n", signed, W, 245, chain[245]["hash"]) is None                # 100 < 245 - 144: may attest again
    monkeypatch.setattr(S, "api", lambda *a, **k: {})
    S._BLK.clear()
    assert "did not answer" in S._block_tainted("n", signed, W, 300, chain[300]["hash"])


# -- a payment whose double spend holds the lock (testnet 4, 25 December: the chain stood still at 8616) ----------------

def test_the_losing_side_of_a_double_spend_does_not_stop_the_miner():
    """Two transactions for one nonce sent to two nodes at once: this node took `mine`, the validators locked `other`.
    `mine` stayed in the mempool, went into every block this node built, and the node refused each of them ("Block
    conflicts with an InstantLock") -- with one such payment on every mining node the chain stopped."""
    from artcoin.core.regtest import mine_instant
    bc, m, alice, vs = _funded()
    mine, other = _transfer(bc, alice, Wallet("a").address, 1), _transfer(bc, alice, Wallet("b").address, 1)
    later = _transfer(bc, alice, Wallet("a").address, 2)
    assert bc.add_transaction(mine)[0] and bc.add_transaction(later)[0]
    _lock(bc, vs[:3], other)
    ok, msg = bc.submit_block(mine_instant(bc, m.address))
    assert ok, msg
    assert mine.tx_hash() not in {t.tx_hash() for t in bc.chain[-1].transactions}
    # it left the mempool with what was queued behind it, and /tx/<hash> says why; the locked payment can come in and is mined
    assert not bc.pending_tx and "InstantLock" in bc.dropped_txs[mine.tx_hash()]["reason"]
    ok, msg = bc.add_transaction(other)
    assert ok, msg
    _mine(bc, m.address)
    assert other.tx_hash() in {t.tx_hash() for t in bc.chain[-1].transactions}


def test_double_spends_on_two_mining_nodes_never_stop_the_chain():
    """Every round double-spends several senders over two mining nodes; the validators lock one side or split and lock none.
    Each node mines in turn: every block is accepted by both, and every locked payment ends up mined."""
    import random
    from artcoin.network.p2p import P2PNetwork
    from artcoin.core.regtest import mine_instant
    from test_multinode_convergence import relay
    rng = random.Random(5)
    n1, n2 = Blockchain(testnet=True), Blockchain(testnet=True)
    payers = [Wallet(f"p{i}") for i in range(5)]
    for w in payers:
        for _ in range(2):
            relay(n1, n2, _mine(n1, w.address))
    vs = _validators(n1, n2, n=4)
    miners = (Wallet("m1"), Wallet("m2"))
    nets = [P2PNetwork(host="127.0.0.1", port=0, chain_ref=[bc], testnet=True) for bc in (n1, n2)]

    class Link:                                            # nets[0] <-> nets[1], delivered at once
        handshaked = connected = True
        def __init__(self, to, back):
            self.to, self.addr, self.back, self.node_id = to, ("10.0.0.9", 1), back, "x"
        def send(self, cmd, payload):
            peer = self.back() if self.back else self
            {"getdata": self.to._on_getdata, "tx": self.to._on_tx, "ilock": self.to._on_ilock}[cmd](peer, payload)
    a, b = Link(nets[1], None), Link(nets[0], None)
    a.back, b.back = (lambda: b), (lambda: a)
    nets[0].peers, nets[1].peers = {"n2": a}, {"n1": b}
    locked, nonce = [], {w.address: 0 for w in payers}
    for rnd in range(12):
        for w in rng.sample(payers, 3):
            n = max(n1.account_nonces.get(w.address, 0), n2.account_nonces.get(w.address, 0)) + 1
            if any(t.sender == w.address for bc in (n1, n2) for t in bc.pending_tx):
                continue
            x, y = _transfer(n1, w, miners[0].address, n), _transfer(n1, w, miners[1].address, n)
            assert n1.add_transaction(x)[0] and n2.add_transaction(y)[0]
            win = rng.choice((x, y, None))
            for i, v in enumerate(vs):
                t = win if win is not None else (x, y)[i % 2]
                msg = sign_ilock(v, n1.chain_id, n1.height, t.sender, t.nonce, t.tx_hash())
                assert n1.add_ilock(msg)[0] and n2.add_ilock(msg)[0]
            if win is not None:
                locked.append(win.tx_hash())
        for net in nets:
            net._ask_locked()
        src, dst, m = (n1, n2, miners[0]) if rnd % 2 else (n2, n1, miners[1])
        blk = mine_instant(src, m.address)
        ok, why = src.submit_block(blk)
        assert ok, why
        assert relay(src, dst, blk)[0] and n1.last_block.hash == n2.last_block.hash
    mined = {t.tx_hash() for b in n1.chain for t in b.transactions}
    assert len(locked) > 5 and set(locked) <= mined


def test_a_locked_payment_survives_a_restart_of_every_node(tmp_path):
    """Both nodes of a small network restart at once: the locked payment waits again and is mined; the unlocked one is not
    kept. Without the file (the node was killed) the node asks its peers for the locked payment."""
    bc, m, alice, vs = _funded()
    pay, plain = _transfer(bc, alice, Wallet("shop").address, 1), _transfer(bc, alice, Wallet("shop").address, 2)
    assert bc.add_transaction(pay)[0] and bc.add_transaction(plain)[0]
    _lock(bc, vs[:3], pay)
    il, tx = str(tmp_path / "ilocks.json"), str(tmp_path / "locked_txs.json")
    assert bc.save_ilocks(il) == 3 and bc.save_locked_txs(tx) == 1

    def restarted():
        b = Blockchain(testnet=True)
        for blk in bc.chain[1:]:
            assert b.submit_block(blk)[0]
        import copy
        b.registry.validators.update({k: copy.deepcopy(v) for k, v in bc.registry.validators.items()})
        b._record_lock_weights()
        assert b.load_ilocks(il) == 3
        return b
    again = restarted()
    assert again.load_locked_txs(tx) == 1 and [t.tx_hash() for t in again.pending_tx] == [pay.tx_hash()]
    assert again.locked_wanted() == []
    _mine(again, m.address)
    assert pay.tx_hash() in {t.tx_hash() for t in again.chain[-1].transactions}
    killed = restarted()
    assert killed.locked_wanted() == [pay.tx_hash()]
    assert killed.add_transaction(pay)[0] and killed.locked_wanted() == []
    # a file of another chain, a damaged one and a forged payment change nothing
    import json
    d = json.load(open(tx)); d["txs"][0]["amount"] += 1; json.dump(d, open(tx, "w"))
    assert restarted().load_locked_txs(tx) == 0
    open(tx, "w").write("{"); assert restarted().load_locked_txs(tx) == 0


def test_a_locked_payment_gets_into_a_full_mempool(monkeypatch):
    bc, m, alice, vs = _funded()
    bob = Wallet("bob")
    assert bc.add_transaction(_transfer(bc, alice, bob.address, 1, amount=20 * ART))[0]
    _mine(bc, m.address)
    monkeypatch.setattr(C, "MAX_MEMPOOL_SIZE", 2)
    assert bc.add_transaction(_transfer(bc, bob, m.address, 1, fee=10 ** 6))[0]
    assert bc.add_transaction(_transfer(bc, bob, m.address, 2, fee=10 ** 6))[0]
    pay = _transfer(bc, alice, Wallet("shop").address, 2)
    ok, msg = bc.add_transaction(pay)
    assert not ok and "busy" in msg
    _lock(bc, vs[:3], pay)
    assert bc.add_transaction(pay)[0] and len(bc.pending_tx) == 2


def test_a_full_mempool_keeps_what_validators_are_locking_and_room_for_higher_bids(monkeypatch):
    """Testnet 4 spam test, 25 December: a full mempool gave up payments that some validators had signed already. Their
    senders used the nonce again, the validators ended up on both sides, and ChainLock waited 23 blocks. And with every
    place held by a locked payment, an ordinary one was refused whatever it paid."""
    bc, m, alice, vs = _funded()
    payers = [Wallet(f"q{i}") for i in range(12)]
    for n, w in enumerate(payers, 1):
        assert bc.add_transaction(_transfer(bc, alice, w.address, n, amount=2 * ART))[0]
    _mine(bc, m.address)
    monkeypatch.setattr(C, "MAX_MEMPOOL_SIZE", 10)
    monkeypatch.setattr(Blockchain, "MEMPOOL_FEE_MAX_MULT", 1)          # (only the full-mempool rule is looked at here)
    txs = [_transfer(bc, w, m.address, 1, fee=100_000 * 40) for w in payers]
    monkeypatch.setattr(Blockchain, "mempool_fee_multiplier", lambda self: 1)
    for t in txs[:10]:
        assert bc.add_transaction(t)[0]
    todo = bc.ilock_todo(vs[0].address)
    assert len(todo) == 9                                                # 9 of 10 places may be held, one stays open
    assert len(bc.ilock_todo(vs[0].address)) == 9                        # the same nine again: they are not signed yet
    held = {i["tx"] for i in todo}
    (free,) = [t for t in txs[:10] if t.tx_hash() not in held]
    # shown to a validator, not signed yet: a better-paying one takes the open place, never one of the nine
    for w, fee in ((payers[10], 5_000_000), (payers[11], 6_000_000)):
        ok, msg = bc.add_transaction(_transfer(bc, w, m.address, 1, fee=fee))
        assert ok, msg
        assert held <= {t.tx_hash() for t in bc.pending_tx}
    assert free.tx_hash() not in {t.tx_hash() for t in bc.pending_tx}
    # one signature is enough to keep it once the offer has run out; the others can be outbid again
    one = next(t for t in txs if t.tx_hash() in held)
    _lock(bc, vs[:1], one)
    monkeypatch.setattr(Blockchain, "ILOCK_OFFER_KEEP", 0.0)
    assert [t.tx_hash() for t in bc.pending_tx if bc._ilock_held(t)] == [one.tx_hash()]


def test_a_locked_payment_this_node_gave_up_comes_back(monkeypatch):
    bc, m, alice, vs = _funded()
    pay = _transfer(bc, alice, Wallet("shop").address, 1)
    assert bc.add_transaction(pay)[0]
    bc.pending_tx = []                                                   # outbid in a full mempool ...
    bc._note_dropped(pay, "a transaction paying a higher fee took its place in a full mempool")
    _lock(bc, vs[:3], pay)                                               # ... while the validators were locking it
    assert bc.locked_wanted() == [] and bc.is_ilocked(bc.pending_tx[0])  # back from what it had dropped, no peer needed
    _mine(bc, m.address)
    assert pay.tx_hash() in {t.tx_hash() for t in bc.chain[-1].transactions}
    # never seen here: asked for `tries` times, then no more
    other = _transfer(bc, alice, Wallet("shop").address, 2)
    _lock(bc, vs[:3], other)
    assert [bc.locked_wanted(tries=3) for _ in range(5)] == [[other.tx_hash()]] * 3 + [[], []]
