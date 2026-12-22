/* ArtCoin payment requests: the artcoin: URI (like Bitcoin's BIP21) and the https://…/pay link that carries the same fields.

     artcoin:ART1…?amount=100&label=Coffee%20Shop&message=Latte&invoice=INV-1042&exp=1797400000
     https://testnet-explorer.artcoin.network/pay?to=ART1…&amount=100&invoice=INV-1042&exp=1797400000

   to       the receiving address. Always an address: an ArtName can change owner, so it is never what is paid.
   name     optional ArtName of the receiver, shown next to the address. A wallet checks it still resolves to `to`.
   amount   ART, as a decimal (at most 8 decimal places). Missing: the payer types the amount.
   label    who is asking (a shop's name), message: what for. Shown to the payer only.
   invoice  the request's reference. The payment carries it as its memo, so the receiver can tell which request was paid.
   exp      unix time after which the request must not be paid.
   net      testnet / mainnet: the wallet refuses a request for the other network.
   An unknown parameter that starts with "req-" makes the request unpayable (the receiver requires something this wallet
   does not understand); any other unknown parameter is ignored.
   Docs: docs/developers/payment-requests.md */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.ArtPay = factory();
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  const ADDR = /^ART1[0-9a-fA-F]{40,200}$/;
  const NAME = /^[a-z0-9](?:[a-z0-9-]{1,30}[a-z0-9])?\.art$/;
  const INVOICE = /^[A-Za-z0-9._:#\/-]{1,64}$/;
  const KNOWN = ['amount', 'label', 'message', 'invoice', 'exp', 'name', 'net', 'to'];
  const TEXT_MAX = 100;

  class PayError extends Error {}

  // "12.5" -> 1250000000n (artoshi), exact; null for no amount
  function artoshi(s) {
    if (s === undefined || s === null || s === '') return null;
    s = String(s).trim();
    if (!/^\d{1,11}(\.\d{1,8})?$/.test(s)) throw new PayError('The amount must be a number of ART with at most 8 decimals');
    const [w, f = ''] = s.split('.');
    const v = BigInt(w) * 100000000n + BigInt((f + '00000000').slice(0, 8));
    if (v <= 0n) throw new PayError('The amount must be more than 0');
    return v;
  }
  function artString(v) {
    const s = BigInt(v).toString().padStart(9, '0'), f = s.slice(-8).replace(/0+$/, '');
    return s.slice(0, -8) + (f ? '.' + f : '');
  }
  function text(v, what) {
    if (v === undefined || v === null) return '';
    v = String(v).replace(/[\u0000-\u001f\u007f]/g, ' ').trim();
    if (v.length > TEXT_MAX) throw new PayError(what + ' is longer than ' + TEXT_MAX + ' characters');
    return v;
  }

  function check(f) {
    const to = String(f.to || '').trim();
    if (!ADDR.test(to)) throw new PayError('A payment request needs a valid ART1 address');
    const name = f.name ? String(f.name).trim().toLowerCase() : '';
    if (name && !NAME.test(name)) throw new PayError('The name in the request is not an ArtName');
    const invoice = f.invoice ? String(f.invoice).trim() : '';
    if (invoice && !INVOICE.test(invoice)) throw new PayError('The invoice reference may use letters, digits and . _ : # / - (at most 64)');
    let exp = null;
    if (f.exp !== undefined && f.exp !== null && f.exp !== '') {
      if (!/^\d{9,11}$/.test(String(f.exp))) throw new PayError('The expiry must be a unix time');
      exp = Number(f.exp);
    }
    const net = f.net ? String(f.net) : '';
    if (net && net !== 'mainnet' && net !== 'testnet') throw new PayError('Unknown network: ' + net);
    return { to, name, amount: typeof f.amount === 'bigint' ? f.amount : artoshi(f.amount), label: text(f.label, 'The label'),
             message: text(f.message, 'The message'), invoice, exp, net };
  }

  function fromParams(q, to) {
    const f = { to };
    for (const [k, v] of q.entries()) {
      if (KNOWN.includes(k)) { if (k !== 'to' || !to) f[k] = v; }
      else if (k.startsWith('req-')) throw new PayError('This request needs a feature this wallet does not support (' + k + ')');
    }
    return check(f);
  }

  // an artcoin: URI or an http(s)://…/pay link -> the checked request
  function parse(input) {
    const s = String(input || '').trim();
    let m = s.match(/^artcoin:(?:\/\/)?([^?#]*)(?:\?([^#]*))?/i);
    if (m) {
      const target = decodeURIComponent(m[1]);
      const q = new URLSearchParams(m[2] || '');
      if (NAME.test(target.toLowerCase())) {          // artcoin:coffee.art?... : the wallet resolves it, and shows that it did
        const r = fromParams(q, 'ART1' + '0'.repeat(72));
        return { ...r, to: '', name: target.toLowerCase() };
      }
      return fromParams(q, target);
    }
    let u;
    try { u = new URL(s); } catch (e) { throw new PayError('Not a payment request'); }
    if (!/^https?:$/.test(u.protocol) || !/\/pay\/?$/.test(u.pathname)) throw new PayError('Not a payment request');
    return fromParams(u.searchParams, u.searchParams.get('to') || '');
  }
  const isRequest = (s) => /^artcoin:/i.test(String(s || '').trim()) || /^https?:\/\/[^\s]+\/pay\?/.test(String(s || '').trim());

  function query(r, withTo) {
    const q = new URLSearchParams();
    if (withTo) q.set('to', r.to);
    if (r.amount !== null && r.amount !== undefined) q.set('amount', artString(r.amount));
    for (const k of ['label', 'message', 'invoice', 'name', 'net']) if (r[k]) q.set(k, r[k]);
    if (r.exp) q.set('exp', String(r.exp));
    return q.toString().replace(/\+/g, '%20');
  }
  // fields -> "artcoin:ART1…?amount=…"
  function build(f) { const r = check(f), q = query(r, false); return 'artcoin:' + r.to + (q ? '?' + q : ''); }
  // fields -> "https://<site>/pay?to=…"
  function link(base, f) { const r = check(f); return String(base).replace(/\/+$/, '') + '/pay?' + query(r, true); }

  const expired = (r, now = Date.now() / 1000) => Boolean(r.exp && now > r.exp);
  // what the payment carries as its memo (the transfer memo holds at most 256 characters)
  const memo = (r) => r.invoice || '';
  // a short random reference for a new request: "INV-" + 8 characters
  function newInvoice() {
    const a = new Uint8Array(8); globalThis.crypto.getRandomValues(a);
    const abc = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';               // 32 symbols, no 0/O or 1/I to misread
    return 'INV-' + Array.from(a, (b) => abc[b % 32]).join('');
  }
  // did transaction t (a row of /address/<a>/txs or of its "pending" list) pay request r?
  function pays(t, r, me) {
    if (!t || t.tx_type !== 'transfer' || t.recipient !== me || t.sender === me) return false;
    if (r.invoice && t.memo !== r.invoice) return false;
    return r.amount === null || r.amount === undefined || BigInt(t.amount) >= BigInt(r.amount);
  }
  return { parse, build, link, check, isRequest, expired, memo, newInvoice, pays, artoshi, artString, PayError, NAME };
}));
