/* ArtCoin Wallet: dApp connection service worker.
   Web pages talk to window.artcoin (inpage.js) -> content.js -> here. Requests that need the user (connect, send,
   sign) open approve.html in a small window; that page signs with the unlocked key and answers the tab directly.
   This worker never sees a private key. It keeps no state in memory, so Chrome may stop it at any time:
     chrome.storage.local    aw_state      {address, network, chainId, node}  (written by the popup / approve page)
                             aw_connected  {origin: {at}}                     (sites the user connected)
     chrome.storage.session  req_<id>      a request waiting for the user;  win_<windowId> -> id
*/
'use strict';
const APPROVAL_METHODS = new Set(['art_requestAccounts', 'art_sendTransaction', 'art_signMessage', 'art_pay']);
const MAX_OPEN_PER_ORIGIN = 3;

const err = (code, message) => ({ error: { code, message } });
const store = (area, keys) => chrome.storage[area].get(keys);

async function connectedOrigins() { return (await store('local', 'aw_connected')).aw_connected || {}; }
async function walletState() { return (await store('local', 'aw_state')).aw_state || {}; }

async function handle(msg, sender) {
  const origin = sender.origin;
  if (!origin || !/^https?:\/\//.test(origin) || !sender.tab || sender.frameId !== 0) return err(4100, 'Only web pages can connect');
  const [st, conn] = await Promise.all([walletState(), connectedOrigins()]);
  const isConnected = Boolean(conn[origin]);
  switch (msg.method) {
    case 'art_chainId':
      return { result: st.chainId || null };
    case 'art_network':
      return { result: { network: st.network || null, chainId: st.chainId || null } };
    case 'art_accounts':
      return { result: isConnected && st.address ? [st.address] : [] };
    case 'wallet_disconnect':
      if (isConnected) { delete conn[origin]; await chrome.storage.local.set({ aw_connected: conn }); }
      return { result: true };
  }
  if (!APPROVAL_METHODS.has(msg.method)) return err(4200, `Unsupported method: ${msg.method}`);
  if (msg.method === 'art_requestAccounts' && isConnected && st.address) return { result: [st.address] };
  // art_pay (a payment request, docs/developers/payment-requests.md) needs no connection: the site learns nothing
  // unless the user pays, and every payment is shown and approved on its own
  if (msg.method !== 'art_requestAccounts' && msg.method !== 'art_pay' && !isConnected) return err(4100, 'Connect first (art_requestAccounts)');
  return openApproval(origin, sender, msg);
}

async function openApproval(origin, sender, msg) {
  const all = await chrome.storage.session.get(null);
  const open = Object.entries(all).filter(([k, v]) => k.startsWith('req_') && v.origin === origin);
  if (open.length >= MAX_OPEN_PER_ORIGIN) return err(4001, 'Too many requests waiting for the user');
  const id = msg.rid;
  const req = { id, origin, method: msg.method, params: msg.params ?? null, tabId: sender.tab.id, frameId: 0,
                title: String(sender.tab.title || '').slice(0, 80), at: Date.now() };
  await chrome.storage.session.set({ ['req_' + id]: req });
  const w = await chrome.windows.create({ url: chrome.runtime.getURL('approve.html?id=' + encodeURIComponent(id)),
                                          type: 'popup', width: 380, height: 640, focused: true });
  await chrome.storage.session.set({ ['win_' + w.id]: id });
  return { pending: true };
}

// a window closed without an answer = the user said no
chrome.windows.onRemoved.addListener(async (windowId) => {
  const k = 'win_' + windowId;
  const id = (await chrome.storage.session.get(k))[k];
  if (!id) return;
  await chrome.storage.session.remove(k);
  const rk = 'req_' + id, req = (await chrome.storage.session.get(rk))[rk];
  if (!req) return;
  await chrome.storage.session.remove(rk);
  chrome.tabs.sendMessage(req.tabId, { type: 'art-res', rid: id, error: { code: 4001, message: 'The user rejected the request' } },
                          { frameId: req.frameId }).catch(() => {});
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (!msg || msg.type !== 'art-req' || sender.id !== chrome.runtime.id || !sender.tab) return false;
  handle(msg, sender).then(reply, (e) => reply(err(-32603, String(e && e.message || e))));
  return true;
});
