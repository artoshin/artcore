//! Native assets: fungible tokens, NFT collections and the shared asset ledger.
//!
//! The Rust counterpart of `artcoin/core/assets.py`, `market.py`, `orderbook.py` and `amm.py`; see
//! `docs/21-assets.md` for the specification. Every rule, every integer operation and every rounding direction
//! is identical to the Python reference, and `State::view()` emits the same canonical JSON, so both
//! implementations reach byte-identical state hashes (checked by the golden-chain vectors).
//!
//! There is no virtual machine and no user code: a "token contract" is a signed action applied by the block
//! state transition. All money is integer artoshi, all token amounts are integers; products that may leave
//! the `i128` range are computed with `BigUint` and compared / saturated explicitly.

use crate::pyjson::PyJson;
use artcoin_crypto::{is_valid_address, sha256_hex};
use artcoin_primitives::json::Json;
use num_bigint::BigUint;
use std::collections::{BTreeMap, BTreeSet};

macro_rules! bad {
    ($m:expr) => {
        return Err($m.to_string())
    };
}

pub mod amm;
pub mod cap;
pub mod market;
pub mod names;
pub mod vaults;
pub mod orderbook;
pub mod shield;
pub mod spool;

pub type M = BTreeMap<String, PyJson>;
pub type R = Result<(), String>;

pub const ARTOSHI: i128 = 100_000_000;
pub const CUSTODY_PREFIX: &str = "custody:";

// Creating a token / collection / item costs only the ordinary transaction fee: the action carries 0 ART.
pub const TOKEN_CREATE_FEE: i128 = 0;
pub const COLLECTION_CREATE_FEE: i128 = 0;
pub const ITEM_MINT_FEE: i128 = 0;
pub const MARKET_FEE_BPS: i128 = 100;
pub const ORDERBOOK_FEE_BPS: i128 = 10;
pub const AMM_FEE_BPS: i128 = 30;
pub const AMM_MINIMUM_LIQUIDITY: i128 = 1_000;
pub const MAX_TOKEN_DECIMALS: i128 = 18;
pub const MAX_TOKEN_SUPPLY: i128 = 1_000_000_000_000_000_000_000_000_000_000; // 10^30
pub const MAX_COLLECTION_SUPPLY: i128 = 100_000;
pub const MAX_ROYALTY_BPS: i128 = 1_000;
pub const MAX_TOKENS_PER_CREATOR: usize = 20;
pub const MAX_COLLECTIONS_PER_CREATOR: usize = 20;
pub const MAX_LISTINGS_PER_ADDRESS: usize = 200;
pub const MAX_ORDERS_PER_ADDRESS: usize = 50;
pub const MAX_FILLS_PER_ORDER: usize = 20;
pub const MIN_FILL_QUOTE: i128 = 1_000;
pub const MAX_PRICE: i128 = 1_000_000_000_000_000; // 10^15
pub const MIN_AUCTION_BLOCKS: i128 = 6;
pub const MAX_AUCTION_BLOCKS: i128 = 20_160;
pub const AUCTION_EXTENSION_BLOCKS: i128 = 6;
pub const MAX_LISTING_BLOCKS: i128 = 100_000;
pub const NAME_MAX: usize = 32;
pub const SYMBOL_MAX: usize = 8;
pub const URI_MAX: usize = 128;
/// entries of one item_mint_batch / item_transfer_batch / token_multisend (`C.MAX_BATCH_ITEMS`)
pub const MAX_BATCH_ITEMS: usize = 100;
/// memo characters those three batch actions may carry (`C.MAX_BATCH_MEMO`; other actions: `MAX_ACTION_MEMO`)
pub const MAX_BATCH_MEMO: usize = 32_768;
/// most items one public_mint may take (`C.MAX_MINT_PER_TX`)
pub const MAX_MINT_PER_TX: i128 = 20;
pub const ARTNAME_MIN_LEN: usize = 3;
pub const ARTNAME_MAX_LEN: usize = 32;
pub const ARTNAME_YEAR_BLOCKS: i128 = 52_560;
pub const ARTNAME_GRACE_BLOCKS: i128 = 12_960;
pub const ARTNAME_MAX_YEARS: i128 = 10;
pub const ARTNAME_PRICE_3: i128 = 10 * ARTOSHI;
pub const ARTNAME_PRICE_4: i128 = 7 * ARTOSHI;
pub const ARTNAME_PRICE_5: i128 = 5 * ARTOSHI;
pub const ARTNAME_PRICE_6: i128 = 3 * ARTOSHI;
pub const NAME_FEE_MINERS_BPS: i128 = 5_000;
pub const NAME_FEE_GRANTS_BPS: i128 = 1_200;
pub const NAME_FEE_WINDOW: usize = 100;
pub const MAX_ALLOWLIST_PROOF: usize = 24;
pub const MSIG_MAX_OWNERS: usize = 20;
pub const MSIG_MAX_PROPOSALS: usize = 50;
pub const MAX_LOCK_BLOCKS: i128 = 525_600;
pub const MAX_VAULTS_PER_ADDRESS: usize = 200;

/// Every asset action type (`models.ASSET_ACTION_TYPES`).
pub const ASSET_TYPES: [&str; 46] = [
    "shield_deposit", "shield_withdraw",
    "spool_deposit", "spool_withdraw", "spool_transfer",
    "token_create", "token_transfer", "token_mint", "token_burn",
    "collection_create", "item_mint", "item_transfer", "item_burn",
    "listing_create", "listing_cancel", "listing_buy",
    "auction_create", "auction_bid", "auction_settle", "auction_cancel",
    "order_place", "order_cancel",
    "pool_create", "pool_add", "pool_remove", "pool_swap",
    "collection_sale", "public_mint", "item_mint_batch", "item_transfer_batch", "token_multisend",
    "name_register", "name_renew", "name_transfer", "name_set_primary",
    "msig_create", "msig_deposit", "msig_propose", "msig_approve", "msig_cancel",
    "lock_create", "lock_claim", "htlc_create", "htlc_claim", "htlc_refund", "art_multisend",
];

/// The batch actions (`models.BATCH_ACTION_TYPES`): they may carry a memo of up to `MAX_BATCH_MEMO` characters.
pub fn is_batch_type(t: &str) -> bool {
    t == "item_mint_batch" || t == "item_transfer_batch" || t == "token_multisend" || t == "art_multisend"
}

pub fn is_asset_type(t: &str) -> bool {
    ASSET_TYPES.contains(&t)
}

/// The staking pool actions (`models.SPOOL_ACTION_TYPES`): own activation height.
pub fn is_spool_type(t: &str) -> bool {
    t == "spool_deposit" || t == "spool_withdraw" || t == "spool_transfer"
}

/// The shield pool actions (`models.SHIELD_ACTION_TYPES`): own activation height.
pub fn is_shield_type(t: &str) -> bool {
    t == "shield_deposit" || t == "shield_withdraw"
}

const RESERVED: [&str; 22] = [
    "ART", "ARTCOIN", "ARTOSHI", "OFFICIAL", "ADMIN", "SUPPORT", "VALIDATOR", "TREASURY", "BTC", "ETH", "USDT",
    "USDC", "USD", "EUR", "BNB", "SOL", "XRP", "ADA", "DOGE", "TON", "TRX", "DAI",
];
const RESERVED_EXTRA: [&str; 2] = ["WBTC", "WETH"];

/// Cyrillic letters that look like Latin ones (same table as `assets._CONFUSABLE`).
fn confusable(c: char) -> Option<char> {
    Some(match c {
        '\u{410}' | '\u{430}' => 'A',
        '\u{412}' | '\u{432}' => 'B',
        '\u{415}' | '\u{435}' => 'E',
        '\u{41a}' | '\u{43a}' => 'K',
        '\u{41c}' | '\u{43c}' => 'M',
        '\u{41d}' | '\u{43d}' => 'H',
        '\u{41e}' | '\u{43e}' => 'O',
        '\u{420}' | '\u{440}' => 'P',
        '\u{421}' | '\u{441}' => 'C',
        '\u{422}' | '\u{442}' => 'T',
        '\u{425}' | '\u{445}' => 'X',
        '\u{423}' | '\u{443}' => 'Y',
        '\u{406}' | '\u{456}' => 'I',
        '\u{408}' | '\u{458}' => 'J',
        '\u{405}' | '\u{455}' => 'S',
        _ => return None,
    })
}

// -- records -------------------------------------------------------------------------------------------------

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Token {
    pub creator: String,
    pub name: String,
    pub symbol: String,
    pub decimals: i128,
    pub supply: i128,
    pub max_supply: i128,
    pub mintable: bool,
    pub uri: String,
    pub created: i128,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Collection {
    pub creator: String,
    pub name: String,
    pub symbol: String,
    pub max_supply: i128,
    pub minted: i128,
    pub royalty_bps: i128,
    pub mintable: bool,
    pub base_uri: String,
    pub created: i128,
    /// SHA-256 over the metadata of every item ("" = none given); emitted in the view only when set
    pub provenance: String,
    /// the open public mint, if any; emitted in the view only when set
    pub sale: Option<Sale>,
}

/// A collection's public mint (`collection_sale`): buyers mint with `public_mint` and pay `price` per item to the creator.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sale {
    pub price: i128,
    pub start: i128,
    pub end: i128,
    pub per_address: i128,
    pub per_tx: i128,
    /// Merkle root of the addresses allowed to mint (rules v10); "" = anybody
    pub allowlist: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Item {
    pub owner: String,
    pub uri: String,
    pub sha256: String,
}

/// A fixed-price sale: an item (`collection` + `token`) or a lot of tokens (`asset` + `qty`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Listing {
    pub seller: String,
    pub is_item: bool,
    pub price: i128,
    pub expires: i128,
    pub created: i128,
    pub collection: String,
    pub token: i128,
    pub asset: String,
    pub qty: i128,
    /// the ArtNFT for sale (kind "artnft"); "" for items and token lots
    pub nft: String,
    /// the ArtName for sale (kind "name"); "" otherwise
    pub name: String,
}

/// An ArtName (rules v8): `names[name]`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Name {
    pub owner: String,
    pub expires: i128,
    pub created: i128,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Auction {
    pub seller: String,
    /// the ArtNFT auctioned ("" for a collection item: then collection + token name it)
    pub nft: String,
    /// the ArtName auctioned ("" otherwise)
    pub name: String,
    pub collection: String,
    pub token: i128,
    pub reserve: i128,
    pub end: i128,
    pub inc: i128,
    pub bidder: String,
    pub bid: i128,
    pub created: i128,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Order {
    pub owner: String,
    pub asset: String,
    pub is_buy: bool,
    pub price: i128,
    pub rem: i128,
    pub locked_art: i128,
    pub expires: i128,
    pub seq: i128,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pool {
    pub token: i128,
    pub art: i128,
    pub lp_total: i128,
}

/// The whole asset ledger (`assets.AssetState`).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct AssetState {
    pub tokens: BTreeMap<String, Token>,
    /// "token:holder" -> units (zero balances are removed)
    pub bal: BTreeMap<String, i128>,
    pub collections: BTreeMap<String, Collection>,
    /// "collection:n" -> item
    pub items: BTreeMap<String, Item>,
    pub listings: BTreeMap<String, Listing>,
    pub auctions: BTreeMap<String, Auction>,
    pub orders: BTreeMap<String, Order>,
    pub pools: BTreeMap<String, Pool>,
    /// "token:holder" -> LP shares
    pub lp: BTreeMap<String, i128>,
    pub order_seq: i128,
    /// the shield pool table (docs/22-shield-pool.md); left out of `view()` while empty
    pub shield: BTreeMap<String, shield::Val>,
    /// the shielded staking pools (docs/24-shielded-staking.md); left out of `view()` while empty
    pub spool: BTreeMap<String, shield::Val>,
    /// "collection:holder" -> items that address took through public_mint; left out of `view()` while empty
    pub pmints: BTreeMap<String, i128>,
    /// ArtNames (rules v8); left out of `view()` while empty
    pub names: BTreeMap<String, Name>,
    /// address -> its primary ArtName; left out of `view()` while empty
    pub primary: BTreeMap<String, String>,
    /// vaults (rules v9): multisigs, their open proposals, locks, HTLCs; each left out of `view()` while empty
    pub msigs: BTreeMap<String, vaults::Rec>,
    pub mprops: BTreeMap<String, vaults::Rec>,
    pub locks: BTreeMap<String, vaults::Rec>,
    pub htlcs: BTreeMap<String, vaults::Rec>,
    /// ART held by auctions (bids), buy orders (locks) and pools (ART side); not part of the UTXO set
    pub custody_art: i128,
}

pub fn custody_holder(id: &str) -> String {
    format!("{CUSTODY_PREFIX}{id}")
}

impl AssetState {
    pub fn bal(&self, asset: &str, holder: &str) -> i128 {
        *self.bal.get(&format!("{asset}:{holder}")).unwrap_or(&0)
    }
    pub fn add_bal(&mut self, asset: &str, holder: &str, delta: i128) {
        let key = format!("{asset}:{holder}");
        let new = self.bal.get(&key).copied().unwrap_or(0) + delta;
        assert!(new >= 0, "negative token balance (a validation bug)");
        if new == 0 {
            self.bal.remove(&key);
        } else {
            self.bal.insert(key, new);
        }
    }
    pub fn lp(&self, asset: &str, holder: &str) -> i128 {
        *self.lp.get(&format!("{asset}:{holder}")).unwrap_or(&0)
    }
    pub fn add_lp(&mut self, asset: &str, holder: &str, delta: i128) {
        let key = format!("{asset}:{holder}");
        let new = self.lp.get(&key).copied().unwrap_or(0) + delta;
        assert!(new >= 0, "negative LP balance (a validation bug)");
        if new == 0 {
            self.lp.remove(&key);
        } else {
            self.lp.insert(key, new);
        }
    }
    pub fn add_custody_art(&mut self, delta: i128) {
        self.custody_art += delta;
        assert!(self.custody_art >= 0, "negative custody ART (a validation bug)");
    }

    /// The consensus view: exactly the Python `AssetState.view()`.
    pub fn view(&self) -> Json {
        fn s(x: &str) -> Json {
            Json::str(x)
        }
        let tokens = self.tokens.iter().map(|(k, t)| {
            (k.clone(), Json::obj([
                ("creator", s(&t.creator)), ("name", s(&t.name)), ("symbol", s(&t.symbol)),
                ("decimals", Json::Int(t.decimals)), ("supply", Json::Int(t.supply)),
                ("max_supply", Json::Int(t.max_supply)), ("mintable", Json::Bool(t.mintable)),
                ("uri", s(&t.uri)), ("created", Json::Int(t.created)),
            ]))
        });
        let collections = self.collections.iter().map(|(k, c)| {
            let mut o = Json::obj([
                ("creator", s(&c.creator)), ("name", s(&c.name)), ("symbol", s(&c.symbol)),
                ("max_supply", Json::Int(c.max_supply)), ("minted", Json::Int(c.minted)),
                ("royalty_bps", Json::Int(c.royalty_bps)), ("mintable", Json::Bool(c.mintable)),
                ("base_uri", s(&c.base_uri)), ("created", Json::Int(c.created)),
            ]);
            if let Json::Obj(m) = &mut o {
                if !c.provenance.is_empty() {
                    m.insert("provenance".into(), s(&c.provenance));
                }
                if let Some(sa) = &c.sale {
                    let mut so = Json::obj([
                        ("price", Json::Int(sa.price)), ("start", Json::Int(sa.start)), ("end", Json::Int(sa.end)),
                        ("per_address", Json::Int(sa.per_address)), ("per_tx", Json::Int(sa.per_tx)),
                    ]);
                    if !sa.allowlist.is_empty() {
                        if let Json::Obj(om) = &mut so {
                            om.insert("allowlist".into(), s(&sa.allowlist));
                        }
                    }
                    m.insert("sale".into(), so);
                }
            }
            (k.clone(), o)
        });
        let items = self.items.iter().map(|(k, i)| {
            (k.clone(), Json::obj([("owner", s(&i.owner)), ("uri", s(&i.uri)), ("sha256", s(&i.sha256))]))
        });
        let listings = self.listings.iter().map(|(k, l)| {
            let mut m: BTreeMap<String, Json> = BTreeMap::new();
            m.insert("seller".into(), s(&l.seller));
            m.insert("kind".into(), s(if !l.name.is_empty() { "name" } else if !l.nft.is_empty() { "artnft" } else if l.is_item { "item" } else { "token" }));
            m.insert("price".into(), Json::Int(l.price));
            m.insert("expires".into(), Json::Int(l.expires));
            m.insert("created".into(), Json::Int(l.created));
            if !l.name.is_empty() {
                m.insert("name".into(), s(&l.name));
            } else if !l.nft.is_empty() {
                m.insert("nft".into(), s(&l.nft));
            } else if l.is_item {
                m.insert("collection".into(), s(&l.collection));
                m.insert("token".into(), Json::Int(l.token));
            } else {
                m.insert("asset".into(), s(&l.asset));
                m.insert("qty".into(), Json::Int(l.qty));
            }
            (k.clone(), Json::Obj(m))
        });
        let auctions = self.auctions.iter().map(|(k, a)| {
            let mut o = Json::obj([
                ("seller", s(&a.seller)),
                ("reserve", Json::Int(a.reserve)), ("end", Json::Int(a.end)), ("inc", Json::Int(a.inc)),
                ("bidder", s(&a.bidder)), ("bid", Json::Int(a.bid)), ("created", Json::Int(a.created)),
            ]);
            if let Json::Obj(m) = &mut o {
                if !a.name.is_empty() {
                    m.insert("name".into(), s(&a.name));
                } else if a.nft.is_empty() {
                    m.insert("collection".into(), s(&a.collection));
                    m.insert("token".into(), Json::Int(a.token));
                } else {
                    m.insert("nft".into(), s(&a.nft));
                }
            }
            (k.clone(), o)
        });
        let orders = self.orders.iter().map(|(k, o)| {
            (k.clone(), Json::obj([
                ("owner", s(&o.owner)), ("asset", s(&o.asset)), ("side", s(if o.is_buy { "buy" } else { "sell" })),
                ("price", Json::Int(o.price)), ("rem", Json::Int(o.rem)), ("locked_art", Json::Int(o.locked_art)),
                ("expires", Json::Int(o.expires)), ("seq", Json::Int(o.seq)),
            ]))
        });
        let pools = self.pools.iter().map(|(k, p)| {
            (k.clone(), Json::obj([
                ("token", Json::Int(p.token)), ("art", Json::Int(p.art)), ("lp_total", Json::Int(p.lp_total)),
            ]))
        });
        let mut v = Json::obj([
            ("tokens", Json::Obj(tokens.collect())),
            ("bal", Json::Obj(self.bal.iter().map(|(k, v)| (k.clone(), Json::Int(*v))).collect())),
            ("collections", Json::Obj(collections.collect())),
            ("items", Json::Obj(items.collect())),
            ("listings", Json::Obj(listings.collect())),
            ("auctions", Json::Obj(auctions.collect())),
            ("orders", Json::Obj(orders.collect())),
            ("pools", Json::Obj(pools.collect())),
            ("lp", Json::Obj(self.lp.iter().map(|(k, v)| (k.clone(), Json::Int(*v))).collect())),
            ("meta", Json::obj([("custody_art", Json::Int(self.custody_art)), ("order_seq", Json::Int(self.order_seq))])),
        ]);
        if !self.pmints.is_empty() {
            if let Json::Obj(m) = &mut v {
                m.insert("pmints".into(), Json::Obj(self.pmints.iter().map(|(k, x)| (k.clone(), Json::Int(*x))).collect()));
            }
        }
        if !self.names.is_empty() {
            if let Json::Obj(m) = &mut v {
                m.insert("names".into(), Json::Obj(self.names.iter().map(|(k, x)| (k.clone(), Json::obj([
                    ("owner", s(&x.owner)), ("expires", Json::Int(x.expires)), ("created", Json::Int(x.created)),
                ]))).collect()));
            }
        }
        if !self.primary.is_empty() {
            if let Json::Obj(m) = &mut v {
                m.insert("primary".into(), Json::Obj(self.primary.iter().map(|(k, x)| (k.clone(), s(x))).collect()));
            }
        }
        for (name, table) in [("msigs", &self.msigs), ("mprops", &self.mprops), ("locks", &self.locks), ("htlcs", &self.htlcs)] {
            if !table.is_empty() {
                if let Json::Obj(m) = &mut v {
                    m.insert(name.into(), vaults::view_table(table));
                }
            }
        }
        for (name, table) in [("shield", &self.shield), ("spool", &self.spool)] {
            if table.is_empty() {
                continue;
            }
            let sh: BTreeMap<String, Json> = table
                .iter()
                .map(|(k, x)| (k.clone(), match x { shield::Val::Int(n) => Json::Int(*n), shield::Val::Str(t) => Json::str(t) }))
                .collect();
            if let Json::Obj(m) = &mut v {
                m.insert(name.to_string(), Json::Obj(sh));
            }
        }
        v
    }

    /// Rebuild the ledger from its canonical view (a snapshot). Strict: a missing or mistyped field is an error.
    pub fn from_view(m: &M) -> Result<AssetState, String> {
        fn field<'a>(m: &'a M, k: &str) -> Result<&'a PyJson, String> {
            m.get(k).ok_or_else(|| format!("snapshot: assets missing field {k}"))
        }
        fn obj<'a>(m: &'a M, k: &str) -> Result<&'a M, String> {
            field(m, k)?.as_obj().ok_or_else(|| format!("snapshot: assets {k} is not an object"))
        }
        fn st(m: &M, k: &str) -> Result<String, String> {
            field(m, k)?.as_str().map(|s| s.to_string()).ok_or_else(|| format!("snapshot: assets {k} is not text"))
        }
        fn n(m: &M, k: &str) -> Result<i128, String> {
            field(m, k)?.as_int().ok_or_else(|| format!("snapshot: assets {k} is not an integer"))
        }
        fn b(m: &M, k: &str) -> Result<bool, String> {
            match field(m, k)? {
                PyJson::Bool(v) => Ok(*v),
                _ => Err(format!("snapshot: assets {k} is not a boolean")),
            }
        }
        fn rec<'a>(v: &'a PyJson) -> Result<&'a M, String> {
            v.as_obj().ok_or_else(|| "snapshot: assets record is not an object".to_string())
        }
        let mut a = AssetState::default();
        for (k, v) in obj(m, "tokens")? {
            let r = rec(v)?;
            a.tokens.insert(k.clone(), Token {
                creator: st(r, "creator")?, name: st(r, "name")?, symbol: st(r, "symbol")?,
                decimals: n(r, "decimals")?, supply: n(r, "supply")?, max_supply: n(r, "max_supply")?,
                mintable: b(r, "mintable")?, uri: st(r, "uri")?, created: n(r, "created")?,
            });
        }
        for (k, v) in obj(m, "bal")? {
            a.bal.insert(k.clone(), v.as_int().ok_or("snapshot: assets balance is not an integer")?);
        }
        for (k, v) in obj(m, "collections")? {
            let r = rec(v)?;
            let sale = match r.get("sale") {
                None => None,
                Some(v) => {
                    let sm = rec(v)?;
                    Some(Sale { price: n(sm, "price")?, start: n(sm, "start")?, end: n(sm, "end")?,
                                per_address: n(sm, "per_address")?, per_tx: n(sm, "per_tx")?,
                                allowlist: if sm.contains_key("allowlist") { st(sm, "allowlist")? } else { String::new() } })
                }
            };
            a.collections.insert(k.clone(), Collection {
                creator: st(r, "creator")?, name: st(r, "name")?, symbol: st(r, "symbol")?,
                max_supply: n(r, "max_supply")?, minted: n(r, "minted")?, royalty_bps: n(r, "royalty_bps")?,
                mintable: b(r, "mintable")?, base_uri: st(r, "base_uri")?, created: n(r, "created")?,
                provenance: if r.contains_key("provenance") { st(r, "provenance")? } else { String::new() },
                sale,
            });
        }
        for (k, v) in obj(m, "items")? {
            let r = rec(v)?;
            a.items.insert(k.clone(), Item { owner: st(r, "owner")?, uri: st(r, "uri")?, sha256: st(r, "sha256")? });
        }
        for (k, v) in obj(m, "listings")? {
            let r = rec(v)?;
            let (is_item, is_nft, is_name) = match st(r, "kind")?.as_str() {
                "item" => (true, false, false),
                "token" => (false, false, false),
                "artnft" => (false, true, false),
                "name" => (false, false, true),
                _ => return Err("snapshot: assets listing kind".into()),
            };
            let lot = !is_item && !is_nft && !is_name;
            a.listings.insert(k.clone(), Listing {
                seller: st(r, "seller")?, is_item, price: n(r, "price")?, expires: n(r, "expires")?,
                created: n(r, "created")?,
                collection: if is_item { st(r, "collection")? } else { String::new() },
                token: if is_item { n(r, "token")? } else { 0 },
                asset: if lot { st(r, "asset")? } else { String::new() },
                qty: if lot { n(r, "qty")? } else { 0 },
                nft: if is_nft { st(r, "nft")? } else { String::new() },
                name: if is_name { st(r, "name")? } else { String::new() },
            });
        }
        for (k, v) in obj(m, "auctions")? {
            let r = rec(v)?;
            let is_nft = r.contains_key("nft");
            let is_name = r.contains_key("name");
            let other = is_nft || is_name;
            a.auctions.insert(k.clone(), Auction {
                seller: st(r, "seller")?,
                nft: if is_nft { st(r, "nft")? } else { String::new() },
                name: if is_name { st(r, "name")? } else { String::new() },
                collection: if other { String::new() } else { st(r, "collection")? },
                token: if other { 0 } else { n(r, "token")? },
                reserve: n(r, "reserve")?, end: n(r, "end")?, inc: n(r, "inc")?, bidder: st(r, "bidder")?,
                bid: n(r, "bid")?, created: n(r, "created")?,
            });
        }
        for (k, v) in obj(m, "orders")? {
            let r = rec(v)?;
            let is_buy = match st(r, "side")?.as_str() {
                "buy" => true,
                "sell" => false,
                _ => return Err("snapshot: assets order side".into()),
            };
            a.orders.insert(k.clone(), Order {
                owner: st(r, "owner")?, asset: st(r, "asset")?, is_buy, price: n(r, "price")?, rem: n(r, "rem")?,
                locked_art: n(r, "locked_art")?, expires: n(r, "expires")?, seq: n(r, "seq")?,
            });
        }
        for (k, v) in obj(m, "pools")? {
            let r = rec(v)?;
            a.pools.insert(k.clone(), Pool { token: n(r, "token")?, art: n(r, "art")?, lp_total: n(r, "lp_total")? });
        }
        for (k, v) in obj(m, "lp")? {
            a.lp.insert(k.clone(), v.as_int().ok_or("snapshot: assets LP balance is not an integer")?);
        }
        for (name, table) in [("shield", &mut a.shield), ("spool", &mut a.spool)] {
            if let Some(sv) = m.get(name) {
                let o = sv.as_obj().ok_or("snapshot: assets pool table is not an object")?;
                for (k, v) in o {
                    let val = match v {
                        PyJson::Int(x) => shield::Val::Int(*x),
                        PyJson::Str(t) => shield::Val::Str(t.clone()),
                        _ => return Err("snapshot: assets pool table value".into()),
                    };
                    table.insert(k.clone(), val);
                }
            }
        }
        for (name, table) in [("msigs", &mut a.msigs), ("mprops", &mut a.mprops), ("locks", &mut a.locks), ("htlcs", &mut a.htlcs)] {
            if let Some(tv) = m.get(name) {
                *table = vaults::table_from_view(tv)?;
            }
        }
        if let Some(nv) = m.get("names") {
            for (k, v) in nv.as_obj().ok_or("snapshot: assets names is not an object")? {
                let r = rec(v)?;
                a.names.insert(k.clone(), Name { owner: st(r, "owner")?, expires: n(r, "expires")?, created: n(r, "created")? });
            }
        }
        if let Some(pv) = m.get("primary") {
            for (k, v) in pv.as_obj().ok_or("snapshot: assets primary is not an object")? {
                a.primary.insert(k.clone(), v.as_str().ok_or("snapshot: assets primary value is not text")?.to_string());
            }
        }
        if let Some(pv) = m.get("pmints") {
            for (k, v) in pv.as_obj().ok_or("snapshot: assets pmints is not an object")? {
                a.pmints.insert(k.clone(), v.as_int().ok_or("snapshot: assets pmints value is not an integer")?);
            }
        }
        let meta = obj(m, "meta")?;
        a.custody_art = n(meta, "custody_art")?;
        a.order_seq = n(meta, "order_seq")?;
        Ok(a)
    }

    /// Conservation checks (the Rust twin of `assets.check_invariants`): empty = consistent.
    pub fn check_invariants(&self) -> Vec<String> {
        let mut errs = Vec::new();
        for (tid, tok) in &self.tokens {
            let prefix = format!("{tid}:");
            let mut held: i128 = self.bal.iter().filter(|(k, _)| k.starts_with(&prefix)).map(|(_, v)| *v).sum();
            held += self.pools.get(tid).map_or(0, |p| p.token);
            if held != tok.supply {
                errs.push(format!("token {tid}: supply {} != held {held}", tok.supply));
            }
            if tok.supply > tok.max_supply {
                errs.push(format!("token {tid}: supply above max_supply"));
            }
        }
        let art: i128 = self.auctions.values().map(|a| a.bid).sum::<i128>()
            + self.orders.values().map(|o| o.locked_art).sum::<i128>()
            + self.pools.values().map(|p| p.art).sum::<i128>()
            + shield::custody_total(self)
            + spool::custody_total(self)
            + vaults::custody_art(self);
        shield::check_invariants(self, &mut errs);
        spool::check_invariants(self, &mut errs);
        if art != self.custody_art {
            errs.push(format!("custody_art {} != recomputed {art}", self.custody_art));
        }
        for (n, rec) in &self.names {
            if let Some(rid) = rec.owner.strip_prefix(CUSTODY_PREFIX) {
                let held = self.listings.get(rid).map_or(false, |l| &l.name == n) || self.auctions.get(rid).map_or(false, |a| &a.name == n);
                if !held {
                    errs.push(format!("name {n}: custody record {rid} does not hold it"));
                }
            }
        }
        errs
    }
}

// -- helpers shared with market / orderbook / amm ---------------------------------------------------------------

/// What an action produces besides ledger changes: payouts and protocol fees (see the Python module docstring).
#[derive(Debug, Default)]
pub struct Out {
    /// (key, address, artoshi, lock kind): lock 2 = an unshield payout (locked for `unshield_delay` blocks)
    pub payouts: Vec<(String, String, i128, u8)>,
    pub pool_fees: i128,
    /// newly minted money (the reward part of a pool withdrawal): (key, address, artoshi); matures like a claim
    pub mints: Vec<(String, String, i128)>,
    /// ArtNFTs to hand over when the action succeeds: (nft id, new owner); the chain applies them to its NFT store
    pub nft_moves: Vec<(String, String)>,
}

/// The transaction fields the asset rules need.
pub struct Tx<'a> {
    pub sender: &'a str,
    pub amount: i128,
    pub hash: &'a str,
    /// index of the block being validated
    pub block_index: i128,
    /// `Params.max_supply` (price / amount upper bound)
    pub max_supply: i128,
    /// the transaction's chain id (the shield / pool signatures commit to it)
    pub chain_id: &'a str,
    /// validators that are registered and not exited (a staking pool only takes deposits for those)
    pub live_validators: &'a BTreeSet<String>,
    /// artoshi the depositing validator's pool may still take under the stake cap (None = no cap); only set for `spool_deposit`
    pub stake_room: Option<i128>,
    /// artoshi the private pools (shield + staking) may still take under the private-custody cap (None = no cap); set for `shield_deposit` and `spool_deposit`
    pub private_room: Option<i128>,
    /// the ArtNFT named by the memo's `nft` key, as the NFT store holds it now: (owner, locked by a validator)
    pub nft: Option<(String, bool)>,
    /// `miner` of the NAME_FEE_WINDOW blocks before this one, oldest first (rules v10: ArtName fee split)
    pub recent_miners: &'a [String],
    /// `Params.grants_address` ("" = none)
    pub grants: &'a str,
}

pub fn pay(out: &mut Out, tx: &Tx, addr: &str, sat: i128) {
    pay_lock(out, tx, addr, sat, 0);
}

/// A payout out of a shield / staking pool (unshield): spendable only after `unshield_delay` blocks.
pub fn pay_delayed(out: &mut Out, tx: &Tx, addr: &str, sat: i128) {
    pay_lock(out, tx, addr, sat, 2);
}

fn pay_lock(out: &mut Out, tx: &Tx, addr: &str, sat: i128, lock: u8) {
    if sat > 0 {
        let key = sha256_hex(format!("payout:{}:{}", tx.hash, out.payouts.len()).as_bytes());
        out.payouts.push((key, addr.to_string(), sat, lock));
    }
}

pub fn pool_fee(out: &mut Out, sat: i128) {
    out.pool_fees += sat;
}

pub fn next_id(tx: &Tx) -> String {
    tx.hash.chars().take(16).collect()
}

pub fn int(d: &M, k: &str) -> Option<i128> {
    d.get(k).and_then(|v| v.as_int())
}

pub fn text<'a>(d: &'a M, k: &str) -> Option<&'a str> {
    d.get(k).and_then(|v| v.as_str())
}

pub fn flag(d: &M, k: &str) -> Option<bool> {
    match d.get(k) {
        Some(PyJson::Bool(b)) => Some(*b),
        _ => None,
    }
}

/// The memo must contain every required key and nothing outside required + optional.
pub fn check_keys(d: &M, required: &[&str], optional: &[&str]) -> bool {
    required.iter().all(|k| d.contains_key(*k)) && d.keys().all(|k| required.contains(&k.as_str()) || optional.contains(&k.as_str()))
}

pub fn big(x: i128) -> BigUint {
    BigUint::from(x.max(0) as u128)
}

/// BigUint -> i128, saturating (anything above i128::MAX can never equal a real amount).
pub fn sat(b: &BigUint) -> i128 {
    u128::try_from(b).ok().and_then(|v| i128::try_from(v).ok()).unwrap_or(i128::MAX)
}

/// floor(a * b / c) (a, b >= 0, c > 0), saturating.
pub fn mul_div_floor(a: i128, b: i128, c: i128) -> i128 {
    sat(&(big(a) * big(b) / big(c)))
}

/// ceil(a * b / c) (a, b >= 0, c > 0), saturating.
pub fn mul_div_ceil(a: i128, b: i128, c: i128) -> i128 {
    let n = big(a) * big(b);
    let c = big(c);
    sat(&((n + &c - 1u32) / c))
}

pub fn ceil_div(a: i128, b: i128) -> i128 {
    -((-a).div_euclid(b))
}

pub fn count_where<T>(table: &BTreeMap<String, T>, f: impl Fn(&T) -> bool) -> usize {
    table.values().filter(|r| f(r)).count()
}

pub fn valid_name(s: &str) -> bool {
    let n = s.chars().count();
    if n < 1 || n > NAME_MAX {
        return false;
    }
    if s.starts_with(' ') || s.ends_with(' ') || s.contains("  ") {
        return false;
    }
    s.chars().all(|c| {
        let o = c as u32;
        (0x20..=0x7e).contains(&o) || (0x0400..=0x04ff).contains(&o)
    })
}

pub fn valid_symbol(s: &str) -> bool {
    let n = s.chars().count();
    (1..=SYMBOL_MAX).contains(&n) && s.chars().all(|c| c.is_ascii_uppercase() || c.is_ascii_digit())
}

pub fn valid_uri(s: &str) -> bool {
    if s.chars().count() > URI_MAX {
        return false;
    }
    for prefix in ["ipfs://", "ar://", "https://"] {
        if s.starts_with(prefix) && s.len() > prefix.len() {
            return s.chars().all(|c| (0x21..=0x7e).contains(&(c as u32)));
        }
    }
    false
}

pub fn valid_sha256(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
}

/// Case-, space- and look-alike-insensitive form (`assets.fold`).
pub fn fold(s: &str) -> String {
    let mut out = String::new();
    for c in s.chars() {
        if c == ' ' {
            continue;
        }
        let c = if c.is_ascii_lowercase() { c.to_ascii_uppercase() } else { c };
        out.push(confusable(c).unwrap_or(c));
    }
    out
}

fn reserved_problem(name: &str, symbol: &str) -> bool {
    let is = |x: &str| RESERVED.contains(&x) || RESERVED_EXTRA.contains(&x);
    is(&fold(symbol)) || is(&fold(name))
}

pub fn valid_holder(addr: Option<&str>) -> bool {
    addr.map_or(false, is_valid_address)
}

// -- token actions -------------------------------------------------------------------------------------------

fn create_token(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["name", "symbol", "decimals", "supply", "mintable"], &["max_supply", "uri"]) {
        bad!("Invalid token_create payload");
    }
    let (name, symbol) = (text(d, "name"), text(d, "symbol"));
    let name = match name {
        Some(n) if valid_name(n) => n,
        _ => bad!("Invalid token name"),
    };
    let symbol = match symbol {
        Some(s) if valid_symbol(s) => s,
        _ => bad!("Invalid token symbol (1-8 characters A-Z, 0-9)"),
    };
    if reserved_problem(name, symbol) {
        bad!("Name or symbol is reserved");
    }
    let dec = match int(d, "decimals") {
        Some(v) if (0..=MAX_TOKEN_DECIMALS).contains(&v) => v,
        _ => bad!("Invalid decimals"),
    };
    let mintable = match flag(d, "mintable") {
        Some(b) => b,
        None => bad!("mintable must be true or false"),
    };
    let supply = match int(d, "supply") {
        Some(v) if (0..=MAX_TOKEN_SUPPLY).contains(&v) => v,
        _ => bad!("Invalid supply"),
    };
    let max_supply = if d.contains_key("max_supply") {
        match int(d, "max_supply") {
            Some(v) if (supply..=MAX_TOKEN_SUPPLY).contains(&v) => v,
            _ => bad!("Invalid max_supply"),
        }
    } else if !mintable {
        supply
    } else {
        MAX_TOKEN_SUPPLY
    };
    if !mintable && max_supply != supply {
        bad!("A token that is not mintable must have max_supply equal to supply");
    }
    if !mintable && supply == 0 {
        bad!("A token that is not mintable needs a positive supply");
    }
    let uri = if d.contains_key("uri") {
        match text(d, "uri") {
            Some(u) if u.is_empty() || valid_uri(u) => u,
            _ => bad!("Invalid uri"),
        }
    } else {
        ""
    };
    if count_where(&st.tokens, |t| t.creator == tx.sender) >= MAX_TOKENS_PER_CREATOR {
        bad!("Token limit per creator reached");
    }
    let tid = next_id(tx);
    if st.tokens.contains_key(&tid) {
        bad!("Token id collision");
    }
    st.tokens.insert(tid.clone(), Token {
        creator: tx.sender.to_string(), name: name.to_string(), symbol: symbol.to_string(), decimals: dec,
        supply, max_supply, mintable, uri: uri.to_string(), created: tx.block_index,
    });
    if supply > 0 {
        st.add_bal(&tid, tx.sender, supply);
    }
    Ok(())
}

fn token_transfer(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["asset", "to", "amount"], &[]) {
        bad!("Invalid token_transfer payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.tokens.contains_key(a) => a.to_string(),
        _ => bad!("Token not found"),
    };
    let to = text(d, "to");
    if !valid_holder(to) || to == Some(tx.sender) {
        bad!("Invalid token recipient");
    }
    let amt = match int(d, "amount") {
        Some(a) if a > 0 => a,
        _ => bad!("Invalid amount"),
    };
    if st.bal(&asset, tx.sender) < amt {
        bad!("Insufficient token balance");
    }
    st.add_bal(&asset, tx.sender, -amt);
    st.add_bal(&asset, to.unwrap(), amt);
    Ok(())
}

fn token_mint(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["asset", "to", "amount"], &[]) {
        bad!("Invalid token_mint payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.tokens.contains_key(a) => a.to_string(),
        _ => bad!("Token not found"),
    };
    let tok = st.tokens[&asset].clone();
    if tok.creator != tx.sender {
        bad!("Only the creator can mint");
    }
    if !tok.mintable {
        bad!("Token is not mintable");
    }
    let to = text(d, "to");
    if !valid_holder(to) {
        bad!("Invalid token recipient");
    }
    let amt = match int(d, "amount") {
        Some(a) if a > 0 && tok.supply + a <= tok.max_supply => a,
        _ => bad!("Invalid amount (above max_supply or not positive)"),
    };
    st.tokens.get_mut(&asset).unwrap().supply += amt;
    st.add_bal(&asset, to.unwrap(), amt);
    Ok(())
}

fn token_burn(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["asset", "amount"], &[]) {
        bad!("Invalid token_burn payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.tokens.contains_key(a) => a.to_string(),
        _ => bad!("Token not found"),
    };
    let amt = match int(d, "amount") {
        Some(a) if a > 0 && st.bal(&asset, tx.sender) >= a => a,
        _ => bad!("Invalid amount or insufficient token balance"),
    };
    let tok = st.tokens.get_mut(&asset).unwrap();
    tok.supply -= amt;
    if !tok.mintable {
        tok.max_supply = tok.supply; // a fixed-supply token stays fixed (max_supply == supply)
    }
    st.add_bal(&asset, tx.sender, -amt);
    Ok(())
}

// -- collection / item actions ---------------------------------------------------------------------------------

fn create_collection(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["name", "symbol"], &["max_supply", "royalty_bps", "mintable", "base_uri", "provenance"]) {
        bad!("Invalid collection_create payload");
    }
    let name = match text(d, "name") {
        Some(n) if valid_name(n) => n,
        _ => bad!("Invalid collection name"),
    };
    let symbol = match text(d, "symbol") {
        Some(s) if valid_symbol(s) => s,
        _ => bad!("Invalid collection symbol (1-8 characters A-Z, 0-9)"),
    };
    if reserved_problem(name, symbol) {
        bad!("Name or symbol is reserved");
    }
    let max_supply = if d.contains_key("max_supply") {
        match int(d, "max_supply") {
            Some(v) if (1..=MAX_COLLECTION_SUPPLY).contains(&v) => v,
            _ => bad!("Invalid max_supply"),
        }
    } else {
        MAX_COLLECTION_SUPPLY
    };
    let royalty = if d.contains_key("royalty_bps") {
        match int(d, "royalty_bps") {
            Some(v) if (0..=MAX_ROYALTY_BPS).contains(&v) => v,
            _ => bad!("Invalid royalty_bps"),
        }
    } else {
        0
    };
    let mintable = if d.contains_key("mintable") {
        match flag(d, "mintable") {
            Some(b) => b,
            None => bad!("mintable must be true or false"),
        }
    } else {
        true
    };
    let base_uri = if d.contains_key("base_uri") {
        match text(d, "base_uri") {
            Some(u) if u.is_empty() || valid_uri(u) => u,
            _ => bad!("Invalid base_uri"),
        }
    } else {
        ""
    };
    let provenance = if d.contains_key("provenance") {
        match text(d, "provenance") {
            Some(h) if h.is_empty() || valid_sha256(h) => h,
            _ => bad!("Invalid provenance"),
        }
    } else {
        ""
    };
    if count_where(&st.collections, |c| c.creator == tx.sender) >= MAX_COLLECTIONS_PER_CREATOR {
        bad!("Collection limit per creator reached");
    }
    let cid = next_id(tx);
    if st.collections.contains_key(&cid) {
        bad!("Collection id collision");
    }
    st.collections.insert(cid, Collection {
        creator: tx.sender.to_string(), name: name.to_string(), symbol: symbol.to_string(), max_supply, minted: 0,
        royalty_bps: royalty, mintable, base_uri: base_uri.to_string(), created: tx.block_index,
        provenance: provenance.to_string(), sale: None,
    });
    Ok(())
}

fn item_mint(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["collection", "to", "uri"], &["sha256"]) {
        bad!("Invalid item_mint payload");
    }
    let cid = match text(d, "collection") {
        Some(c) if st.collections.contains_key(c) => c.to_string(),
        _ => bad!("Collection not found"),
    };
    let col = st.collections[&cid].clone();
    if col.creator != tx.sender {
        bad!("Only the creator can mint");
    }
    if !col.mintable {
        bad!("Collection is closed");
    }
    if col.minted >= col.max_supply {
        bad!("Collection is fully minted");
    }
    let to = text(d, "to");
    if !valid_holder(to) {
        bad!("Invalid item recipient");
    }
    let uri = match text(d, "uri") {
        Some(u) if valid_uri(u) => u,
        _ => bad!("Invalid uri"),
    };
    let digest = if d.contains_key("sha256") {
        match text(d, "sha256") {
            Some(h) if h.is_empty() || valid_sha256(h) => h,
            _ => bad!("Invalid sha256"),
        }
    } else {
        ""
    };
    let minted = col.minted + 1;
    st.collections.get_mut(&cid).unwrap().minted = minted;
    st.items.insert(format!("{cid}:{minted}"), Item { owner: to.unwrap().to_string(), uri: uri.to_string(), sha256: digest.to_string() });
    Ok(())
}

/// The list under `key`: 1..MAX_BATCH_ITEMS objects (`assets._batch`).
fn batch<'a>(d: &'a M, key: &str) -> Option<Vec<&'a M>> {
    match d.get(key) {
        Some(PyJson::Arr(v)) if (1..=MAX_BATCH_ITEMS).contains(&v.len()) => v.iter().map(|e| e.as_obj()).collect(),
        _ => None,
    }
}

fn item_mint_batch(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["collection", "items"], &[]) {
        bad!("Invalid item_mint_batch payload");
    }
    let entries = match batch(d, "items") {
        Some(e) => e,
        None => bad!(format!("items must be a list of 1-{MAX_BATCH_ITEMS} objects")),
    };
    let cid = match text(d, "collection") {
        Some(c) if st.collections.contains_key(c) => c.to_string(),
        _ => bad!("Collection not found"),
    };
    let col = st.collections[&cid].clone();
    if col.creator != tx.sender {
        bad!("Only the creator can mint");
    }
    if !col.mintable {
        bad!("Collection is closed");
    }
    if col.minted + entries.len() as i128 > col.max_supply {
        bad!("Not enough items left in the collection");
    }
    let mut new_items = Vec::with_capacity(entries.len());
    for e in &entries {
        if !check_keys(e, &["to", "uri"], &["sha256"]) {
            bad!("Invalid item_mint_batch entry");
        }
        let to = text(e, "to");
        if !valid_holder(to) {
            bad!("Invalid item recipient");
        }
        let uri = match text(e, "uri") {
            Some(u) if valid_uri(u) => u,
            _ => bad!("Invalid uri"),
        };
        let digest = if e.contains_key("sha256") {
            match text(e, "sha256") {
                Some(h) if h.is_empty() || valid_sha256(h) => h,
                _ => bad!("Invalid sha256"),
            }
        } else {
            ""
        };
        new_items.push(Item { owner: to.unwrap().to_string(), uri: uri.to_string(), sha256: digest.to_string() });
    }
    let mut minted = col.minted;
    for it in new_items {
        minted += 1;
        st.items.insert(format!("{cid}:{minted}"), it);
    }
    st.collections.get_mut(&cid).unwrap().minted = minted;
    Ok(())
}

fn item_transfer_batch(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["items"], &[]) {
        bad!("Invalid item_transfer_batch payload");
    }
    let entries = match batch(d, "items") {
        Some(e) => e,
        None => bad!(format!("items must be a list of 1-{MAX_BATCH_ITEMS} objects")),
    };
    let mut moves: Vec<(String, String)> = Vec::with_capacity(entries.len());
    for e in &entries {
        if !check_keys(e, &["collection", "token", "to"], &[]) {
            bad!("Invalid item_transfer_batch entry");
        }
        let (key, owner) = match find_item(st, e) {
            Some((k, it)) => (k, it.owner.clone()),
            None => bad!("Item not found"),
        };
        if owner != tx.sender {
            bad!("Not your item");
        }
        let to = text(e, "to");
        if !valid_holder(to) || to == Some(tx.sender) {
            bad!("Invalid item recipient");
        }
        if moves.iter().any(|(k, _)| *k == key) {
            bad!("The same item appears twice");
        }
        moves.push((key, to.unwrap().to_string()));
    }
    for (key, to) in moves {
        st.items.get_mut(&key).unwrap().owner = to;
    }
    Ok(())
}

fn token_multisend(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["asset", "outputs"], &[]) {
        bad!("Invalid token_multisend payload");
    }
    let asset = match text(d, "asset") {
        Some(a) if st.tokens.contains_key(a) => a.to_string(),
        _ => bad!("Token not found"),
    };
    let outs = match batch(d, "outputs") {
        Some(o) => o,
        None => bad!(format!("outputs must be a list of 1-{MAX_BATCH_ITEMS} objects")),
    };
    let mut pays: Vec<(String, i128)> = Vec::with_capacity(outs.len());
    let mut total: i128 = 0;
    for o in &outs {
        if !check_keys(o, &["to", "amount"], &[]) {
            bad!("Invalid token_multisend output");
        }
        let to = text(o, "to");
        if !valid_holder(to) || to == Some(tx.sender) {
            bad!("Invalid token recipient");
        }
        let amt = match int(o, "amount") {
            Some(a) if a > 0 && a <= MAX_TOKEN_SUPPLY => a,
            _ => bad!("Invalid amount"),
        };
        total += amt; // at most 100 x 10^30 < i128::MAX
        pays.push((to.unwrap().to_string(), amt));
    }
    if st.bal(&asset, tx.sender) < total {
        bad!("Insufficient token balance");
    }
    st.add_bal(&asset, tx.sender, -total);
    for (to, amt) in pays {
        st.add_bal(&asset, &to, amt);
    }
    Ok(())
}

fn collection_sale(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    const SALE: [&str; 5] = ["price", "start", "end", "per_address", "per_tx"];
    let opening = match flag(d, "open") {
        Some(true) => {
            if !check_keys(d, &["collection", "open", "price", "start", "end", "per_address", "per_tx"], &["allowlist"]) {
                bad!("Invalid collection_sale payload");
            }
            true
        }
        Some(false) => {
            if !check_keys(d, &["collection", "open"], &[]) {
                bad!("Invalid collection_sale payload");
            }
            false
        }
        None => bad!("open must be true or false"),
    };
    let cid = match text(d, "collection") {
        Some(c) if st.collections.contains_key(c) => c.to_string(),
        _ => bad!("Collection not found"),
    };
    let col = st.collections[&cid].clone();
    if col.creator != tx.sender {
        bad!("Only the creator can open or close a public mint");
    }
    if !opening {
        if col.sale.is_none() {
            bad!("The collection has no public mint");
        }
        st.collections.get_mut(&cid).unwrap().sale = None;
        return Ok(());
    }
    if !col.mintable {
        bad!("Collection is closed");
    }
    if col.base_uri.is_empty() {
        bad!("A public mint needs the collection's base_uri (item n gets base_uri + n + .json)");
    }
    let mut v = [0i128; 5];
    for (i, k) in SALE.iter().enumerate() {
        v[i] = match int(d, k) {
            Some(x) => x,
            None => bad!("Sale values must be integers"),
        };
    }
    let [price, start, end, per_addr, per_tx] = v;
    if !(0..=tx.max_supply).contains(&price) {
        bad!("Invalid price");
    }
    if start < 0 || !(end == 0 || (end > start && end > tx.block_index)) {
        bad!("Invalid start / end height");
    }
    if !(0..=MAX_COLLECTION_SUPPLY).contains(&per_addr) {
        bad!("Invalid per_address limit");
    }
    if !(1..=MAX_MINT_PER_TX).contains(&per_tx) {
        bad!(format!("per_tx must be 1-{MAX_MINT_PER_TX}"));
    }
    let allowlist = match d.get("allowlist") {
        None => String::new(),
        Some(PyJson::Str(a)) if a.is_empty() || is_hex64(a) => a.clone(),
        _ => bad!("allowlist must be a Merkle root (64 lower-case hex) or empty"),
    };
    st.collections.get_mut(&cid).unwrap().sale = Some(Sale { price, start, end, per_address: per_addr, per_tx, allowlist });
    Ok(())
}

/// ART a public_mint carries: price x qty (`assets.public_mint_amount`).
fn public_mint_amount(st: &AssetState, d: &M) -> Option<i128> {
    let qty = int(d, "qty")?;
    if !(1..=MAX_MINT_PER_TX).contains(&qty) {
        return None;
    }
    let sale = st.collections.get(text(d, "collection")?)?.sale.as_ref()?;
    Some(sale.price * qty) // price <= max supply, qty <= 20: no overflow
}

fn is_hex64(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Root a proof leads to from `addr`'s allowlist leaf (`assets.allowlist_root_from`); None = malformed proof.
fn allowlist_root_from(addr: &str, proof: Option<&PyJson>) -> Option<String> {
    let list = match proof {
        None => Vec::new(),
        Some(PyJson::Arr(v)) if v.len() <= MAX_ALLOWLIST_PROOF => v.clone(),
        Some(_) => return None,
    };
    let mut node = artcoin_crypto::sha256(format!("artcoin-allowlist:{addr}").as_bytes()).to_vec();
    for e in &list {
        let h = e.as_str().filter(|x| is_hex64(x))?;
        let sib: Vec<u8> = (0..32).map(|i| u8::from_str_radix(&h[2 * i..2 * i + 2], 16).unwrap()).collect();
        let (a, b) = if node <= sib { (node.clone(), sib) } else { (sib, node.clone()) };
        node = artcoin_crypto::sha256(&[a, b].concat()).to_vec();
    }
    Some(node.iter().map(|b| format!("{b:02x}")).collect())
}

fn public_mint(st: &mut AssetState, tx: &Tx, d: &M, out: &mut Out) -> R {
    if !check_keys(d, &["collection", "qty"], &["proof"]) {
        bad!("Invalid public_mint payload");
    }
    let cid = match text(d, "collection") {
        Some(c) if st.collections.contains_key(c) => c.to_string(),
        _ => bad!("Collection not found"),
    };
    let col = st.collections[&cid].clone();
    let sale = match &col.sale {
        Some(s) => s.clone(),
        None => bad!("The collection has no public mint"),
    };
    let qty = int(d, "qty").unwrap_or(0);
    if !col.mintable {
        bad!("Collection is closed");
    }
    if tx.block_index < sale.start {
        bad!("The public mint has not started");
    }
    if sale.end != 0 && tx.block_index >= sale.end {
        bad!("The public mint has ended");
    }
    if !(1..=sale.per_tx).contains(&qty) {
        bad!(format!("qty must be 1-{}", sale.per_tx));
    }
    if !sale.allowlist.is_empty() && allowlist_root_from(tx.sender, d.get("proof")).as_deref() != Some(sale.allowlist.as_str()) {
        bad!("Not on the allowlist of this mint");
    }
    if col.minted + qty > col.max_supply {
        bad!("Not enough items left in the collection");
    }
    let mkey = format!("{cid}:{}", tx.sender);
    let had = st.pmints.get(&mkey).copied().unwrap_or(0);
    if sale.per_address != 0 && had + qty > sale.per_address {
        bad!("Mint limit per address reached");
    }
    let mut minted = col.minted;
    for _ in 0..qty {
        minted += 1;
        st.items.insert(format!("{cid}:{minted}"), Item {
            owner: tx.sender.to_string(), uri: format!("{}{minted}.json", col.base_uri), sha256: String::new(),
        });
    }
    st.collections.get_mut(&cid).unwrap().minted = minted;
    st.pmints.insert(mkey, had + qty);
    pay(out, tx, &col.creator, tx.amount); // all of it to the creator (no protocol fee)
    Ok(())
}

/// (key, record) of the item named by `collection` + `token` in memo `d`.
pub fn find_item<'a>(st: &'a AssetState, d: &M) -> Option<(String, &'a Item)> {
    let col = text(d, "collection")?;
    let tok = int(d, "token")?;
    if tok <= 0 {
        return None;
    }
    let key = format!("{col}:{tok}");
    st.items.get(&key).map(|it| (key, it))
}

fn item_transfer(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["collection", "token", "to"], &[]) {
        bad!("Invalid item_transfer payload");
    }
    let (key, owner) = match find_item(st, d) {
        Some((k, it)) => (k, it.owner.clone()),
        None => bad!("Item not found"),
    };
    if owner != tx.sender {
        bad!("Not your item");
    }
    let to = text(d, "to");
    if !valid_holder(to) || to == Some(tx.sender) {
        bad!("Invalid item recipient");
    }
    st.items.get_mut(&key).unwrap().owner = to.unwrap().to_string();
    Ok(())
}

fn item_burn(st: &mut AssetState, tx: &Tx, d: &M) -> R {
    if !check_keys(d, &["collection", "token"], &[]) {
        bad!("Invalid item_burn payload");
    }
    let (key, owner) = match find_item(st, d) {
        Some((k, it)) => (k, it.owner.clone()),
        None => bad!("Item not found"),
    };
    if owner != tx.sender {
        bad!("Not your item");
    }
    st.items.remove(&key);
    Ok(())
}

// -- dispatcher ----------------------------------------------------------------------------------------------------

/// Artoshi that asset action `t` must carry (`assets.required_amount`). `None` = payload invalid.
pub fn required_amount(st: &AssetState, max_supply: i128, t: &str, d: Option<&M>) -> Option<i128> {
    let d = d?;
    Some(match t {
        "token_create" => TOKEN_CREATE_FEE,
        "collection_create" => COLLECTION_CREATE_FEE,
        "item_mint" | "item_mint_batch" => ITEM_MINT_FEE,
        "public_mint" => return public_mint_amount(st, d),
        "name_register" | "name_renew" => return names::name_amount(d),
        t if vaults::TYPES.contains(&t) => return vaults::vault_amount(t, d, max_supply),
        "shield_deposit" => return shield::deposit_amount(d),
        "spool_deposit" => return spool::deposit_amount(st, d),
        "listing_buy" => return market::buy_amount(st, d),
        "auction_bid" => return market::bid_amount(d),
        "order_place" => return orderbook::place_amount(st, d),
        "pool_create" | "pool_add" => return amm::art_in(d, max_supply),
        "pool_swap" => return amm::swap_amount(d, max_supply),
        _ => 0,
    })
}

/// Validate and apply one asset action. `Err` leaves no promise about partial changes: the caller discards the
/// scratch ledger (a block with one invalid transaction is invalid as a whole).
pub fn apply(st: &mut AssetState, tx: &Tx, t: &str, d: &M, out: &mut Out) -> R {
    match t {
        "shield_deposit" => shield::shield_deposit(st, tx, d),
        "shield_withdraw" => shield::shield_withdraw(st, tx, d, out),
        "spool_deposit" => spool::spool_deposit(st, tx, d),
        "spool_withdraw" => spool::spool_withdraw(st, tx, d, out),
        "spool_transfer" => spool::spool_transfer(st, tx, d),
        "token_create" => create_token(st, tx, d),
        "token_transfer" => token_transfer(st, tx, d),
        "token_mint" => token_mint(st, tx, d),
        "token_burn" => token_burn(st, tx, d),
        "collection_create" => create_collection(st, tx, d),
        "item_mint" => item_mint(st, tx, d),
        "item_transfer" => item_transfer(st, tx, d),
        "item_burn" => item_burn(st, tx, d),
        "listing_create" => market::listing_create(st, tx, d, out),
        "listing_cancel" => market::listing_cancel(st, tx, d, out),
        "listing_buy" => market::listing_buy(st, tx, d, out),
        "auction_create" => market::auction_create(st, tx, d, out),
        "auction_bid" => market::auction_bid(st, tx, d, out),
        "auction_settle" => market::auction_settle(st, tx, d, out),
        "auction_cancel" => market::auction_cancel(st, tx, d, out),
        "order_place" => orderbook::order_place(st, tx, d, out),
        "order_cancel" => orderbook::order_cancel(st, tx, d, out),
        "pool_create" => amm::pool_create(st, tx, d),
        "pool_add" => amm::pool_add(st, tx, d, out),
        "pool_remove" => amm::pool_remove(st, tx, d, out),
        "pool_swap" => amm::pool_swap(st, tx, d, out),
        "collection_sale" => collection_sale(st, tx, d),
        "public_mint" => public_mint(st, tx, d, out),
        "item_mint_batch" => item_mint_batch(st, tx, d),
        "item_transfer_batch" => item_transfer_batch(st, tx, d),
        "token_multisend" => token_multisend(st, tx, d),
        t if vaults::TYPES.contains(&t) => vaults::apply(st, tx, t, d, out),
        "name_register" => names::name_register(st, tx, d, out),
        "name_renew" => names::name_renew(st, tx, d, out),
        "name_transfer" => names::name_transfer(st, tx, d),
        "name_set_primary" => names::name_set_primary(st, tx, d),
        _ => bad!(format!("Unknown action {t:?}")),
    }
}
