"""ArtCoin -- native marketplace: fixed-price listings and English auctions (docs/21-assets.md, section 6).

Items, token lots, ArtNFTs (rules v7) and ArtNames (rules v8) offered for sale are moved into custody ("custody:<record id>") so a seller
cannot sell the same thing twice or move it away while it is on offer. Prices are always in ART (artoshi). An ArtNFT
in custody keeps its record in the NFT store with owner = the custody holder: it cannot be sent, merged or used to
register a validator until the sale, cancellation or auction settlement hands it on.

Settlement of a sale of `price` artoshi (the buyer's tx.amount, or the winning bid):
    fee      = price * MARKET_FEE_BPS // 10_000           -> validator pool of the block (seller pays it)
    royalty  = price * collection.royalty_bps // 10_000   -> collection creator (items only)
    proceeds = price - fee - royalty                      -> seller
All of it is paid out inside the block that settles the sale, so nothing stays in custody after a listing sale.

Auctions are English auctions: the highest bid is held in custody (meta.custody_art), a new bid refunds the previous
bidder in the same block, a bid in the last AUCTION_EXTENSION_BLOCKS pushes the end out (anti-sniping), and anybody may
settle an auction once its end height has been reached.
"""
from typing import Optional

from . import constants as C
from .assets import (check_keys, is_int, ceil_div, custody_holder, next_id, pay, pool_fee, valid_holder_address,
                     _item)


def _expiry_ok(block_index: int, expires) -> bool:
    return is_int(expires) and (expires == 0 or block_index < expires <= block_index + C.MAX_LISTING_BLOCKS)


def _count_for(table: dict, seller: str) -> int:
    return sum(1 for r in table.values() if r["seller"] == seller)


def _artnft(bc, d):
    """The ArtNFT named by memo key `nft`, else None."""
    nid = d.get("nft")
    return bc.nfts.get(nid) if isinstance(nid, str) else None


def _move_artnft(bc, ctx, nid: str, to: str) -> None:
    from .actions import _touch_nft
    _touch_nft(bc, ctx, nid)
    bc.nfts.get(nid).owner = to


def _move_name(st, name: str, to: str, undo: dict) -> None:
    rec = dict(st.get("names", name))
    rec["owner"] = to
    st.put("names", name, rec, undo)


def _name_problem(st, d, sender: str, block_index: int, until: int) -> Optional[str]:
    """The sender must own the active name in `d`, and it must stay active until height `until`."""
    from .names import owned_active
    rec, err = owned_active(st, d.get("name"), sender, block_index)
    if err:
        return err
    if until > rec["expires"]:
        return "The sale must end before the name expires"
    return None


def _release(st, rec: dict, rid: str, to: str, undo: dict, bc=None, ctx=None) -> None:
    """Hand the custody of listing/auction `rid` (an item, a token lot, an ArtNFT or a name) to address `to`."""
    if "name" in rec:
        _move_name(st, rec["name"], to, undo)
    elif "nft" in rec:
        _move_artnft(bc, ctx, rec["nft"], to)
    elif rec.get("kind", "item") == "item":
        key = f"{rec['collection']}:{rec['token']}"
        it = dict(st.get("items", key))
        it["owner"] = to
        st.put("items", key, it, undo)
    else:
        st.add_bal(rec["asset"], custody_holder(rid), -rec["qty"], undo)
        st.add_bal(rec["asset"], to, rec["qty"], undo)


def _settle_sale(st, tx, ctx, rec: dict, price: int) -> None:
    """Pay out a sale of `price` artoshi for the record `rec` (fee, royalty, proceeds)."""
    fee = price * C.MARKET_FEE_BPS // 10_000
    royalty = 0
    if "collection" in rec:
        col = st.get("collections", rec["collection"])
        royalty = price * col["royalty_bps"] // 10_000
        pay(ctx, tx, col["creator"], royalty)
    pool_fee(ctx, fee)
    pay(ctx, tx, rec["seller"], price - fee - royalty)


# -- fixed-price listings ---------------------------------------------------------------------------------

def listing_create(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    kind = d.get("kind")
    if kind == "item":
        if not check_keys(d, ("kind", "collection", "token", "price"), ("expires",)):
            return "Invalid listing_create payload"
    elif kind == "token":
        if not check_keys(d, ("kind", "asset", "qty", "price"), ("expires",)):
            return "Invalid listing_create payload"
    elif kind == "artnft":
        if not check_keys(d, ("kind", "nft", "price"), ("expires",)):
            return "Invalid listing_create payload"
    elif kind == "name":
        if not check_keys(d, ("kind", "name", "price", "expires")):
            return "Invalid listing_create payload"
    else:
        return "Invalid listing kind"
    price, expires = d["price"], d.get("expires", 0)
    if not is_int(price) or not (C.MIN_FILL_QUOTE <= price <= C.MAX_SUPPLY):
        return "Invalid price"
    if not _expiry_ok(block_index, expires) or (kind == "name" and expires == 0):
        return "Invalid expiry height"
    if _count_for(st.t["listings"], tx.sender) >= C.MAX_LISTINGS_PER_ADDRESS:
        return "Too many open listings for this address"
    lid = next_id(tx)
    if lid in st.t["listings"]:
        return "Listing id collision"
    rec = {"seller": tx.sender, "kind": kind, "price": price, "expires": expires, "created": block_index}
    if kind == "item":
        key, it = _item(st, d)
        if it is None:
            return "Item not found"
        if it["owner"] != tx.sender:
            return "Not your item"
        rec.update(collection=d["collection"], token=d["token"])
        it = dict(it)
        it["owner"] = custody_holder(lid)
        st.put("items", key, it, u)
    elif kind == "artnft":
        err = _artnft_problem(bc, d, tx.sender)
        if err:
            return err
        rec["nft"] = d["nft"]
        _move_artnft(bc, ctx, d["nft"], custody_holder(lid))
    elif kind == "name":
        err = _name_problem(st, d, tx.sender, block_index, expires)
        if err:
            return err
        rec["name"] = d["name"]
        _move_name(st, d["name"], custody_holder(lid), u)
    else:
        asset, qty = d["asset"], d["qty"]
        if not isinstance(asset, str) or st.get("tokens", asset) is None:
            return "Token not found"
        if not is_int(qty) or qty <= 0 or st.bal(asset, tx.sender) < qty:
            return "Invalid quantity or insufficient token balance"
        rec.update(asset=asset, qty=qty)
        st.add_bal(asset, tx.sender, -qty, u)
        st.add_bal(asset, custody_holder(lid), qty, u)
    st.put("listings", lid, rec, u)
    return None


def _artnft_problem(bc, d, sender: str) -> Optional[str]:
    nft = _artnft(bc, d)
    if nft is None:
        return "NFT not found"
    if nft.owner != sender:
        return "Not your NFT"
    if nft.staked_to:
        return "NFT is locked by a validator"
    return None


def listing_cancel(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("listing",)):
        return "Invalid listing_cancel payload"
    lid = d["listing"]
    rec = st.get("listings", lid) if isinstance(lid, str) else None
    if rec is None:
        return "Listing not found"
    if rec["seller"] != tx.sender:
        return "Not your listing"
    _release(st, rec, lid, rec["seller"], u, bc, ctx)
    st.drop("listings", lid, u)
    return None


def buy_amount(bc, d) -> Optional[int]:
    lid = d.get("listing") if isinstance(d, dict) else None
    rec = bc.assets.get("listings", lid) if isinstance(lid, str) else None
    return rec["price"] if rec is not None else None


def listing_buy(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("listing",)):
        return "Invalid listing_buy payload"
    lid = d["listing"]
    rec = st.get("listings", lid)
    if rec["expires"] and block_index >= rec["expires"]:
        return "Listing has expired"
    _release(st, rec, lid, tx.sender, u, bc, ctx)
    _settle_sale(st, tx, ctx, rec, rec["price"])        # tx.amount == price was enforced by required_amount
    st.drop("listings", lid, u)
    return None


# -- English auctions ---------------------------------------------------------------------------------------

def auction_create(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    artnft, aname = "nft" in d, "name" in d
    what = ("nft",) if artnft else ("name",) if aname else ("collection", "token")
    if not check_keys(d, what + ("reserve", "duration", "min_increment_bps")):
        return "Invalid auction_create payload"
    reserve, duration, inc = d["reserve"], d["duration"], d["min_increment_bps"]
    if not is_int(reserve) or not (C.MIN_FILL_QUOTE <= reserve <= C.MAX_SUPPLY):
        return "Invalid reserve price"
    if not is_int(duration) or not (C.MIN_AUCTION_BLOCKS <= duration <= C.MAX_AUCTION_BLOCKS):
        return "Invalid auction duration"
    if not is_int(inc) or not (0 <= inc <= 10_000):
        return "Invalid min_increment_bps"
    if artnft:
        err = _artnft_problem(bc, d, tx.sender)
        if err:
            return err
    elif aname:
        err = _name_problem(st, d, tx.sender, block_index, block_index + duration)
        if err:
            return err
    else:
        key, it = _item(st, d)
        if it is None:
            return "Item not found"
        if it["owner"] != tx.sender:
            return "Not your item"
    if _count_for(st.t["auctions"], tx.sender) + _count_for(st.t["listings"], tx.sender) >= C.MAX_LISTINGS_PER_ADDRESS:
        return "Too many open listings for this address"
    aid = next_id(tx)
    if aid in st.t["auctions"]:
        return "Auction id collision"
    rec = {"seller": tx.sender, "reserve": reserve, "end": block_index + duration, "inc": inc,
           "bidder": "", "bid": 0, "created": block_index}
    if artnft:
        rec["nft"] = d["nft"]
        _move_artnft(bc, ctx, d["nft"], custody_holder(aid))
    elif aname:
        rec["name"] = d["name"]
        _move_name(st, d["name"], custody_holder(aid), u)
    else:
        rec.update(collection=d["collection"], token=d["token"])
        it = dict(it)
        it["owner"] = custody_holder(aid)
        st.put("items", key, it, u)
    st.put("auctions", aid, rec, u)
    return None


def bid_amount(bc, d) -> Optional[int]:
    if not isinstance(d, dict) or not is_int(d.get("amount")) or d["amount"] <= 0:
        return None
    return d["amount"]


def auction_bid(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("auction", "amount")):
        return "Invalid auction_bid payload"
    aid = d["auction"]
    au = st.get("auctions", aid) if isinstance(aid, str) else None
    if au is None:
        return "Auction not found"
    if block_index >= au["end"]:
        return "Auction has ended"
    if tx.sender == au["seller"]:
        return "The seller cannot bid"
    amount = d["amount"]
    if au["bid"] == 0:
        if amount < au["reserve"]:
            return "Bid is below the reserve price"
    elif amount < au["bid"] + max(1, au["bid"] * au["inc"] // 10_000):
        return "Bid is below the minimum increment"
    if au["bid"]:
        pay(ctx, tx, au["bidder"], au["bid"])              # refund the outbid bidder
    st.add_meta("custody_art", amount - au["bid"], u)
    au = dict(au)
    au["bidder"], au["bid"] = tx.sender, amount
    if au["end"] - block_index <= C.AUCTION_EXTENSION_BLOCKS:
        au["end"] = block_index + C.AUCTION_EXTENSION_BLOCKS
    st.put("auctions", aid, au, u)
    return None


def auction_settle(bc, tx, d, ctx, block_index: int) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("auction",)):
        return "Invalid auction_settle payload"
    aid = d["auction"]
    au = st.get("auctions", aid) if isinstance(aid, str) else None
    if au is None:
        return "Auction not found"
    if block_index < au["end"]:
        return "Auction has not ended yet"
    if au["bid"]:
        _release(st, au, aid, au["bidder"], u, bc, ctx)
        _settle_sale(st, tx, ctx, au, au["bid"])
        st.add_meta("custody_art", -au["bid"], u)
    else:
        _release(st, au, aid, au["seller"], u, bc, ctx)
    st.drop("auctions", aid, u)
    return None


def auction_cancel(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("auction",)):
        return "Invalid auction_cancel payload"
    aid = d["auction"]
    au = st.get("auctions", aid) if isinstance(aid, str) else None
    if au is None:
        return "Auction not found"
    if au["seller"] != tx.sender:
        return "Not your auction"
    if au["bid"]:
        return "An auction with bids cannot be cancelled"
    _release(st, au, aid, au["seller"], u, bc, ctx)
    st.drop("auctions", aid, u)
    return None
