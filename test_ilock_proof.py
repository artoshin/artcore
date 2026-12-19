"""Rules v13 (C.ILOCK_PROOF_HEIGHT, docs/31-instant-lock.md section 6): "ilock_attest" slashing evidence must show that the
lock FORMED -- the accused and the validators listed in "lock" held > 2/3 of the lock weight at the promise's height. A
promise that never became a lock binds nobody, so validators that promised the losing side of a double spend may attest
the chain that mined the other side (on testnet 3 every validator stopped attesting for MAX_REORG_DEPTH blocks).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core import actions
from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.instantlock import sign_ilock
from artcoin.network.node import _attest_contradicts, promise_void
from artcoin.validator.guard import AttestGuard
from artcoin.wallet.wallet import Wallet
from test_chainlock import _cfg, _mine, _slash_env  # noqa: F401  (autouse config fixture)
from test_instantlock import _transfer


def _double_spend(bc, m):
    payer = Wallet("payer13")
    assert bc.add_transaction(m.create_tx(bc, payer.address, 3.0, fee=0.001))[0]
    _mine(bc, m.address)
    pay = _transfer(bc, payer, Wallet("shop13").address, 1)
    steal = _transfer(bc, payer, Wallet("thief13").address, 1)
    return payer, pay, steal


def _evidence(bc, rep, il, att, lock):
    return json.loads(rep.ilock_attest_slash_tx(bc, il, att, lock=lock).memo)


def test_the_lock_is_weighed_at_the_promise_height_not_after_more_stake_was_bonded():
    bc, m, rep, ws, bad = _slash_env()
    payer, pay, steal = _double_spend(bc, m)
    h = bc.height
    il = sign_ilock(bad, bc.chain_id, h, payer.address, 1, pay.tx_hash())
    one = [sign_ilock(ws[1], bc.chain_id, h, payer.address, 1, pay.tx_hash())]        # 2 of 4 equal weights: no lock
    before = bc.lock_weights_at(h)
    # afterwards the two signers bond much more: with today's weights they would hold > 2/3
    for v in (bad, ws[1]):
        bc.registry.validators[v.address].stake *= 20
        bc.registry.validators[v.address].ema_bond *= 20
    assert bc.add_transaction(steal)[0]
    conflict = _mine(bc, m.address)
    assert bc.lock_weights_at(h) == before and bc.lock_weights() != before
    att = bad.create_attestation(bc.chain_id, conflict.index, conflict.hash)
    err = actions.slash_evidence_problem(bc, bc.chain_id, _evidence(bc, rep, il, att, one), bc.height + 1)
    assert err and "does not show a formed lock" in err


def test_before_the_proof_height_the_old_evidence_holds_and_lock_is_refused(monkeypatch):
    bc, m, rep, ws, bad = _slash_env()
    payer, pay, steal = _double_spend(bc, m)
    il = sign_ilock(bad, bc.chain_id, bc.height, payer.address, 1, pay.tx_hash())
    assert bc.add_transaction(steal)[0]
    conflict = _mine(bc, m.address)
    att = bad.create_attestation(bc.chain_id, conflict.index, conflict.hash)
    monkeypatch.setattr(C, "ILOCK_PROOF_HEIGHT", bc.height + 10)
    old = json.loads(rep.ilock_attest_slash_tx(bc, il, att).memo)
    assert actions.slash_evidence_problem(bc, bc.chain_id, old, bc.height + 1) is None
    assert actions.slash_evidence_problem(bc, bc.chain_id, _evidence(bc, rep, il, att, []), bc.height + 1) \
        == "Invalid validator_slash payload"
    monkeypatch.setattr(C, "ILOCK_PROOF_HEIGHT", 1)
    assert actions.slash_evidence_problem(bc, bc.chain_id, old, bc.height + 1) == "Invalid validator_slash payload"


def test_a_validator_whose_promise_lost_attests_again_and_one_whose_lock_formed_does_not():
    bc, m, rep, ws, bad = _slash_env()
    payer, pay, steal = _double_spend(bc, m)
    h = bc.height
    # the split of testnet 3: two of four validators promised `pay`, two promised `steal` (sent to another node)
    for v in ws[:2]:
        assert bc.add_ilock(sign_ilock(v, bc.chain_id, h, payer.address, 1, pay.tx_hash()))[0]
    for v in ws[2:]:
        assert bc.add_ilock(sign_ilock(v, bc.chain_id, h, payer.address, 1, steal.tx_hash()))[0]
    assert not bc.ilocks.locked
    assert bc.add_transaction(steal)[0]
    blk = _mine(bc, m.address)
    _mine(bc, m.address)
    assert (payer.address, 1) in bc.ilocks.by_key                  # contested: kept although mined
    g = AttestGuard()
    g.record_ilock(ws[0].address, payer.address, 1, pay.tx_hash(), h)
    promises = g.locked_by(ws[0].address)
    votes = bc.ilock_votes(payer.address, 1, h)
    assert votes["proof_rule"] and votes["weights_known"] and promise_void(votes, pay.tx_hash())
    assert not _attest_contradicts(bc, blk.index, blk.hash, promises, g, ws[0].address)
    assert g.locked_by(ws[0].address) == {}                         # remembered as void...
    assert not g.record_ilock(ws[0].address, payer.address, 1, steal.tx_hash(), h + 2)   # ...and still never signs twice
    # with only one validator on the other side (1/4 < 1/3) the promised transaction could still have formed a lock
    bc2, m2, rep2, ws2, bad2 = _slash_env()
    payer2, pay2, steal2 = _double_spend(bc2, m2)
    h2 = bc2.height
    for v in ws2[:2]:
        bc2.add_ilock(sign_ilock(v, bc2.chain_id, h2, payer2.address, 1, pay2.tx_hash()))
    bc2.add_ilock(sign_ilock(ws2[3], bc2.chain_id, h2, payer2.address, 1, steal2.tx_hash()))
    assert bc2.add_transaction(steal2)[0]
    blk2 = _mine(bc2, m2.address)
    g2 = AttestGuard()
    g2.record_ilock(ws2[0].address, payer2.address, 1, pay2.tx_hash(), h2)
    assert not promise_void(bc2.ilock_votes(payer2.address, 1, h2), pay2.tx_hash())
    assert _attest_contradicts(bc2, blk2.index, blk2.hash, g2.locked_by(ws2[0].address), g2, ws2[0].address)


def test_the_lock_weight_history_survives_a_restart(tmp_path):
    db = str(tmp_path / "chain.db")
    bc = Blockchain(testnet=True, db_path=db)
    m = Wallet("hist")
    for _ in range(8):
        _mine(bc, m.address)
    from test_chainlock import _validators
    _validators(bc, n=3)
    h = bc.height
    for _ in range(3):
        _mine(bc, m.address)
    want = bc.lock_weights_at(h)
    assert want and bc.lock_weights_at(h - 1) == {}
    bc.flush_state()
    bc.store.close()
    bc2 = Blockchain.open_db(db, testnet=True)
    assert bc2.lock_weights_at(h) == want and bc2.lock_weights_at(bc2.height) == bc2.lock_weights()
    # a snapshot written before rules v13 has none: the history starts at its height
    data = bc2._state_snapshot_dict()
    data.pop("lockw_hist")
    data.pop("lockw_from")
    old = Blockchain._from_snapshot(data, bc2.chain, True)
    assert old.lock_weights_at(h) is None and old.lock_weights_at(old.height) == old.lock_weights()
    bc2.store.close()


def test_a_node_follows_a_branch_against_its_lock_only_once_it_leads_by_the_grace(capsys):
    """Testnet 3, 19 December: a node held a lock the other side never saw, refused the other side's branch silently and
    for ever (no ChainLock could settle it), and the two halves never re-joined."""
    from test_chainlock import _validators
    from test_reorg_anchors import relay
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    m, alice = Wallet("fc-m"), Wallet("fc-alice")
    for _ in range(6):
        relay(a, b, _mine(a, alice.address))
    vs = _validators(a, b, n=4)
    pay = _transfer(a, alice, Wallet("fc-shop").address, 1)
    steal = _transfer(b, alice, Wallet("fc-thief").address, 1)
    assert a.add_transaction(pay)[0] and b.add_transaction(steal)[0]
    for v in vs[:3]:                                          # a sees a lock on `pay` (3/4); b never does
        assert a.add_ilock(sign_ilock(v, a.chain_id, a.height, alice.address, 1, pay.tx_hash()))[0]
    fork_tip = a.height
    grace = Blockchain.ILOCK_FORKCHOICE_GRACE
    for i in range(grace):                                    # up to `grace` blocks ahead: still ours
        blk = _mine(b, m.address)
        ok, msg = a.submit_block(blk)
        assert not ok and a.height == fork_tip, (i, msg)
    assert "conflicts with an InstantLock" in capsys.readouterr().out          # said, once, why
    ok, msg = a.submit_block(_mine(b, m.address))                               # more than `grace` ahead: followed
    assert ok and a.chain[-1].hash == b.chain[-1].hash, msg
    assert steal.tx_hash() in {t.tx_hash() for blk in a.chain[fork_tip:] for t in blk.transactions}


def test_ilocks_survive_a_restart_and_contested_ones_go_first(tmp_path):
    """ilocks.json: a restarted node keeps the ilocks of the last MAX_REORG_DEPTH blocks (testnet 3 lost its validator's
    ilocks in a restart, and with them the only proof that the other promises never became a lock)."""
    import json
    from test_chainlock import _validators
    from test_reorg_anchors import relay
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    m, alice = Wallet("persist-m"), Wallet("persist-alice")
    for _ in range(6):
        relay(a, b, _mine(a, alice.address))
    vs = _validators(a, b, n=4)
    pay = _transfer(a, alice, Wallet("persist-shop").address, 1)
    other = _transfer(a, alice, Wallet("persist-other").address, 2)
    for v in vs[:2]:
        assert a.add_ilock(sign_ilock(v, a.chain_id, a.height, alice.address, 1, pay.tx_hash()))[0]
    assert a.add_ilock(sign_ilock(vs[3], a.chain_id, a.height, alice.address, 1, other.tx_hash()))[0]
    p = str(tmp_path / "ilocks.json")
    assert a.save_ilocks(p) == 3
    assert b.load_ilocks(p) == 3 and b.load_ilocks(p) == 0                      # checked again, and only once
    assert set(b.ilocks.by_key[(alice.address, 1)]) == {pay.tx_hash(), other.tx_hash()}
    assert b.ilocks.messages(limit=1)[0]["from"] == alice.address               # contested pairs first
    d = json.load(open(p))
    for e in d["ilocks"]:
        e["sig"] = d["ilocks"][0]["sig"] if e is not d["ilocks"][0] else d["ilocks"][1]["sig"]
    json.dump(d, open(p, "w"))
    c = Blockchain(testnet=True)
    for blk in a.chain[1:]:
        assert c.submit_block(blk)[0]
    assert c.load_ilocks(p) == 0                                                # forged signatures are not read
    assert c.load_ilocks(str(tmp_path / "missing.json")) == 0


def test_a_mined_pair_keeps_its_ilocks_for_a_late_proof():
    """The proof a validator needs (the OTHER transaction's ilocks) can arrive after the payment is mined."""
    from test_chainlock import _validators
    from test_reorg_anchors import relay
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    m, alice = Wallet("late-m"), Wallet("late-alice")
    for _ in range(6):
        relay(a, b, _mine(a, alice.address))
    vs = _validators(a, b, n=4)
    pay = _transfer(a, alice, Wallet("late-shop").address, 1)
    steal = _transfer(b, alice, Wallet("late-thief").address, 1)
    assert a.add_transaction(pay)[0]
    for v in vs[:3]:
        assert a.add_ilock(sign_ilock(v, a.chain_id, a.height, alice.address, 1, pay.tx_hash()))[0]
    blk = _mine(a, m.address)                                                   # the payment is mined here
    assert pay.tx_hash() in {t.tx_hash() for t in blk.transactions}
    a._prune_ilocks()
    assert (alice.address, 1) in a.ilocks.by_key                                 # still there after it is mined
    assert a.add_ilock(sign_ilock(vs[3], a.chain_id, a.height - 1, alice.address, 1, steal.tx_hash()))[0]
    assert set(a.ilocks.by_key[(alice.address, 1)]) == {pay.tx_hash(), steal.tx_hash()}


def test_an_abstaining_validator_signs_the_mined_side_and_frees_the_others():
    """Testnet 3, 19 December: three validators (exactly 2/3) signed one payment of a double spend, the seed's validator
    signed neither, the other payment was mined -- and the three could not show their promise never became a lock, so
    ChainLock waited 144 blocks (24 hours on mainnet). Now the node offers the abstaining validator the mined payment."""
    from test_chainlock import _validators
    from test_reorg_anchors import relay
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    m, alice = Wallet("settle-m"), Wallet("settle-alice")
    for _ in range(6):
        relay(a, b, _mine(a, alice.address))
    vs = _validators(a, b, n=4)
    pay = _transfer(a, alice, Wallet("settle-shop").address, 1)
    steal = _transfer(b, alice, Wallet("settle-thief").address, 1)
    for v in vs[:2]:                                  # 2 of 4: no lock (needs > 2/3)
        assert a.add_ilock(sign_ilock(v, a.chain_id, a.height, alice.address, 1, pay.tx_hash()))[0]
    assert b.add_transaction(steal)[0]
    blk = _mine(b, m.address)
    assert a.submit_block(blk)[0]                     # a holds no lock: it takes the block with the other payment
    todo = {v.address: a.ilock_todo(v.address) for v in vs}
    assert todo[vs[0].address] == [] and todo[vs[1].address] == []          # they signed: nothing for them
    for v in vs[2:]:
        assert todo[v.address] == [{"from": alice.address, "nonce": 1, "tx": steal.tx_hash(), "mined": True}]
        assert a.add_ilock(sign_ilock(v, a.chain_id, a.height, alice.address, 1, steal.tx_hash()))[0]
        assert a.ilock_todo(v.address) == []                                 # signed: no longer offered
    votes = a.ilock_votes(alice.address, 1, a.height - 1)
    assert 3 * votes["txs"][steal.tx_hash()] >= votes["total"]              # the others can now show it: >= 1/3
    # a mined payment nobody contradicted is never offered
    assert all(not x.get("mined") or x["tx"] == steal.tx_hash() for v in vs for x in a.ilock_todo(v.address))


def test_ilock_once_sends_a_lost_promise_again_and_never_signs_the_other(monkeypatch, tmp_path):
    from artcoin.validator import standalone as SA
    w = {"address": "ART1v", "public_key_hex": "", "private_key_hex": "11" * 32}
    signed = {"_ilocks": {"ART1v": {"ART1s:1": {"tx": "aa" * 32, "h": 90}}}}
    posts = []
    monkeypatch.setattr(SA, "_REPOSTED", set())
    monkeypatch.setattr(SA, "make_ilock", lambda w, cid, h, s, n, t: {"h": h, "tx": t})
    monkeypatch.setattr(SA, "time", type("T", (), {"sleep": staticmethod(lambda s: None), "time": staticmethod(lambda: 0)}))
    def api(node, path, method="GET", body=None, **k):
        if path.startswith("/ilock/todo"):
            return {"ok": True, "height": 100, "chain_id": "c", "todo": [{"from": "ART1s", "nonce": 1, "tx": "bb" * 32}]}
        posts.append(body)
        return {"ok": True}
    monkeypatch.setattr(SA, "api", api)
    assert SA.ilock_once("n", w, signed, str(tmp_path / "g.json")) == 0
    assert posts == [{"h": 90, "tx": "aa" * 32}]          # its own promise again, at its own height; not the offered one
    SA.ilock_once("n", w, signed, str(tmp_path / "g.json"))
    assert len(posts) == 1                                 # once per nonce


def test_promise_void_asks_the_extra_nodes(monkeypatch):
    """--extra-node: an ilock that never reached the validator's own node may be on another one."""
    from artcoin.validator import standalone as SA
    answers = {"http://own": {"ok": True, "proof_rule": True, "weights_known": True, "total": 3, "txs": {"aa": 2}},
               "http://seed": {"ok": True, "proof_rule": True, "weights_known": True, "total": 3, "txs": {"aa": 2, "bb": 1}}}
    monkeypatch.setattr(SA, "api", lambda node, path, *a, **k: answers.get(node))
    monkeypatch.setattr(SA, "EXTRA_NODES", [])
    e = {"tx": "aa", "h": 5}
    assert not SA._promise_void("http://own", {}, "ART1s:1", dict(e))
    monkeypatch.setattr(SA, "EXTRA_NODES", ["http://seed"])
    ee = dict(e)
    assert SA._promise_void("http://own", {}, "ART1s:1", ee) and ee["void"]
