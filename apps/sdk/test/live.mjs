// The SDK against a real node: node test/live.mjs <node url> <chain id> <funder key, 128 hex>
// Run by test_sdk_live.py (a regtest node that mines a block every second). Prints PASS lines; exits 1 on a failure.
import { createHash } from 'node:crypto';
import { ArtcoinClient, Wallet, actions, withAppFee, toArtoshi, verifyMessage, NodeError } from '../src/index.js';

const [url, chainId, funderKey] = process.argv.slice(2);
const c = new ArtcoinClient({ node: url, network: 'custom', chainId });
const funder = Wallet.fromPrivateKey(funderKey);
const alice = Wallet.generate().wallet, bob = Wallet.generate().wallet;
const wait = { interval: 300, timeout: 60000 };
let failed = 0;
const ok = (cond, what) => { console.log((cond ? 'PASS ' : 'FAIL ') + what); if (!cond) failed++; };
async function run(w, a, label) {
  const r = await c.send(w, a);
  const t = await c.waitFor(r.hash, wait);
  ok(t.tx_type === (await a).tx_type, `${label} confirmed in block ${t.block_idx}`);
  return r;
}

ok(await c.chainId() === chainId, 'chain id');
await run(funder, actions.artMultisend([{ to: alice.address, amount: toArtoshi(100) }, { to: bob.address, amount: toArtoshi(100) }]), 'art_multisend');
ok(await c.balance(alice.address) === toArtoshi(100), 'alice has 100 ART');
await run(alice, actions.transfer(bob.address, toArtoshi('1.25')), 'transfer');
ok(await c.balance(bob.address) === toArtoshi('101.25'), 'bob has 101.25 ART');

// ArtNames
const name = 'sdk' + Math.random().toString(36).slice(2, 8);
await run(alice, actions.nameRegister(name + '.art', 1), 'name_register');
await run(alice, actions.nameSetPrimary(name), 'name_set_primary');
ok(await c.primaryName(alice.address) === name + '.art', 'primary name');
ok(await c.resolveName(name + '.art') === alice.address, 'name resolves');

// tokens
const tok = (await run(alice, actions.tokenCreate({ name: 'Paint', symbol: 'PNT', decimals: 2, supply: 1000000 }), 'token_create')).id;
await run(alice, actions.tokenTransfer(tok, bob.address, 5000), 'token_transfer');
await run(alice, actions.tokenMultisend(tok, [{ to: bob.address, amount: 100 }, { to: funder.address, amount: 7 }]), 'token_multisend');
const bobTok = (await c.assetsOf(bob.address)).tokens.find((t) => t.asset === tok);
ok(bobTok && bobTok.balance === '5100', 'bob holds 5100 PNT units');

// NFTs and the marketplace
const col = (await run(alice, actions.collectionCreate({ name: 'Sketches', symbol: 'SKT', max_supply: 100, mintable: true, base_uri: 'ipfs://sketches/' }), 'collection_create')).id;
await run(alice, actions.itemMintBatch(col, [{ to: alice.address, uri: 'ipfs://a' }, { to: alice.address, uri: 'ipfs://b' }]), 'item_mint_batch');
const items = (await c.get(`/collection/${col}/items`)).items;
ok(items.length === 2, 'two items');
const n0 = items[0].token;
await run(alice, actions.itemTransfer(col, items[1].token, bob.address), 'item_transfer');
const lst = (await run(alice, actions.listingCreate({ collection: col, token: n0 }, toArtoshi(2)), 'listing_create')).id;
await run(bob, c.actions.listingBuy(lst), 'listing_buy (price read from the node)');
ok((await c.item(col, n0)).owner === bob.address, 'bob owns the bought item');
try { await c.send(bob, actions.listingBuy(lst, toArtoshi(2))); ok(false, 'buying a sold listing must fail'); }
catch (e) { ok(e instanceof NodeError, `sold listing refused: ${e.message}`); }

// public sale
const h = (await c.stats()).height;
await run(alice, actions.collectionSaleOpen({ collection: col, price: toArtoshi('0.5'), start: h, end: 0, per_address: 5, per_tx: 5 }), 'collection_sale');
await run(bob, c.actions.publicMint({ collection: col, qty: 3 }), 'public_mint (price read from the node)');
ok((await c.get(`/collection/${col}/items?owner=${bob.address}`)).total === 5, 'bob holds 5 items');

// AMM and order book
await run(alice, actions.poolCreate({ asset: tok, token_amount: 100000, art: toArtoshi(10) }), 'pool_create');
await run(bob, actions.poolSwap({ asset: tok, dir: 'buy', amount_in: toArtoshi(1), min_out: 1 }), 'pool_swap');
await run(alice, actions.orderPlace({ asset: tok, side: 'sell', price: toArtoshi('0.01'), qty: 1000 }), 'order_place sell');
await run(bob, c.actions.orderPlace({ asset: tok, side: 'buy', price: toArtoshi('0.01'), qty: 500 }), 'order_place buy (decimals read from the node)');

// vaults
const secret = 'open sesame', hash = createHash('sha256').update(secret).digest('hex');
const ht = (await run(alice, actions.htlcCreate({ to: bob.address, amount: toArtoshi(1), hash, timeout: h + 500 }), 'htlc_create')).id;
await run(bob, actions.htlcClaim(ht, Buffer.from(secret).toString('hex')), 'htlc_claim').catch(async (e) => {
  await run(bob, actions.htlcClaim(ht, secret), 'htlc_claim');   // preimage as text
});
const ms = (await run(alice, actions.msigCreate([alice.address, bob.address], 2), 'msig_create')).id;
await run(alice, actions.msigDeposit(ms, toArtoshi(3)), 'msig_deposit');
const pr = (await run(alice, actions.msigPropose(ms, funder.address, toArtoshi(1)), 'msig_propose')).id;
await run(bob, actions.msigApprove(pr), 'msig_approve');
const h2 = (await c.stats()).height;
const lk = (await run(alice, actions.lockCreate({ to: bob.address, amount: toArtoshi(1), start: h2, end: h2 + 3 }), 'lock_create')).id;
while ((await c.stats()).height < h2 + 4) await new Promise((r) => setTimeout(r, 300));
await run(bob, actions.lockClaim(lk), 'lock_claim');

// fair mint (rules v11) and app fees
const app = Wallet.generate().wallet;
const fee = { to: app.address, amount: toArtoshi('0.1') };
const fr = (await run(alice, withAppFee(actions.fairCreate({ name: 'Fair', symbol: 'FAIR', per_mint: 1000, mints: 4, price: toArtoshi(1),
  per_tx: 2, per_block: 4, premine: 1000, pool_tokens: 1000, pool_bps: 5000 }), fee), 'token_fair_create with an app fee')).id;
let fi = await c.fair(fr);
ok(fi.fair.status === 'live' && fi.fair.remaining === 4, 'GET /fair: live, 4 lots left');
await run(bob, withAppFee(await c.actions.fairMint({ asset: fr, qty: 2 }), fee), 'token_fair_mint (price read from the node) with an app fee');
await run(bob, c.actions.fairMint({ asset: fr, qty: 2 }), 'token_fair_mint: sold out');
fi = await c.fair(fr);
ok(fi.fair.status === 'done' && fi.pool && BigInt(fi.pool.token) === 1000n, 'sold out: the pool opened with the reserve');
ok(await c.balance(app.address) === toArtoshi('0.2'), 'the app received both fees');
ok((await c.fairs({ status: 'all' })).fairs.some((x) => x.id === fr), 'GET /fairs lists it');

// several at once (consecutive nonces)
const many = await c.sendMany(alice, [1, 2, 3, 4, 5].map((i) => actions.transfer(bob.address, i * 10000)));
for (const r of many) await c.waitFor(r.hash, wait);
ok(many.length === 5, 'sendMany: 5 transfers confirmed');

const m = alice.signMessage('login to example.app');
ok(verifyMessage(m), 'signMessage verifies');
console.log(failed ? `${failed} FAILED` : 'ALL PASSED');
process.exit(failed ? 1 : 0);
