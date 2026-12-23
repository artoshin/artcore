"""Rules v16: one id belongs to one record, and one owner cannot block a multisig. The Rust twin: assets::vaults::tests::ids_and_proposal_slots."""
import pytest

from artcoin.core import assets, constants as C, market, orderbook, vaults
from artcoin.core.units import ARTOSHI
from test_assets import Env

FAIR = {"name": "Fair Coin", "symbol": "FAIR", "decimals": 0, "per_mint": 100, "mints": 100, "price": 100_000, "per_tx": 10,
        "per_block": 50, "per_address": 0, "start": 0, "end": 0, "premine": 2000, "premine_unlock": 100_000, "pool_tokens": 3000, "pool_bps": 5000}


@pytest.fixture
def env(monkeypatch):
    e = Env()
    monkeypatch.setattr(e.bc, "_action_allowed", lambda sender: True, raising=False)      # no limit on refused tries
    yield e


def act(env, w, t, d, amount=0):
    return w.asset_tx(env.bc, t, d, amount)


def _same_id(monkeypatch, rid):
    """Every new record gets the id `rid`: what an attacker reaches with about 2^32 hashes."""
    for m in (assets, market, orderbook, vaults):
        monkeypatch.setattr(m, "next_id", lambda tx: rid)


def _fair(env):
    tx = act(env, env.alice, "token_fair_create", FAIR)
    env.step([tx])
    return tx.tx_hash()[:16]


def test_a_multisig_cannot_take_the_custody_of_a_fair_mint(env, monkeypatch):
    tid = _fair(env)
    assert env.bc.assets.bal(tid, "custody:" + tid) == 5000
    make = lambda: act(env, env.alice, "msig_create", {"owners": [env.alice.address, env.bob.address], "threshold": 1})
    with monkeypatch.context() as m:
        _same_id(m, tid)
        assert "Id collision" in env.reject(make())
        m.setattr(C, "RULES_V16_HEIGHT", 10 ** 9)                       # the old rule: this is what it allowed
        env.step([make()])
        with pytest.raises(AssertionError, match="custody holds 0 != 5000"):      # (Env checks the books after every block)
            env.step([act(env, env.alice, "msig_propose", {"msig": tid, "asset": tid, "to": env.alice.address, "amount": 5000})])
        assert env.bc.assets.bal(tid, env.alice.address) == 5000


def test_every_kind_of_record_checks_every_table(env, monkeypatch):
    a, b, gld = env.alice, env.bob, env.new_token(env.alice)
    h = env.bc.height
    makers = {
        "token_create": {"name": "Other", "symbol": "OTH", "decimals": 0, "supply": 5, "max_supply": 5, "mintable": False},
        "token_fair_create": FAIR,
        "listing_create": {"kind": "token", "asset": gld, "qty": 5, "price": ARTOSHI},
        "order_place": {"asset": gld, "side": "sell", "price": ARTOSHI, "qty": 5, "tif": "gtc"},
        "msig_create": {"owners": [a.address, b.address], "threshold": 2},
        "lock_create": {"to": b.address, "asset": gld, "amount": 5, "start": h, "end": h + 500},
        "htlc_create": {"to": b.address, "asset": gld, "amount": 5, "hash": "ab" * 32, "timeout": h + 500},
    }
    assert set(makers) <= assets.ID_ACTIONS
    ids = {"token": gld}
    for t in ("listing_create", "order_place", "msig_create", "lock_create", "htlc_create"):
        tx = act(env, a, t, makers[t])
        env.step([tx])
        ids[t] = tx.tx_hash()[:16]
        assert assets.id_in_use(env.bc.assets, ids[t]), t
    for rid in ids.values():
        with monkeypatch.context() as m:
            _same_id(m, rid)
            for t, d in makers.items():
                assert "Id collision" in env.reject(act(env, a, t, d)), (t, rid)


def test_one_owner_cannot_block_a_multisig(env):
    a, b, c = env.alice, env.bob, env.carol
    ms = act(env, a, "msig_create", {"owners": [a.address, b.address, c.address], "threshold": 2})
    env.step([ms])
    mid = ms.tx_hash()[:16]
    env.step([act(env, a, "msig_deposit", {"msig": mid, "amount": 3 * ARTOSHI}, 3 * ARTOSHI)])
    pay = lambda w, n=1: act(env, w, "msig_propose", {"msig": mid, "to": w.address, "amount": n})
    for i in range(C.MSIG_MAX_PROPOSALS // 3):
        env.step([pay(b, i + 1)])
    assert "too many open proposals" in env.reject(pay(b))
    p = act(env, c, "msig_propose", {"msig": mid, "to": c.address, "amount": 3 * ARTOSHI})      # the others go on
    env.step([p])
    c0 = env.art(c)
    env.step([act(env, a, "msig_approve", {"proposal": p.tx_hash()[:16]})])
    assert env.art(c) - c0 == 3 * ARTOSHI
