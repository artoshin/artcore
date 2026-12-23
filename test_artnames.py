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


@pytest.mark.parametrize("name,ok", [("abc", True), ("a-b", True), ("alice", True), ("x" * 32, True), ("ab", False),
                                     ("x" * 33, False), ("-abc", False), ("abc-", False), ("Abc", False), ("ab_c", False),
                                     ("abc.art", False), ("абв", False), (3, False)])
def test_name_rules(name, ok):
    assert N.valid_artname(name) is ok


def test_prices_by_length_and_years(env):
    assert N.yearly_price("abc") == 10 * ARTOSHI and N.yearly_price("abcd") == 7 * ARTOSHI
    assert N.yearly_price("abcde") == 5 * ARTOSHI and N.yearly_price("abcdef") == N.yearly_price("x" * 32) == 3 * ARTOSHI
    a = env.alice
    env.reject(_act(env, a, "name_register", {"name": "abcd", "years": 2}, 7 * ARTOSHI))      # must be 2 x 7
    env.reject(_act(env, a, "name_register", {"name": "abcde", "years": 0}, 0))
    env.reject(_act(env, a, "name_register", {"name": "abcde", "years": C.ARTNAME_MAX_YEARS + 1},
                    (C.ARTNAME_MAX_YEARS + 1) * 5 * ARTOSHI))
    _reg(env, a, "abcd", 2)
    rec = env.bc.assets.t["names"]["abcd"]
    assert rec["owner"] == a.address and rec["expires"] == rec["created"] + 2 * C.ARTNAME_YEAR_BLOCKS


def test_resolution_primary_transfer(env):
    a, b = env.alice, env.bob
    _reg(env, a, "alice")
    h = env.bc.height + 1
    assert N.resolve(env.bc.assets, "Alice.art", h) == a.address
    assert N.primary_of(env.bc.assets, a.address, h) is None
    assert "Not your name" in env.reject(_act(env, b, "name_set_primary", {"name": "alice"}))
    env.step([_act(env, a, "name_set_primary", {"name": "alice"})])
    assert N.primary_of(env.bc.assets, a.address, env.bc.height + 1) == "alice"
    env.step([_act(env, a, "name_transfer", {"name": "alice", "to": b.address})])
    h = env.bc.height + 1
    assert N.resolve(env.bc.assets, "alice", h) == b.address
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
    assert "taken" in env.reject(_act(env, b, "name_register", {"name": "short-lived", "years": 1}, N.yearly_price("short-lived")))
    env.step([_act(env, c, "name_renew", {"name": "short-lived", "years": 1}, N.yearly_price("short-lived"))])     # anybody may renew
    assert env.bc.assets.t["names"]["short-lived"]["expires"] == exp + 10
    while env.bc.height + 1 < exp + 10 + 5:
        env.step([])
    assert "register it again" in env.reject(_act(env, a, "name_renew", {"name": "short-lived", "years": 1}, N.yearly_price("short-lived")))
    _reg(env, b, "short-lived")
    assert env.bc.assets.t["names"]["short-lived"]["owner"] == b.address


def test_an_unsold_listing_does_not_keep_an_expired_name_for_ever(env, monkeypatch):
    """Rules v16. A listing must end before the name expires, so later it can never sell; the seller used to block the name for good
    without paying another year."""
    monkeypatch.setattr(C, "ARTNAME_YEAR_BLOCKS", 10)
    monkeypatch.setattr(C, "ARTNAME_GRACE_BLOCKS", 5)
    a, b = env.alice, env.bob
    _reg(env, a, "parked")
    exp = env.bc.assets.t["names"]["parked"]["expires"]
    lst = _act(env, a, "listing_create", {"kind": "name", "name": "parked", "price": 3 * ARTOSHI, "expires": exp - 1})
    env.step([lst])
    reg = lambda: _act(env, b, "name_register", {"name": "parked", "years": 1}, N.yearly_price("parked"))
    while env.bc.height + 1 < exp + 4:
        env.step([])
    assert "taken" in env.reject(reg())
    env.step([])
    monkeypatch.setattr(C, "RULES_V16_HEIGHT", 10 ** 9)
    assert "taken" in env.reject(reg())                                 # the old rule
    monkeypatch.setattr(C, "RULES_V16_HEIGHT", 1)
    env.step([reg()])
    st = env.bc.assets
    assert st.t["names"]["parked"]["owner"] == b.address and lst.tx_hash()[:16] not in st.t["listings"]
    assert "not found" in env.reject(_act(env, a, "listing_cancel", {"listing": lst.tx_hash()[:16]}))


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


def test_fee_split_miners_grants_validators(env, monkeypatch):
    """Rules v10: half to the miners of the last 100 blocks by blocks found, 12 % to Community Grants."""
    from artcoin.wallet.wallet import Wallet
    grants = Wallet().address
    monkeypatch.setattr(C, "GRANTS_ADDRESS", grants)
    a = env.alice
    window = [b.miner for b in env.bc.chain[max(1, env.bc.height + 1 - C.NAME_FEE_WINDOW):]]
    from collections import Counter
    found = Counter(window)
    before = {m: env.bc.get_balance(m) for m in found}
    g0 = env.bc.get_balance(grants)
    price = N.yearly_price("splitter") * 2
    blk = env.step([_act(env, a, "name_register", {"name": "splitter", "years": 2}, price)])
    assert env.bc.get_balance(grants) - g0 == price * 1200 // 10_000
    reward = blk.transactions[0].amount
    for m, n in found.items():
        got = env.bc.get_balance(m) - before[m] - (reward if m == blk.miner else 0)
        assert got == (price * 5000 // 10_000) * n // sum(found.values())


def test_activation_heights(env, monkeypatch):
    a, b = env.alice, env.bob
    h = env.bc.height + 1
    monkeypatch.setattr(C, "ARTNAMES_ACTIVATION_HEIGHT", h + 5)
    monkeypatch.setattr(C, "ARTNFT_TRANSFER_HEIGHT", h + 5)
    assert "not active before" in env.reject(_act(env, a, "name_register", {"name": "early", "years": 1}, 5 * ARTOSHI))
    nft = next(n.nft_id for n in env.bc.nfts.values() if n.owner == env.miner.address)
    assert "cannot be transferred" in env.reject(env.miner.nft_transfer_tx(env.bc, b.address, nft))
    assert "not active before" in env.reject(env.miner.asset_tx(env.bc, "listing_create",
                                                                 {"kind": "artnft", "nft": nft, "price": ARTOSHI}))
    while env.bc.height + 1 < h + 5:
        env.step([])
    env.step([_act(env, a, "name_register", {"name": "early", "years": 1}, 5 * ARTOSHI)])
    env.step([env.miner.nft_transfer_tx(env.bc, b.address, nft)])
    assert env.bc.nfts[nft].owner == b.address


def test_rest_name_endpoints(env):
    """GET /name/<n>, /name/resolve/<n>, /names and /name/primary/<a> on a real node (they answered 500 in v8/v9)."""
    from artcoin.network.node import create_node
    a = env.alice
    _reg(env, a, "restname")
    env.step([_act(env, a, "name_set_primary", {"name": "restname"})])
    out = create_node([env.bc], set(), env.miner, None, {"active": False}, testnet=True, port=0)
    app = (out[0] if isinstance(out, tuple) else out).test_client()
    d = app.get("/name/restname.art").get_json()
    assert d["status"] == "active" and d["owner"] == a.address and d["resolves_to"] == a.address
    assert app.get("/name/resolve/restname.art").get_json()["address"] == a.address
    assert app.get(f"/name/primary/{a.address}").get_json()["primary"] == "restname"
    lst = app.get(f"/names?owner={a.address}").get_json()
    assert lst["primary"] == "restname" and lst["names"][0]["name"] == "restname"
    assert app.get("/name/zzzzzz").get_json()["available"] is True
    assert app.get(f"/address/{a.address}").get_json()["primary_name"] == "restname.art"
