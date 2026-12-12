// Builders for every transaction type. Each returns an unsigned action { tx_type, recipient, amount, memo } that
// signTransaction / ArtcoinClient.send turn into a transaction. Amounts are INTEGER ARTOSHI (use toArtoshi("1.5")),
// token quantities are integer base units. Payload rules: docs/21-assets.md and artcoin/core/*.py.
import { canonicalJson, ZERO_ADDRESS } from './tx.js';
import { isValidAddress } from './crypto.js';
import { toInt } from './units.js';

const ART = 100000000;
export const VALIDATOR_BURN = 10 * ART;
export const GOV_DEPOSIT = 100 * ART;
export const MAX_BATCH_ITEMS = 100;
export const MAX_FILLS_PER_ORDER = 20;
export const MIN_TX_AMOUNT = 10000;     // a plain transfer moves at least 0.0001 ART (dust protection)
export const ARTNAME_SUFFIX = '.art';

const act = (tx_type, payload, amount = 0, recipient = ZERO_ADDRESS) => ({
  tx_type, recipient, amount: toInt(amount),
  memo: payload === '' || payload === undefined ? '' : typeof payload === 'string' ? payload : canonicalJson(payload),
});
const addr = (a, what = 'address') => {
  if (!isValidAddress(a)) throw new Error(`Invalid ${what}: ${a}`);
  return a;
};
// integers inside a memo: token quantities may reach 10^30 units, beyond a JS Number, so large ones stay BigInt
// (canonicalJson writes them as plain JSON numbers, which the node reads as Python ints)
const int = (v, what = 'amount') => {
  let b;
  try { b = typeof v === 'bigint' ? v : BigInt(typeof v === 'number' && !Number.isInteger(v) ? NaN : String(v)); }
  catch (e) { throw new Error(`${what} must be an integer`); }
  if (b < 0n) throw new Error(`${what} cannot be negative`);
  return b <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(b) : b;
};
const opt = (o) => Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined));
const batch = (list, what) => {
  if (!Array.isArray(list) || list.length < 1 || list.length > MAX_BATCH_ITEMS) {
    throw new Error(`${what} needs 1..${MAX_BATCH_ITEMS} entries (split bigger batches)`);
  }
  return list;
};

/** "alice.art" -> "alice" (names are stored without the suffix) */
export const bareName = (n) => String(n).trim().toLowerCase().replace(/\.art$/, '');

/** Yearly ArtName price in artoshi: 3 chars 10 ART, 4 chars 7, 5 chars 5, 6+ chars 3. */
export function artNamePrice(name, years = 1) {
  const n = bareName(name);
  if (!/^[a-z0-9-]{3,32}$/.test(n) || n.startsWith('-') || n.endsWith('-')) throw new Error(`Invalid ArtName: ${name}`);
  if (!Number.isInteger(years) || years < 1 || years > 10) throw new Error('years must be 1..10');
  const perYear = { 3: 10, 4: 7, 5: 5 }[n.length] ?? 3;
  return perYear * ART * years;
}

export const actions = {
  // ---- ART ----
  transfer(to, amount, memo = '') {
    const a = int(amount);
    if (a < MIN_TX_AMOUNT) throw new Error(`A transfer moves at least ${MIN_TX_AMOUNT} artoshi (0.0001 ART)`);
    return { tx_type: 'transfer', recipient: addr(to, 'recipient'), amount: a, memo };
  },
  /** Many ART payments in one transaction: outputs [{to, amount}] (up to 100). */
  artMultisend(outputs) {
    const outs = batch(outputs, 'art_multisend').map((o) => ({ to: addr(o.to), amount: int(o.amount) }));
    return act('art_multisend', { outputs: outs }, outs.reduce((s, o) => s + o.amount, 0));
  },

  // ---- ArtNFTs (mined) and validators ----
  nftTransfer: (to, nftId) => act('nft_transfer', String(nftId), 0, addr(to, 'recipient')),
  nftMerge: (nftIds, burn) => act('nft_merge', { nfts: [...nftIds] }, burn),
  validatorRegister: ({ burn, lock, name = '' }) => act('validator_register', { burn: [...burn], lock: [...lock], name }, VALIDATOR_BURN),
  validatorSetName: (name) => act('validator_set_name', String(name)),
  validatorExit: () => act('validator_exit', ''),
  validatorCommission: (bps) => act('validator_commission', { bps: int(bps, 'bps') }),
  stake: (validator, amount) => act('stake', { validator: addr(validator, 'validator'), amount: int(amount) }),
  unstake: (validator, amount) => act('unstake', { validator: addr(validator, 'validator'), amount: int(amount) }),
  claim: () => act('claim', ''),
  govProposeText: (title, text = '') => act('gov_propose', { kind: 'text', title, text }, GOV_DEPOSIT),
  govProposeFeature: (feature, action, title) => act('gov_propose', { kind: 'feature', feature, action, title }, GOV_DEPOSIT),
  govVote: (prop, choice) => act('gov_vote', { prop, choice }),

  // ---- ArtNames ----
  nameRegister: (name, years = 1) => act('name_register', { name: bareName(name), years }, artNamePrice(name, years)),
  nameRenew: (name, years = 1) => act('name_renew', { name: bareName(name), years }, artNamePrice(name, years)),
  nameTransfer: (name, to) => act('name_transfer', { name: bareName(name), to: addr(to) }),
  nameSetPrimary: (name) => act('name_set_primary', { name: bareName(name) }),

  // ---- fair mint (rules v11, docs/21-assets.md section 2b): anyone mints the token in fixed lots ----
  /**
   * Deploy a fair-mint token. per_mint = units per lot, mints = number of lots, price = artoshi per lot (0 = free, paid to
   * the creator less 1 % to the validator pool). Optional: premine (units to the creator, locked until premine_unlock if
   * set), pool_tokens + pool_bps (a reserve and a share of every mint that open a pool with locked liquidity when the
   * mint ends). premine + pool_tokens <= 50 % of the total supply.
   */
  fairCreate: ({ name, symbol, decimals = 0, per_mint, mints, price = 0, per_tx = 1, per_block = 10, per_address = 0,
                 start = 0, end = 0, uri, premine, premine_unlock, pool_tokens, pool_bps }) =>
    act('token_fair_create', opt({
      name, symbol, decimals: int(decimals, 'decimals'), per_mint: int(per_mint, 'per_mint'), mints: int(mints, 'mints'),
      price: int(price, 'price'), per_tx: int(per_tx, 'per_tx'), per_block: int(per_block, 'per_block'),
      per_address: int(per_address, 'per_address'), start: int(start, 'start'), end: int(end, 'end'), uri,
      premine: premine === undefined ? undefined : int(premine, 'premine'),
      premine_unlock: premine_unlock === undefined ? undefined : int(premine_unlock, 'premine_unlock'),
      pool_tokens: pool_tokens === undefined ? undefined : int(pool_tokens, 'pool_tokens'),
      pool_bps: pool_bps === undefined ? undefined : int(pool_bps, 'pool_bps'),
    })),
  /** Mint `qty` lots; `price` = the token's price per lot (GET /fair/<token>), paid in the same transaction. */
  fairMint: ({ asset, qty = 1, price = 0 }) => act('token_fair_mint', { asset, qty: int(qty, 'qty') }, int(price) * int(qty)),
  /** Anyone: end a fair mint whose end height has passed (opens its pool, if it has a reserve). */
  fairClose: (asset) => act('token_fair_close', { asset }),
  /** The creator: release a locked premine once its unlock height is reached. */
  fairUnlock: (asset) => act('token_fair_unlock', { asset }),

  // ---- tokens ----
  tokenCreate: ({ name, symbol, decimals, supply, mintable = false, max_supply, uri }) =>
    act('token_create', opt({ name, symbol, decimals: int(decimals, 'decimals'), supply: int(supply, 'supply'), mintable,
                             max_supply: max_supply === undefined ? undefined : int(max_supply, 'max_supply'), uri })),
  tokenTransfer: (asset, to, amount) => act('token_transfer', { asset, to: addr(to), amount: int(amount) }),
  tokenMint: (asset, to, amount) => act('token_mint', { asset, to: addr(to), amount: int(amount) }),
  tokenBurn: (asset, amount) => act('token_burn', { asset, amount: int(amount) }),
  tokenMultisend: (asset, outputs) => act('token_multisend', {
    asset, outputs: batch(outputs, 'token_multisend').map((o) => ({ to: addr(o.to), amount: int(o.amount) })) }),

  // ---- NFT collections ----
  collectionCreate: ({ name, symbol, max_supply, royalty_bps, mintable, base_uri, provenance }) =>
    act('collection_create', opt({ name, symbol, max_supply, royalty_bps, mintable, base_uri, provenance })),
  itemMint: ({ collection, to, uri, sha256 }) => act('item_mint', opt({ collection, to: addr(to), uri, sha256 })),
  itemMintBatch: (collection, items) => act('item_mint_batch', {
    collection, items: batch(items, 'item_mint_batch').map((e) => opt({ to: addr(e.to), uri: e.uri, sha256: e.sha256 })) }),
  itemTransfer: (collection, token, to) => act('item_transfer', { collection, token: int(token, 'token'), to: addr(to) }),
  itemTransferBatch: (items) => act('item_transfer_batch', {
    items: batch(items, 'item_transfer_batch').map((e) => ({ collection: e.collection, token: int(e.token, 'token'), to: addr(e.to) })) }),
  itemBurn: (collection, token) => act('item_burn', { collection, token: int(token, 'token') }),
  /** Open a public sale: price per item (artoshi), blocks start..end, limits; allowlist = Merkle root (hex) or omitted. */
  collectionSaleOpen: ({ collection, price, start, end, per_address, per_tx, allowlist }) =>
    act('collection_sale', opt({ collection, open: true, price: int(price), start, end, per_address, per_tx, allowlist })),
  collectionSaleClose: (collection) => act('collection_sale', { collection, open: false }),
  /** price = the sale price per item; ArtcoinClient.actions.publicMint reads it from the node for you. */
  publicMint: ({ collection, qty, price, proof }) => act('public_mint', opt({ collection, qty, proof }), int(price) * qty),

  // ---- marketplace ----
  /** what: {collection, token} | {asset, qty} | {nft} | {name, expires}. price in artoshi. */
  listingCreate: (what, price, expires) => {
    const kind = what.nft !== undefined ? 'artnft' : what.name !== undefined ? 'name' : what.asset !== undefined ? 'token' : 'item';
    const w = { ...what };
    if (kind === 'name') w.name = bareName(w.name);
    return act('listing_create', opt({ kind, ...w, price: int(price), expires: expires ?? w.expires }));
  },
  listingCancel: (listing) => act('listing_cancel', { listing }),
  /** price = the listing's price; ArtcoinClient.actions.listingBuy reads it from the node for you. */
  listingBuy: (listing, price) => act('listing_buy', { listing }, price),
  /** what: {collection, token} | {nft} | {name}. reserve artoshi, duration blocks. */
  auctionCreate: (what, { reserve, duration, min_increment_bps }) =>
    act('auction_create', { ...(what.name !== undefined ? { name: bareName(what.name) } : what), reserve: int(reserve), duration, min_increment_bps }),
  auctionBid: (auction, amount) => act('auction_bid', { auction, amount: int(amount) }, amount),
  auctionSettle: (auction) => act('auction_settle', { auction }),
  auctionCancel: (auction) => act('auction_cancel', { auction }),

  // ---- order book ----
  /** price = artoshi per whole token, qty = base units. decimals = the token's decimals (needed for a buy's escrow). */
  orderPlace: ({ asset, side, price, qty, expires, tif }, decimals) => {
    let amount = 0;
    if (side === 'buy') {
      if (!Number.isInteger(decimals)) throw new Error('A buy order needs the token decimals');
      const unit = 10n ** BigInt(decimals), q = BigInt(int(qty)) * BigInt(int(price));
      amount = (q + unit - 1n) / unit + BigInt(MAX_FILLS_PER_ORDER);
    }
    return act('order_place', opt({ asset, side, price: int(price), qty: int(qty), expires, tif }), amount);
  },
  orderCancel: (order) => act('order_cancel', { order }),

  // ---- AMM pools ----
  poolCreate: ({ asset, token_amount, art }) => act('pool_create', { asset, token_amount: int(token_amount), art: int(art) }, art),
  poolAdd: ({ asset, token_amount, art, min_lp = 0 }) => act('pool_add', { asset, token_amount: int(token_amount), art: int(art), min_lp: int(min_lp) }, art),
  poolRemove: ({ asset, lp, min_token = 0, min_art = 0 }) => act('pool_remove', { asset, lp: int(lp), min_token: int(min_token), min_art: int(min_art) }),
  /** dir "buy": pay amount_in ART for tokens. dir "sell": pay amount_in tokens for ART. */
  poolSwap: ({ asset, dir, amount_in, min_out = 0 }) =>
    act('pool_swap', { asset, dir, amount_in: int(amount_in), min_out: int(min_out) }, dir === 'buy' ? amount_in : 0),

  // ---- vaults: multisig, vesting locks, HTLCs (asset "" or omitted = ART) ----
  msigCreate: (owners, threshold) => act('msig_create', { owners: owners.map((o) => addr(o, 'owner')), threshold }),
  msigDeposit: (msig, amount, asset) => act('msig_deposit', opt({ msig, amount: int(amount), asset }), asset ? 0 : amount),
  msigPropose: (msig, to, amount, asset) => act('msig_propose', opt({ msig, to: addr(to), amount: int(amount), asset })),
  msigApprove: (proposal) => act('msig_approve', { proposal }),
  msigCancel: (proposal) => act('msig_cancel', { proposal }),
  lockCreate: ({ to, amount, start, end, cliff, asset }) =>
    act('lock_create', opt({ to: addr(to), amount: int(amount), start, end, cliff, asset }), asset ? 0 : amount),
  lockClaim: (lock) => act('lock_claim', { lock }),
  /** hash = sha256(preimage) as hex; timeout = block height after which the sender may refund. */
  htlcCreate: ({ to, amount, hash, timeout, asset }) =>
    act('htlc_create', opt({ to: addr(to), amount: int(amount), hash, timeout, asset }), asset ? 0 : amount),
  htlcClaim: (htlc, preimage) => act('htlc_claim', { htlc, preimage }),
  htlcRefund: (htlc) => act('htlc_refund', { htlc }),
};

/** Actions that may carry an app fee (`assets.APP_FEE_TYPES`). */
export const APP_FEE_TYPES = [
  'token_create', 'token_fair_create', 'token_fair_mint', 'collection_create', 'item_mint', 'item_mint_batch',
  'public_mint', 'listing_create', 'listing_buy', 'auction_create', 'auction_bid', 'order_place',
  'pool_create', 'pool_add', 'pool_swap', 'name_register', 'name_renew',
];
export const APP_FEE_MAX = 1000 * ART;

/**
 * Add an app fee to an action: `amount` artoshi to `to` (your app's address), paid in the same transaction and shown
 * to the user in the wallet's approval window. Rules v11 (testnet from block 20,000, mainnet with the assets).
 *   client.send(withAppFee(actions.fairMint({ asset, qty: 2, price }), { to: APP, amount: 5_000_000 }))
 */
export function withAppFee(action, { to, amount }) {
  if (!APP_FEE_TYPES.includes(action.tx_type)) throw new Error(`${action.tx_type} cannot carry an app fee`);
  const a = int(amount, 'app fee');
  if (a < 1 || a > APP_FEE_MAX) throw new Error('The app fee must be 1 artoshi to 1,000 ART');
  const memo = JSON.parse(action.memo);
  memo.app_fee = { to: addr(to, 'app fee recipient'), amount: a };
  return { ...action, amount: toInt(action.amount) + a, memo: canonicalJson(memo) };
}

/** Every tx_type the builders cover (shield and staking-pool privacy actions need ring signatures: use the wallet). */
export const SUPPORTED_TX_TYPES = [
  'transfer', 'art_multisend', 'nft_transfer', 'nft_merge', 'validator_register', 'validator_set_name', 'validator_exit',
  'validator_commission', 'stake', 'unstake', 'claim', 'gov_propose', 'gov_vote', 'name_register', 'name_renew',
  'name_transfer', 'name_set_primary', 'token_create', 'token_transfer', 'token_mint', 'token_burn', 'token_multisend',
  'collection_create', 'item_mint', 'item_mint_batch', 'item_transfer', 'item_transfer_batch', 'item_burn',
  'collection_sale', 'public_mint', 'listing_create', 'listing_cancel', 'listing_buy', 'auction_create', 'auction_bid',
  'auction_settle', 'auction_cancel', 'order_place', 'order_cancel', 'pool_create', 'pool_add', 'pool_remove',
  'pool_swap', 'msig_create', 'msig_deposit', 'msig_propose', 'msig_approve', 'msig_cancel', 'lock_create',
  'lock_claim', 'htlc_create', 'htlc_claim', 'htlc_refund',
  'token_fair_create', 'token_fair_mint', 'token_fair_close', 'token_fair_unlock',
];
