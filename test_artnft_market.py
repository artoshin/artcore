"""Rules v7: ArtNFTs (the NFTs mined with blocks) in native fixed-price listings and auctions.

While an ArtNFT is for sale its owner is the listing's or auction's custody holder, so it cannot be
transferred, merged, used to register a validator or listed twice. The sale pays the seller in full
minus the 1 % market fee; ArtNFTs have no creator, so there is no royalty."""
import pytest

from artcoin.core import constants as C
from artcoin.core.assets import custody_holder
from artcoin.core.units import ARTOSHI
from test_assets import Env


@pytest.fixture
def env():
    e = Env()
    yield e


def _mine(env, w=None):
    w = w or env.miner
    return sorted(n.nft_id for n in env.bc.nfts.values() if n.owner == w.address and not n.staked_to)


def _list(env, w, nft, price, **extra):
    tx = w.asset_tx(env.bc, "listing_create", {"kind": "artnft", "nft": nft, "price": price, **extra})
    env.step([tx])
    return tx.tx_hash()[:16]


def _auction(env, w, nft, reserve, duration=10, inc=500):
    tx = w.asset_tx(env.bc, "auction_create", {"nft": nft, "reserve": reserve, "duration": duration,
                                                "min_increment_bps": inc})
    env.step([tx])
    return tx.tx_hash()[:16]


def test_listing_holds_the_artnft_and_the_sale_pays_the_seller_minus_the_market_fee(env):
    m, a = env.miner, env.alice
    nft = _mine(env)[0]
    lid = _list(env, m, nft, 5 * ARTOSHI)
    assert env.bc.nfts[nft].owner == custody_holder(lid)
    assert env.bc.assets.t["listings"][lid]["kind"] == "artnft"

    # while for sale it cannot move, be merged, be listed again or back a validator
    env.reject(m.nft_transfer_tx(env.bc, a.address, nft))
    env.reject(m.nft_merge_tx(env.bc, [nft] + _mine(env)[:1], 0))
    env.reject(m.asset_tx(env.bc, "listing_create", {"kind": "artnft", "nft": nft, "price": ARTOSHI}))
    env.reject(m.asset_tx(env.bc, "auction_create", {"nft": nft, "reserve": ARTOSHI, "duration": 10,
                                                      "min_increment_bps": 500}))
    env.reject(m.validator_register_tx(env.bc, [nft], []))

    seller_before = env.art(m)
    blk = env.step([a.asset_tx(env.bc, "listing_buy", {"listing": lid}, 5 * ARTOSHI)])
    reward = blk.transactions[0].amount                    # the seller also mined this block
    fee = 5 * ARTOSHI * C.MARKET_FEE_BPS // 10_000
    assert env.art(m) - seller_before == reward + 5 * ARTOSHI - fee     # no royalty on an ArtNFT
    assert env.bc.nfts[nft].owner == a.address
    assert lid not in env.bc.assets.t["listings"]
    env.step([a.nft_transfer_tx(env.bc, env.bob.address, nft)])       # free again after the sale
    assert env.bc.nfts[nft].owner == env.bob.address


def test_cancel_returns_the_artnft_and_only_the_owner_can_list(env):
    m, a = env.miner, env.alice
    nft = _mine(env)[0]
    assert "Not your" in env.reject(a.asset_tx(env.bc, "listing_create", {"kind": "artnft", "nft": nft, "price": ARTOSHI}))
    assert "not found" in env.reject(m.asset_tx(env.bc, "listing_create",
                                                {"kind": "artnft", "nft": "00" * 32, "price": ARTOSHI}))
    env.reject(m.asset_tx(env.bc, "listing_create", {"kind": "artnft", "nft": nft, "price": ARTOSHI, "token": 1}))
    lid = _list(env, m, nft, ARTOSHI)
    env.reject(a.asset_tx(env.bc, "listing_cancel", {"listing": lid}))
    env.step([m.asset_tx(env.bc, "listing_cancel", {"listing": lid})])
    assert env.bc.nfts[nft].owner == m.address


def test_artnft_auction_with_bids_settles_to_the_winner(env):
    m, a, c = env.miner, env.alice, env.carol
    nft = _mine(env)[0]
    aid = _auction(env, m, nft, 2 * ARTOSHI)
    assert env.bc.nfts[nft].owner == custody_holder(aid)
    env.step([a.auction_bid_tx(env.bc, aid, 2 * ARTOSHI)])
    env.step([c.auction_bid_tx(env.bc, aid, 3 * ARTOSHI)])
    assert "bids cannot" in env.reject(m.auction_cancel_tx(env.bc, aid))
    while env.bc.height + 1 < env.bc.assets.t["auctions"][aid]["end"]:
        env.step([])
    env.step([a.auction_settle_tx(env.bc, aid)])
    assert env.bc.nfts[nft].owner == c.address
    assert env.bc.assets.custody_art() == 0


def test_artnft_auction_without_bids_returns_it(env):
    m = env.miner
    n1, n2 = _mine(env)[:2]
    aid1 = _auction(env, m, n1, ARTOSHI, duration=C.MIN_AUCTION_BLOCKS)
    aid2 = _auction(env, m, n2, ARTOSHI)
    env.step([m.auction_cancel_tx(env.bc, aid2)])
    assert env.bc.nfts[n2].owner == m.address
    while env.bc.height + 1 < env.bc.assets.t["auctions"][aid1]["end"]:
        env.step([])
    env.step([env.bob.auction_settle_tx(env.bc, aid1)])
    assert env.bc.nfts[n1].owner == m.address
