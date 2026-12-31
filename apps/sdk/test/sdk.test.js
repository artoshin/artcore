// node --test test/   (expected values come from the Python reference wallet and docs/tx_hash_vectors.json)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  Wallet, txHash, signTransaction, verifyTransaction, verifyMessage, minFee, canonicalJson, toArtoshi, fromArtoshi,
  isValidAddress, actions, artNamePrice, mnemonicToEntropy, entropyToMnemonic, ArtcoinClient, CHAINS, ZERO_ADDRESS,
  SUPPORTED_TX_TYPES,
} from '../src/index.js';

const M12 = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about';
const PY = {
  acct0: 'ART1145533bce9fd12a88f82d4fac53ff4692e97758b15c19bdb41fe66a61c43d600c43a528f',
  priv0: '8ff1c526a3545026442402fc1ab21ba8843a47f9fcbd03986b39539a38dbdcc8',
  rescue0: 'c345b0401b75f6ec2139f89a10606afe972fbf4832d5b84a6ffe4b478d9ec458',
  acct1: 'ART195aa75ba80d3079b8b3ee21ad91d69d4d40fab3687998dde0c7bb46f04a20ff5b4fa977a',
  m24: 'ART1ecd9d692693d3a9d36f119d948c0444be029cbfa58b9c987be8c1834c76dc156f69f9ea1',
  raw11: 'ART1f9454ba7655b8adefe1d5ef325664b1a0c48ebdb8fbcfa2c6288bcf4c0c2ba0c0993a6a2',
};
const w = Wallet.fromMnemonic(M12, 0, { scheme: 'v2' });          // the earlier derivation: its vectors stay valid
const other = Wallet.fromMnemonic(M12, 1, { scheme: 'v2' });

test('addresses match the Python wallet', () => {
  assert.equal(w.address, PY.acct0);
  assert.equal(w.privateKey, PY.priv0);
  assert.equal(w.spendKey.slice(128), PY.rescue0);
  assert.equal(other.address, PY.acct1);
  assert.equal(Wallet.fromMnemonic(Array(23).fill('zoo').concat('vote').join(' '), 0, { scheme: 'v2' }).address, PY.m24);
  assert.equal(Wallet.fromPrivateKey('11'.repeat(32)).address, PY.raw11);
  assert.equal(Wallet.fromPrivateKey(PY.priv0 + PY.rescue0).address, PY.acct0);    // the wallets' 128-hex export
});

test('phrases follow BIP39/BIP32/BIP44 (vectors from an independent library)', () => {
  const { cases } = JSON.parse(readFileSync(new URL('../../../docs/seed_derivation_vectors.json', import.meta.url)));
  for (const c of cases) {
    const x = Wallet.fromMnemonic(c.phrase, c.account);
    assert.equal(x.privateKey, c.spend);
    assert.equal(x.address, c.address);
  }
  assert.equal(Wallet.fromMnemonic('  ' + M12.toUpperCase().replace(/ /g, '  ')).address, cases[0].address);
  assert.throws(() => Wallet.fromMnemonic(M12, 0x80000000), /account/);
  assert.throws(() => Wallet.fromMnemonic(M12, 0, { scheme: 'x' }), /scheme/);
});

test('the private key is not enumerable or serialized', () => {
  assert.ok(!Object.keys(w).includes('privateKey'));
  assert.ok(!JSON.stringify(w).includes(PY.priv0));
});

test('seed phrases round-trip and bad ones are refused', () => {
  const ent = mnemonicToEntropy(M12);
  assert.equal(entropyToMnemonic(ent), M12);
  assert.throws(() => mnemonicToEntropy(M12.replace('about', 'abandon')), /checksum/);
  assert.throws(() => mnemonicToEntropy('abandon about'), /12 or 24/);
  const g = Wallet.generate(24);
  assert.equal(g.mnemonic.split(' ').length, 24);
  assert.equal(Wallet.fromMnemonic(g.mnemonic).address, g.wallet.address);
});

test('addresses: checksum', () => {
  assert.ok(isValidAddress(w.address));
  assert.ok(!isValidAddress(w.address.slice(0, -1) + (w.address.endsWith('0') ? '1' : '0')));
  assert.ok(!isValidAddress(w.address.toUpperCase()));
  assert.throws(() => actions.transfer('ART1nope', 10000), /Invalid recipient/);
  assert.throws(() => actions.transfer(w.address, 9999), /at least/);
});

test('golden tx hash vectors', () => {
  const v = JSON.parse(readFileSync(new URL('../../../docs/tx_hash_vectors.json', import.meta.url)));
  assert.ok(v.vectors.length > 0);
  for (const x of v.vectors) assert.equal(txHash(x.tx), x.tx_hash ?? x.hash);
});

test('signing: verifies, low-S, never starts with 0x30, fee and fields', () => {
  for (let i = 0; i < 600; i++) {
    const s = w.signTransaction({ ...actions.transfer(other.address, 10000 + i), nonce: 1, chain_id: CHAINS.testnet, timestamp: 1700000000 + i });
    assert.ok(verifyTransaction(s));
    assert.ok(!s.signature.startsWith('30'));
    assert.equal(s.signature.length, 128);
    assert.equal(s.fee, minFee(''));
    assert.equal(s.hash, txHash(s));
  }
  const s = w.signTransaction({ ...actions.transfer(other.address, 50000), nonce: 3, chain_id: CHAINS.testnet });
  assert.ok(!verifyTransaction({ ...s, amount: 50001 }));
  assert.ok(!verifyTransaction({ ...s, public_key: other.spendKey }));
  assert.throws(() => signTransaction(w, { ...actions.transfer(other.address, 50000), nonce: 1 }), /chain_id/);
  assert.throws(() => signTransaction(w, { ...actions.transfer(other.address, 50000), nonce: 1, chain_id: 'x', fee: 999 }), /minimum/);
});

test('message signing cannot be replayed as a transaction', () => {
  const m = w.signMessage('Sign in to example.app\nnonce: 42');
  assert.ok(verifyMessage(m));
  assert.ok(!verifyMessage({ ...m, message: 'Sign in to example.app\nnonce: 43' }));
  assert.ok(!verifyMessage({ ...m, address: other.address }));
  const t = w.signTransaction({ ...actions.transfer(other.address, 50000), nonce: 1, chain_id: 'c' });
  assert.ok(!verifyMessage({ address: w.address, public_key: w.spendKey, message: t.hash, signature: t.signature }));
});

test('units', () => {
  assert.equal(toArtoshi('1.5'), 150000000n);
  assert.equal(toArtoshi('0.00000001'), 1n);
  assert.equal(toArtoshi(21000000), 2100000000000000n);
  assert.throws(() => toArtoshi('0.000000001'), /8 decimals/);
  assert.throws(() => toArtoshi('abc'));
  assert.equal(fromArtoshi(150000000n), '1.5');
  assert.equal(fromArtoshi(1), '0.00000001');
});

test('canonical JSON = Python json.dumps(sort_keys, compact)', () => {
  assert.equal(canonicalJson({ b: 1, a: { d: [3, { z: 1, y: 'ü' }], c: null } }), '{"a":{"c":null,"d":[3,{"y":"ü","z":1}]},"b":1}');
  assert.equal(canonicalJson({ a: undefined, b: 2n }), '{"b":2}');
  assert.equal(canonicalJson({ q: 10n ** 30n }), '{"q":1000000000000000000000000000000}');
});

test('action builders: amounts the node requires', () => {
  assert.equal(artNamePrice('abc'), 10e8);
  assert.equal(artNamePrice('abcd.art', 2), 14e8);
  assert.equal(artNamePrice('abcdefgh', 3), 9e8);
  assert.throws(() => artNamePrice('ab'));
  assert.throws(() => artNamePrice('-abc'));
  let a = actions.nameRegister('Alice.art', 2);
  assert.deepEqual(a, { tx_type: 'name_register', recipient: ZERO_ADDRESS, amount: 10e8, memo: '{"name":"alice","years":2}' });
  a = actions.artMultisend([{ to: other.address, amount: 5 }, { to: other.address, amount: 7 }]);
  assert.equal(a.amount, 12);
  assert.equal(actions.validatorRegister({ burn: [], lock: [] }).amount, 10e8);
  assert.equal(actions.govProposeText('t').amount, 100e8);
  assert.equal(actions.stake(other.address, 5).amount, 0);
  assert.equal(actions.nftTransfer(other.address, 'abc').recipient, other.address);
  assert.equal(actions.poolSwap({ asset: 'a', dir: 'buy', amount_in: 50 }).amount, 50);
  assert.equal(actions.poolSwap({ asset: 'a', dir: 'sell', amount_in: 50 }).amount, 0);
  assert.equal(actions.htlcCreate({ to: other.address, amount: 9, hash: 'h', timeout: 5 }).amount, 9);
  assert.equal(actions.htlcCreate({ to: other.address, amount: 9, hash: 'h', timeout: 5, asset: 't' }).amount, 0);
  assert.equal(actions.publicMint({ collection: 'c', qty: 3, price: 7 }).amount, 21);
  // buy order escrow: ceil(qty * price / 10^decimals) + MAX_FILLS_PER_ORDER
  assert.equal(actions.orderPlace({ asset: 'a', side: 'buy', price: 1000, qty: 15 }, 1).amount, 1500 + 20);
  assert.equal(actions.orderPlace({ asset: 'a', side: 'buy', price: 3, qty: 1 }, 2).amount, 1 + 20);
  assert.equal(actions.orderPlace({ asset: 'a', side: 'sell', price: 3, qty: 1 }).amount, 0);
  assert.throws(() => actions.orderPlace({ asset: 'a', side: 'buy', price: 3, qty: 1 }), /decimals/);
  assert.equal(JSON.parse(actions.listingCreate({ name: 'bob.art' }, 5e8, 9999).memo).name, 'bob');
  assert.deepEqual(JSON.parse(actions.listingCreate({ collection: 'c', token: 1 }, 5000).memo), { collection: 'c', kind: 'item', price: 5000, token: 1 });
  assert.throws(() => actions.tokenMultisend('t', []), /1\.\.100/);
  const big = actions.tokenCreate({ name: 'Big', symbol: 'BIG', decimals: 18, supply: 10n ** 30n });
  assert.equal(big.memo, '{"decimals":18,"mintable":false,"name":"Big","supply":1000000000000000000000000000000,"symbol":"BIG"}');
  assert.equal(JSON.parse(actions.tokenTransfer('t', other.address, '123456789012345678901234').memo.replace(/(\d{16,})/, '"$1"')).amount, '123456789012345678901234');
  assert.throws(() => actions.tokenTransfer('t', other.address, -1), /negative/);
  assert.throws(() => actions.tokenTransfer('t', other.address, 1.5), /integer/);
  const builders = Object.values(actions).length;
  assert.ok(builders >= SUPPORTED_TX_TYPES.length - 2, `${builders} builders`);
});

test('client refuses a node on another chain', async () => {
  const fetch = async () => ({ ok: true, status: 200, json: async () => ({ chain_id: 'ffffffffffffmain' }) });
  const c = new ArtcoinClient({ network: 'testnet', node: 'http://x', fetch });
  await assert.rejects(c.chainId(), /Wrong chain/);
  const c2 = new ArtcoinClient({ network: 'custom', node: 'http://x', fetch });
  assert.equal(await c2.chainId(), 'ffffffffffffmain');
});

test('client.send builds, signs and posts with the next nonce', async () => {
  const posted = [];
  const fetch = async (url, o = {}) => {
    if (o.method === 'POST') { posted.push(JSON.parse(o.body)); return { ok: true, status: 200, json: async () => ({ ok: true, msg: 'added' }) }; }
    return { ok: true, status: 200, json: async () => ({ chain_id: CHAINS.testnet, next_nonce: 7, balance: 5 }) };
  };
  const c = new ArtcoinClient({ network: 'testnet', node: 'http://x', fetch });
  const r = await c.send(w, actions.tokenCreate({ name: 'Paint', symbol: 'PNT', decimals: 2, supply: 1000 }));
  assert.equal(posted[0].nonce, 7);
  assert.equal(posted[0].chain_id, CHAINS.testnet);
  assert.ok(!('hash' in posted[0]));
  assert.ok(verifyTransaction(posted[0]));
  assert.equal(r.id, r.hash.slice(0, 16));
  const many = await c.sendMany(w, [actions.claim(), actions.claim(), actions.claim()]);
  assert.deepEqual(posted.slice(1).map((p) => p.nonce), [7, 8, 9]);
  assert.equal(many.length, 3);
});


test('fair mint builders and app fees', async () => {
  const { actions, withAppFee, ZERO_ADDRESS, Wallet } = await import('../src/index.js');
  const app = Wallet.generate().wallet.address;
  const c = actions.fairCreate({ name: 'Fair', symbol: 'FAIR', per_mint: 1000, mints: 10, price: 5 });
  assert.equal(c.tx_type, 'token_fair_create');
  assert.equal(c.amount, 0);
  assert.equal(c.recipient, ZERO_ADDRESS);
  assert.deepEqual(Object.keys(JSON.parse(c.memo)), ['decimals', 'end', 'mints', 'name', 'per_address', 'per_block', 'per_mint', 'per_tx', 'price', 'start', 'symbol']);
  const m = actions.fairMint({ asset: 'aa', qty: 3, price: 5 });
  assert.equal(m.amount, 15);
  const f = withAppFee(m, { to: app, amount: 100 });
  assert.equal(f.amount, 115);
  assert.deepEqual(JSON.parse(f.memo).app_fee, { to: app, amount: 100 });
  assert.throws(() => withAppFee(actions.tokenTransfer('aa', app, 1), { to: app, amount: 1 }), /cannot carry an app fee/);
  assert.throws(() => withAppFee(m, { to: app, amount: 0 }), /1 artoshi/);
  assert.throws(() => withAppFee(m, { to: 'nope', amount: 1 }), /Invalid/);
});

// ---- issue #3 (hypothesis-next) ----
import { signText, privateKeyFromEntropy, rescueCommitment, verifyNodeSignature, NodeError } from '../src/index.js';
import { secp256k1 } from '@noble/curves/secp256k1';

test('a busy node (429) is an error, not a zero balance or nonce 1', async () => {
  const fetch = async (url, o = {}) => ({ ok: false, status: 429, json: async () => ({ ok: false, error: 'Rate limit exceeded' }) });
  const c = new ArtcoinClient({ network: 'testnet', node: 'http://x', fetch });
  await assert.rejects(c.balance(w.address), (e) => e instanceof NodeError && e.status === 429 && /Rate limit/.test(e.message));
  await assert.rejects(c.nextNonce(w.address), (e) => e.status === 429);
  await assert.rejects(c.transaction('ab'.repeat(32)), (e) => e.status === 429);
  // a refused transaction keeps the node's reason and status
  const refuse = async (url, o = {}) => o.method === 'POST'
    ? { ok: false, status: 400, json: async () => ({ ok: false, msg: 'Insufficient balance' }) }
    : { ok: true, status: 200, json: async () => ({ chain_id: CHAINS.testnet, next_nonce: 1 }) };
  const c2 = new ArtcoinClient({ network: 'testnet', node: 'http://x', fetch: refuse });
  await assert.rejects(c2.send(w, actions.claim()), (e) => e.status === 400 && /Insufficient balance/.test(e.message));
  // a missing transaction is still null
  const missing = async () => ({ ok: false, status: 404, json: async () => ({ error: 'Not found' }) });
  assert.equal(await new ArtcoinClient({ network: 'testnet', node: 'http://x', fetch: missing }).transaction('ab'.repeat(32)), null);
});

test('toArtoshi refuses exponent-form numbers with more than 8 decimals instead of rounding them', () => {
  assert.throws(() => toArtoshi(1e-9), /8 decimals/);
  assert.throws(() => toArtoshi(0.000000123456789), /8 decimals/);
  assert.throws(() => toArtoshi('1e-9'), /8 decimals/);
  assert.equal(toArtoshi(1e-8), 1n);
  assert.equal(toArtoshi(1.5e-7), 15n);
  assert.equal(toArtoshi(1e21), 100000000000000000000000000000n);
  assert.equal(toArtoshi(-2e-8), -2n);
});

test('verifyTransaction follows the node: DER accepted, raw starting with 0x30 refused', () => {
  const body = { ...actions.transfer(other.address, 50000), nonce: 1, chain_id: CHAINS.testnet, fee: minFee(''), timestamp: 1700000000 };
  const s = w.signTransaction(body);
  const der = secp256k1.Signature.fromCompact(s.signature).toDERHex();
  assert.ok(der.startsWith('30'));
  assert.ok(verifyTransaction({ ...s, signature: der }));
  assert.ok(!verifyTransaction({ ...s, amount: 50001, signature: der }));
  const high = secp256k1.Signature.fromCompact(s.signature);
  const highDer = new secp256k1.Signature(high.r, secp256k1.CURVE.n - high.s).toDERHex();
  assert.ok(!verifyTransaction({ ...s, signature: highDer }));          // high S refused, as libsecp256k1 does
  let raw30 = null;
  for (let t = 0; t < 4000 && !raw30; t++) {
    const b = { ...s, timestamp: 1700000000 + t };
    const sig = signText(PY.priv0, txHash(b));
    if (sig.startsWith('30')) raw30 = { ...b, signature: sig };
  }
  assert.ok(raw30, 'found a raw signature starting with 0x30');
  assert.ok(!verifyTransaction(raw30));
  assert.ok(!verifyNodeSignature(w.spendKey, 'x', ''));
});

test('seed entropy must be 16 or 32 bytes', () => {
  for (const bad of ['', '00', 'ab'.repeat(15), 'ab'.repeat(20)]) {
    assert.throws(() => privateKeyFromEntropy(bad), /16 bytes/);
    assert.throws(() => rescueCommitment(bad), /16 bytes/);
    assert.throws(() => entropyToMnemonic(bad), /16 bytes/);
  }
  const e = mnemonicToEntropy(M12);
  assert.equal(privateKeyFromEntropy(e), PY.priv0);
  assert.equal(rescueCommitment(e), PY.rescue0);
});
