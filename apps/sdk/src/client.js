// REST client for an ArtCoin node (artcoin/explorer/server.py, assets_api.py, network/node.py).
import { deriveAddress } from './crypto.js';
import { signTransaction, createdId } from './tx.js';
import { actions } from './actions.js';

/** Genesis hash[:12] + "main"/"test". A client refuses to sign for any other chain unless told otherwise. */
export const CHAINS = { mainnet: '3cf075d0f6camain', testnet: '547dae78dc7dtest' };
export const NODES = { mainnet: 'https://explorer.artcoin.network', testnet: 'https://seed1.artcoin.network' };
/** Unconfirmed transactions the node queues per address. */
export const MEMPOOL_PER_ADDRESS = 25;

const PROBE = deriveAddress('0'.repeat(192));   // any valid address: /address answers with the chain id
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export class NodeError extends Error {
  constructor(message, status, body) { super(message); this.name = 'NodeError'; this.status = status; this.body = body; }
}

export class ArtcoinClient {
  /**
   * @param {object} o
   * @param {string} [o.node]     node URL (default: the public node of the network)
   * @param {string} [o.network]  "mainnet" | "testnet" | "custom" (custom = a private regtest; pin it with chainId)
   * @param {string} [o.chainId]  exact chain id to require (overrides the network pin)
   * @param {Function} [o.fetch]  fetch implementation (default: globalThis.fetch)
   */
  constructor({ node, network = 'mainnet', chainId, fetch: f } = {}) {
    if (!['mainnet', 'testnet', 'custom'].includes(network)) throw new Error('network must be mainnet, testnet or custom');
    this.network = network;
    this.node = String(node || NODES[network] || '').replace(/\/+$/, '');
    if (!this.node) throw new Error('A custom network needs a node URL');
    this.expectedChainId = chainId || CHAINS[network] || null;
    this._fetch = f || globalThis.fetch.bind(globalThis);
    this._chainId = null;
    this.actions = this._resolvingActions();
  }

  async get(path) { return this._req('GET', path); }
  async post(path, body) { return this._req('POST', path, body); }

  async _req(method, path, body) {
    const r = await this._fetch(this.node + path, {
      method, headers: body ? { 'Content-Type': 'application/json' } : undefined, body: body ? JSON.stringify(body) : undefined,
    });
    let d = null;
    try { d = await r.json(); } catch (e) { /* not JSON */ }
    // Every non-2xx answer throws, with the node's status and message. A busy node answers 429 with a JSON body
    // ({ok:false, error}); returned as data, it read as a zero balance and nonce 1.
    if (!r.ok) throw new NodeError((d && (d.error || d.msg)) || `HTTP ${r.status} on ${path}`, r.status, d);
    return d;
  }

  /** The node's chain id, checked against the pin. Cached. */
  async chainId() {
    if (!this._chainId) {
      const d = await this.get('/address/' + PROBE);
      this._chainId = this._check(d.chain_id);
    }
    return this._chainId;
  }

  _check(id) {
    if (!id) throw new Error('The node did not return a chain id');
    if (this.expectedChainId && id !== this.expectedChainId) {
      throw new Error(`Wrong chain: the node is on ${id}, this client expects ${this.expectedChainId} (${this.network})`);
    }
    return id;
  }

  // ---- reads ----
  account(address) { return this.get('/address/' + address); }
  async balance(address) { return BigInt((await this.account(address)).balance ?? 0); }   // spendable artoshi
  async nextNonce(address) { const d = await this.account(address); return d.next_nonce || (d.nonce || 0) + 1; }
  stats() { return this.get('/stats'); }
  fee() { return this.get('/fee'); }
  block(height) { return this.get('/block/' + height); }
  async transaction(hash) {
    try { return await this.get('/tx/' + hash); } catch (e) { if (e.status === 404) return null; throw e; }
  }
  assetsOf(address) { return this.get('/assets/address/' + address); }
  token(id) { return this.get('/token/' + id); }
  collection(id) { return this.get('/collection/' + id); }
  /** A fair mint: the token plus `fair` {status, price, per_mint, remaining, progress_bps, minters, ...}. */
  fair(id) { return this.get('/fair/' + id); }
  /** Fair mints: status live | not started | ended | done | all; sort progress | newest | minters. */
  fairs({ status = 'live', sort = 'progress', limit = 50, offset = 0 } = {}) {
    return this.get(`/fairs?status=${encodeURIComponent(status)}&sort=${sort}&limit=${limit}&offset=${offset}`);
  }
  item(collection, n) { return this.get(`/item/${collection}/${n}`); }
  listing(id) { return this.get('/market/listing/' + id); }
  pool(asset) { return this.get('/amm/pool/' + asset); }
  validators() { return this.get('/validators'); }
  params() { return this.get('/assets/params'); }
  /** "alice" or "alice.art" -> the owner's address, or null. */
  async resolveName(name) {
    try { const d = await this.get('/name/resolve/' + encodeURIComponent(String(name).toLowerCase().replace(/\.art$/, ''))); return d.address || null; }
    catch (e) { if (e.status === 404) return null; throw e; }
  }
  /** The ArtName the address shows as ("alice.art"), or null. */
  async primaryName(address) {
    try { const d = await this.get('/name/primary/' + address); return d.primary ? d.primary + '.art' : null; }
    catch (e) { if (e.status === 404) return null; throw e; }
  }

  // ---- writes ----
  /** POST a signed transaction body. Resolves to { hash, id } where id is what an action created (token, listing...). */
  async submit(signed) {
    const { hash, ...body } = signed;
    let d;
    try { d = await this.post('/tx/receive', body); } catch (e) {
      // A refused transaction comes back as 400 {ok:false, msg}: keep the node's reason, and its status (429 = retry later).
      if (e instanceof NodeError && e.body && e.body.ok === false) throw new NodeError(e.body.error || e.body.msg || e.message, e.status, e.body);
      throw e;
    }
    if (!d || !d.ok) throw new NodeError((d && (d.error || d.msg)) || 'Rejected', 400, d);
    return { hash, id: createdId(hash), message: d.msg };
  }

  /**
   * Build, sign and submit an action with a Wallet. `action` comes from `actions.*` (or `client.actions.*`, which
   * looks up prices). opts: { fee, nonce }.
   */
  async send(wallet, action, opts = {}) {
    const a = await action;
    const [chain_id, nonce] = await Promise.all([this.chainId(), opts.nonce ?? this.nextNonce(wallet.address)]);
    return this.submit(signTransaction(wallet, { ...a, chain_id, nonce, fee: opts.fee }));
  }

  /** Send several actions back to back with consecutive nonces (the node queues up to 25 per address). */
  async sendMany(wallet, list, opts = {}) {
    if (list.length > MEMPOOL_PER_ADDRESS) throw new Error(`At most ${MEMPOOL_PER_ADDRESS} at once (the node's per-address queue)`);
    const chain_id = await this.chainId();
    let nonce = await this.nextNonce(wallet.address);
    const out = [];
    for (const a of list) out.push(await this.submit(signTransaction(wallet, { ...(await a), chain_id, nonce: nonce++, fee: opts.fee })));
    return out;
  }

  /** Wait until a transaction is in a block with `confirmations` confirmations. */
  async waitFor(hash, { confirmations = 1, timeout = 600000, interval = 5000 } = {}) {
    const end = Date.now() + timeout;
    for (;;) {
      const t = await this.transaction(hash);
      if (t && t.block_idx !== undefined && (t.confirmations || 0) >= confirmations) return t;
      if (Date.now() > end) throw new Error(`Transaction ${hash.slice(0, 16)}… not confirmed after ${timeout / 1000} s`);
      await sleep(interval);
    }
  }

  /** InstantLock (rules v12): `{locked, weight_pct, validators}` of an unmined transaction. */
  async instantStatus(hash) {
    return this.get(`/ilock/${hash}`);
  }

  /**
   * Wait until a payment is final for a shop: locked by the validators (InstantLock, usually 1-3 s) or already in a block.
   * Resolves `{instant: true}` when locked, `{instant: false, block}` when it was mined first, and rejects after `timeout`
   * (then wait for a block with `waitFor`; the payment is not lost).
   */
  async waitInstant(hash, { timeout = 5000, interval = 250 } = {}) {
    const end = Date.now() + timeout;
    for (;;) {
      const t = await this.transaction(hash).catch(() => null);
      if (t && t.block_idx !== undefined) return { instant: false, block: t.block_idx };
      if (t && t.instant && t.instant.locked) return { instant: true, ...t.instant };
      if (Date.now() > end) throw new Error(`Transaction ${hash.slice(0, 16)}… not locked within ${timeout / 1000} s`);
      await sleep(interval);
    }
  }

  // actions whose ART amount depends on chain state: look it up first
  _resolvingActions() {
    const self = this;
    return {
      ...actions,
      async listingBuy(listing) { return actions.listingBuy(listing, (await self.listing(listing)).price); },
      async publicMint({ collection, qty, proof }) {
        const c = await self.collection(collection);
        if (!c.sale || c.sale_status !== 'live') throw new Error(`This collection's sale is ${c.sale_status || 'not open'}`);
        const sale = c.sale;
        return actions.publicMint({ collection, qty, proof, price: sale.price });
      },
      async fairMint({ asset, qty = 1 }) {
        const f = (await self.fair(asset)).fair;
        if (f.status !== 'live') throw new Error(`This fair mint is ${f.status}`);
        return actions.fairMint({ asset, qty, price: f.price });
      },
      async orderPlace(order) {
        if (order.side !== 'buy') return actions.orderPlace(order);
        return actions.orderPlace(order, (await self.token(order.asset)).decimals);
      },
    };
  }
}
