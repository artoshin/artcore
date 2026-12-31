/* ArtCoin Wallet: bridge between the page's window.artcoin (inpage.js, page world) and the extension.
   Runs in the isolated world of the top frame only. Messages from the page are accepted only from this window. */
'use strict';
(() => {
  const PAGE = 'artcoin-inpage', ME = 'artcoin-content';
  const pending = new Map();                       // extension request id -> page request id
  const toPage = (m) => window.postMessage({ target: PAGE, ...m }, location.origin);
  const rid = () => crypto.getRandomValues(new Uint32Array(4)).join('-');

  window.addEventListener('message', (e) => {
    if (e.source !== window || e.origin !== location.origin) return;
    const m = e.data;
    if (!m || m.target !== ME || typeof m.method !== 'string' || m.id === undefined) return;
    const id = rid();
    pending.set(id, m.id);
    let sent;
    try {
      sent = chrome.runtime.sendMessage({ type: 'art-req', rid: id, method: m.method, params: m.params ?? null });
    } catch (x) {
      pending.delete(id);
      return toPage({ id: m.id, error: { code: 4900, message: 'The ArtCoin Wallet was updated: reload this page' } });
    }
    sent.then((r) => {
      if (!r || r.pending) return;                 // the answer comes later from the approval window
      pending.delete(id);
      toPage({ id: m.id, result: r.result, error: r.error });
    }, (x) => {
      pending.delete(id);
      toPage({ id: m.id, error: { code: 4900, message: String(x && x.message || x) } });
    });
  });

  chrome.runtime.onMessage.addListener((m, sender) => {
    if (sender.id !== chrome.runtime.id || !m || m.type !== 'art-res' || !pending.has(m.rid)) return;
    const pageId = pending.get(m.rid);
    pending.delete(m.rid);
    toPage({ id: pageId, result: m.result, error: m.error });
  });

  // events: the selected account, the network, or this site's connection changed
  chrome.storage.onChanged.addListener(async (ch, area) => {
    if (area !== 'local' || !(ch.aw_state || ch.aw_connected)) return;
    const d = await chrome.storage.local.get(['aw_state', 'aw_connected']);
    const st = d.aw_state || {}, on = Boolean((d.aw_connected || {})[location.origin]);
    const old = ch.aw_state ? ch.aw_state.oldValue || {} : st;
    const wasOn = ch.aw_connected ? Boolean((ch.aw_connected.oldValue || {})[location.origin]) : on;
    if (wasOn && !on) return toPage({ event: 'disconnect', data: { code: 4900, message: 'Disconnected' } });
    if (on && (old.address !== st.address || !wasOn)) toPage({ event: 'accountsChanged', data: st.address ? [st.address] : [] });
    if (on && old.chainId !== st.chainId) toPage({ event: 'chainChanged', data: st.chainId || null });
  });
})();
