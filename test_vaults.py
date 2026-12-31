"""Rules v9: vaults -- multisig, time locks / vesting, HTLC -- and art_multisend."""
import hashlib

import pytest

from artcoin.core import vaults as V
from artcoin.core.units import ARTOSHI
from test_assets import Env


@pytest.fixture
def env():
    yield Env()


def act(env, w, t, d, amount=0):
    return w.asset_tx(env.bc, t, d, amount)


def rid(tx):
    return tx.tx_hash()[:16]


def test_multisig_art_and_tokens(env):
    a, b, c = env.alice, env.bob, env.carol
    gld = env.new_token(a)
    ms = act(env, a, "msig_create", {"owners": [a.address, b.address, c.address], "threshold": 2})
    env.step([ms])
    mid = rid(ms)
    assert env.bc.assets.t["msigs"][mid]["owners"] == ",".join(sorted([a.address, b.address, c.address]))
    env.reject(act(env, a, "msig_create", {"owners": [a.address], "threshold": 1}))
    env.step([act(env, c, "msig_deposit", {"msig": mid, "amount": 5 * ARTOSHI}, 5 * ARTOSHI),
              act(env, a, "msig_deposit", {"msig": mid, "asset": gld, "amount": 1000})])
    p = act(env, a, "msig_propose", {"msig": mid, "to": c.address, "asset": gld, "amount": 400})
    env.step([p])
    assert "owner" in env.reject(act(env, env.miner, "msig_approve", {"proposal": rid(p)}))
    env.step([act(env, b, "msig_approve", {"proposal": rid(p)})])
    assert env.tok(gld, c) == 400 and rid(p) not in env.bc.assets.t["mprops"]
    q = act(env, b, "msig_propose", {"msig": mid, "to": b.address, "amount": 6 * ARTOSHI})
    env.step([q])
    assert "too low" in env.reject(act(env, c, "msig_approve", {"proposal": rid(q)}))
    assert "proposer" in env.reject(act(env, c, "msig_cancel", {"proposal": rid(q)}))
    env.step([act(env, b, "msig_cancel", {"proposal": rid(q)})])


def test_one_of_n_multisig_pays_at_once(env):
    a, b = env.alice, env.bob
    ms = act(env, a, "msig_create", {"owners": [a.address, b.address], "threshold": 1})
    env.step([ms])
    env.step([act(env, a, "msig_deposit", {"msig": rid(ms), "amount": 2 * ARTOSHI}, 2 * ARTOSHI)])
    b0 = env.art(b)
    env.step([act(env, a, "msig_propose", {"msig": rid(ms), "to": b.address, "amount": ARTOSHI})])
    assert env.art(b) - b0 == ARTOSHI and not env.bc.assets.t["mprops"]


def test_token_vesting_with_cliff(env):
    a, b = env.alice, env.bob
    gld = env.new_token(a)
    h = env.bc.height
    lk = act(env, a, "lock_create", {"to": b.address, "asset": gld, "amount": 1000, "start": h + 1, "end": h + 21,
                                     "cliff": h + 6})
    env.step([lk])
    lid = rid(lk)
    assert env.tok(gld, a) == 1_000_000 - 1000
    assert "Nothing" in env.reject(act(env, b, "lock_claim", {"lock": lid}))
    assert "Not your" in env.reject(act(env, a, "lock_claim", {"lock": lid}))
    while env.bc.height + 1 < h + 11:
        env.step([])
    env.step([act(env, b, "lock_claim", {"lock": lid})])
    assert env.tok(gld, b) == 1000 * 10 // 20
    while env.bc.height + 1 < h + 21:
        env.step([])
    env.step([act(env, b, "lock_claim", {"lock": lid})])
    assert env.tok(gld, b) == 1000 and lid not in env.bc.assets.t["locks"]


def test_lock_schedule_rules(env):
    a, b = env.alice, env.bob
    h = env.bc.height
    for bad in ({"start": h + 5, "end": h + 2}, {"start": 0, "end": h}, {"start": h, "end": h + 10, "cliff": h + 11},
                {"start": h, "end": h + 10 ** 7}):
        env.reject(act(env, a, "lock_create", {"to": b.address, "amount": ARTOSHI, **bad}, ARTOSHI))


def test_htlc_claim_and_refund(env):
    a, b, c = env.alice, env.bob, env.carol
    secret = b"\xab\xcd" * 16
    h = env.bc.height
    t1 = act(env, a, "htlc_create", {"to": b.address, "amount": 3 * ARTOSHI, "hash": hashlib.sha256(secret).hexdigest(),
                                     "timeout": h + 10}, 3 * ARTOSHI)
    env.add(t1)
    t2 = act(env, a, "htlc_create", {"to": b.address, "amount": ARTOSHI, "hash": "cd" * 32, "timeout": h + 4}, ARTOSHI)
    env.add(t2)
    env.step([t1, t2], added=True)
    assert "preimage" in env.reject(act(env, c, "htlc_claim", {"htlc": rid(t1), "preimage": (b"y" * 32).hex()}))
    assert "preimage" in env.reject(act(env, c, "htlc_claim", {"htlc": rid(t1), "preimage": secret.hex().upper()}))
    b0 = env.art(b)
    env.step([act(env, c, "htlc_claim", {"htlc": rid(t1), "preimage": secret.hex()})])     # anybody may claim for `to`
    assert env.art(b) - b0 == 3 * ARTOSHI
    while env.bc.height + 1 < h + 4:
        env.step([])
    assert "timed out" in env.reject(act(env, b, "htlc_claim", {"htlc": rid(t2), "preimage": "cd"}))
    a0 = env.art(a)
    env.step([act(env, c, "htlc_refund", {"htlc": rid(t2)})])
    assert env.art(a) - a0 == ARTOSHI and env.bc.assets.custody_art() == 0


def test_art_multisend(env):
    a, b, c = env.alice, env.bob, env.carol
    outs = [{"to": b.address, "amount": ARTOSHI}, {"to": c.address, "amount": 2 * ARTOSHI}]
    b0, c0 = env.art(b), env.art(c)
    env.step([act(env, a, "art_multisend", {"outputs": outs}, 3 * ARTOSHI)])
    assert env.art(b) - b0 == ARTOSHI and env.art(c) - c0 == 2 * ARTOSHI
    env.reject(act(env, a, "art_multisend", {"outputs": outs}, 4 * ARTOSHI))
    env.reject(act(env, a, "art_multisend", {"outputs": [{"to": a.address, "amount": 1}]}, 1))
    env.reject(act(env, a, "art_multisend", {"outputs": [{"to": b.address, "amount": 1}] * 101}, 101))


def test_vested_math():
    lk = {"amount": 100, "start": 10, "end": 20, "cliff": 12}
    assert [V.vested(lk, h) for h in (9, 11, 12, 15, 19, 20, 99)] == [0, 0, 20, 50, 90, 100, 100]


def test_rest_and_cli_parser(env):
    from artcoin.assets_cli import build_parser
    from artcoin.network.node import create_node
    a, b = env.alice, env.bob
    ms = act(env, a, "msig_create", {"owners": [a.address, b.address], "threshold": 2})
    env.step([ms])
    p = act(env, a, "msig_propose", {"msig": rid(ms), "to": b.address, "amount": ARTOSHI})
    h = env.bc.height
    lk = act(env, b, "lock_create", {"to": a.address, "amount": ARTOSHI, "start": h, "end": h + 10}, ARTOSHI)
    env.add(p)
    env.add(lk)
    env.step([p, lk], added=True)
    out = create_node([env.bc], set(), env.miner, None, {"active": False}, testnet=True, port=0)
    app = (out[0] if isinstance(out, tuple) else out).test_client()
    v = app.get(f"/vault/{rid(ms)}").get_json()
    assert v["kind"] == "msig" and v["threshold"] == 2 and v["proposals"][0]["id"] == rid(p)
    lst = app.get(f"/vaults?address={a.address}").get_json()
    assert len(lst["msigs"]) == 1 and lst["locks"][0]["claimable"] >= 0
    assert app.get("/vault/0000000000000000").status_code == 404
    ap = build_parser()
    assert ap.parse_args(["msig-create", a.address, b.address, "--threshold", "2"]).threshold == 2
    assert ap.parse_args(["lock-create", b.address, "5", "--start", "1", "--end", "9"]).cliff is None
    assert ap.parse_args(["htlc-create", b.address, "1", "--hash", "ab" * 32, "--timeout", "99"]).timeout == 99
