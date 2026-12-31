/* ArtCoin Wallet: window.artcoin, the provider dApps use (runs in the page world).
   const [address] = await artcoin.request({ method: 'art_requestAccounts' });
   const { hash } = await artcoin.request({ method: 'art_sendTransaction', params: { tx_type, recipient, amount, memo } });
   const paid = await artcoin.request({ method: 'art_pay', params: { request: 'artcoin:ART1…?amount=4.5&invoice=INV-7' } });
   Docs: docs/developers/wallet-connect.md */
(() => {
  'use strict';
  if (window.artcoin) return;
  const ME = 'artcoin-inpage', CONTENT = 'artcoin-content';
  const calls = new Map(), handlers = { accountsChanged: new Set(), chainChanged: new Set(), disconnect: new Set() };
  let next = 1;

  class ProviderError extends Error {
    constructor(e) { super(e && e.message || 'ArtCoin Wallet error'); this.code = e && e.code || -32603; }
  }

  window.addEventListener('message', (e) => {
    if (e.source !== window || e.origin !== location.origin) return;
    const m = e.data;
    if (!m || m.target !== ME) return;
    if (m.event && handlers[m.event]) { handlers[m.event].forEach((fn) => { try { fn(m.data); } catch (x) { console.error(x); } }); return; }
    const c = calls.get(m.id);
    if (!c) return;
    calls.delete(m.id);
    if (m.error) c.reject(new ProviderError(m.error)); else c.resolve(m.result);
  });

  const provider = {
    isArtcoin: true,
    version: '1',
    request({ method, params } = {}) {
      if (typeof method !== 'string') return Promise.reject(new ProviderError({ code: -32602, message: 'method must be a string' }));
      const id = next++;
      let p;
      try { p = params === undefined ? null : JSON.parse(JSON.stringify(params, (k, v) => typeof v === 'bigint' ? v.toString() : v)); }
      catch (x) { return Promise.reject(new ProviderError({ code: -32602, message: 'params must be JSON' })); }
      return new Promise((resolve, reject) => {
        calls.set(id, { resolve, reject });
        window.postMessage({ target: CONTENT, id, method, params: p }, location.origin);
      });
    },
    on(ev, fn) { if (handlers[ev] && typeof fn === 'function') handlers[ev].add(fn); return provider; },
    removeListener(ev, fn) { if (handlers[ev]) handlers[ev].delete(fn); return provider; },
  };
  Object.freeze(provider);
  Object.defineProperty(window, 'artcoin', { value: provider, writable: false, configurable: false, enumerable: true });
  window.dispatchEvent(new Event('artcoin#initialized'));
})();
