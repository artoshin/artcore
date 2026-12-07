"""Rules v8: ArtNames -- registration by the year, renewal, grace period, transfer, primary name, sale and auction."""
import pytest

from artcoin.core import constants as C
from artcoin.core import names as N
from artcoin.core.assets import custody_holder
from artcoin.core.units import ARTOSHI
from test_assets import Env


@pytest.fixture
def env():
    yield Env()


def _act(env, w, t, d, amount=0):
    return w.asset_tx(env.bc, t, d, amount)


def _reg(env, w, name, years=1):
    env.step([_act(env, w, "name_register", {"name": name, "years": years}, N.yearly_price(name) * years)])


@pytest.mark.parametrize("name,ok", [("abc", True), ("a-b", True), ("madman", True), ("x" * 32, True), ("ab", False),
                                     ("x" * 33, False), ("-abc", False), ("abc-", False), ("Abc", False), ("ab_c", False),
                                     ("abc.art", False), ("абв", False), (3, False)])
def test_name_rules(name, ok):
    assert N.valid_artname(name) is ok


def test_prices_by_length_and_years(env):
    assert N.yearly_price("abc") == 100 * ARTOSHI and N.yearly_price("abcd") == 25 * ARTOSHI
    assert N.yearly_price("abcde") == N.yearly_price("x" * 32) == 5 * ARTOSHI
    a = env.alice
    env.reject(_act(env, a, "name_register", {"name": "abcd", "years": 2}, 25 * ARTOSHI))     # must be 2 x 25
    env.reject(_act(env, a, "name_register", {"name": "abcde", "years": 0}, 0))
    env.reject(_act(env, a, "name_register", {"name": "abcde", "years": C.ARTNAME_MAX_YEARS + 1},
                    (C.ARTNAME_MAX_YEARS + 1) * 5 * ARTOSHI))
    _reg(env, a, "abcd", 2)
    rec = env.bc.assets.t["names"]["abcd"]
    assert rec["owner"] == a.address and rec["expires"] == rec["created"] + 2 * C.ARTNAME_YEAR_BLOCKS


def test_resolution_primary_transfer(env):
    a, b = env.alice, env.bob
    _reg(env, a, "madman")
    h = env.bc.height + 1
    assert N.resolve(env.bc.assets, "MadMan.art", h) == a.address
    assert N.primary_of(env.bc.assets, a.address, h) is None
    assert "Not your name" in env.reject(_act(env, b, "name_set_primary", {"name": "madman"}))
    env.step([_act(env, a, "name_set_primary", {"name": "madman"})])
    assert N.primary_of(env.bc.assets, a.address, env.bc.height + 1) == "madman"
    env.step([_act(env, a, "name_transfer", {"name": "madman", "to": b.address})])
    h = env.bc.height + 1
    assert N.resolve(env.bc.assets, "madman", h) == b.address
    assert N.primary_of(env.bc.assets, a.address, h) is None          # a primary entry follows ownership
    assert "No primary" in env.reject(_act(env, b, "name_set_primary", {"name": ""}))


def test_expiry_grace_and_re_registration(env, monkeypatch):
    monkeypatch.setattr(C, "ARTNAME_YEAR_BLOCKS", 10)
    monkeypatch.setattr(C, "ARTNAME_GRACE_BLOCKS", 5)
    a, b, c = env.alice, env.bob, env.carol
    _reg(env, a, "short-lived")
    exp = env.bc.assets.t["names"]["short-lived"]["expires"]
    while env.bc.height + 1 < exp:
        env.step([])
    h = env.bc.height + 1
    assert N.resolve(env.bc.assets, "short-lived", h) is None and N.status(env.bc.assets.t["names"]["short-lived"], h) == "grace"
    assert "expired" in env.reject(_act(env, a, "name_transfer", {"name": "short-lived", "to": b.address}))
    assert "taken" in env.reject(_act(env, b, "name_register", {"name": "short-lived", "years": 1}, 5 * ARTOSHI))
    env.step([_act(env, c, "name_renew", {"name": "short-lived", "years": 1}, 5 * ARTOSHI)])     # anybody may renew
    assert env.bc.assets.t["names"]["short-lived"]["expires"] == exp + 10
    while env.bc.height + 1 < exp + 10 + 5:
        env.step([])
    assert "register it again" in env.reject(_act(env, a, "name_renew", {"name": "short-lived", "years": 1}, 5 * ARTOSHI))
    _reg(env, b, "short-lived")
    assert env.bc.assets.t["names"]["short-lived"]["owner"] == b.address


def test_listing_sale_and_auction(env):
    a, b, c = env.alice, env.bob, env.carol
    _reg(env, a, "gallery")
    exp = env.bc.assets.t["names"]["gallery"]["expires"]
    assert "expires" in env.reject(_act(env, a, "listing_create", {"kind": "name", "name": "gallery", "price": ARTOSHI,
                                                                   "expires": exp + 1}))
    lst = _act(env, a, "listing_create", {"kind": "name", "name": "gallery", "price": 3 * ARTOSHI, "expires": env.bc.height + 50})
    env.step([lst])
    lid = lst.tx_hash()[:16]
    assert env.bc.assets.t["names"]["gallery"]["owner"] == custody_holder(lid)
    assert N.resolve(env.bc.assets, "gallery", env.bc.height + 1) is None      # a name for sale points nowhere
    env.reject(_act(env, a, "name_transfer", {"name": "gallery", "to": b.address}))
    env.reject(_act(env, b, "name_register", {"name": "gallery", "years": 1}, 5 * ARTOSHI))
    a0 = env.art(a)
    env.step([_act(env, b, "listing_buy", {"listing": lid}, 3 * ARTOSHI)])
    assert env.art(a) - a0 == 3 * ARTOSHI - 3 * ARTOSHI * C.MARKET_FEE_BPS // 10_000    # no royalty
    assert N.resolve(env.bc.assets, "gallery", env.bc.height + 1) == b.address
    au = _act(env, b, "auction_create", {"name": "gallery", "reserve": ARTOSHI, "duration": C.MIN_AUCTION_BLOCKS,
                                         "min_increment_bps": 0})
    env.step([au])
    aid = au.tx_hash()[:16]
    env.step([c.auction_bid_tx(env.bc, aid, 2 * ARTOSHI)])
    while env.bc.height + 1 < env.bc.assets.t["auctions"][aid]["end"]:
        env.step([])
    env.step([a.auction_settle_tx(env.bc, aid)])
    assert env.bc.assets.t["names"]["gallery"]["owner"] == c.address
