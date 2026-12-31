/* ArtCoin Wallet popup. Keys, addresses, signing and the encrypted store come from core.js, which is cut out of the
   web wallet unchanged, so both share one storage format and wallets made in either appear in the other. */
'use strict';
const EXPLORERS = { mainnet: 'https://explorer.artcoin.network', testnet: 'https://testnet-explorer.artcoin.network' };
const NODES = { mainnet: 'https://node1.artcoin.network', testnet: 'https://seed1.artcoin.network' };
const explorer = () => EXPLORERS[currentNetwork()] || EXPLORERS.testnet;
const lockMs = () => (Number(localStorage.getItem('aw_lock_min')) || 15) * 60 * 1000;   // auto-lock after N minutes without use
const hasChrome = typeof chrome !== 'undefined' && chrome.storage && chrome.storage.session;
const IS_WEB = !hasChrome && /^https?:/.test(location.protocol);
/* The unlocked session. In the extension: chrome.storage.session (memory only, survives closing the popup). On the web page:
   sessionStorage (this tab only, gone when the tab closes), so a reload does not lock the wallet. */
const Sess = hasChrome ? {
  get: async (k) => (await chrome.storage.session.get(k))[k],
  set: async (k, v) => chrome.storage.session.set({ [k]: v }),
  del: async (k) => chrome.storage.session.remove(k),
} : {
  get: async (k) => { try { return JSON.parse(sessionStorage.getItem('aw_sess_' + k)); } catch (e) { return null; } },
  set: async (k, v) => { try { sessionStorage.setItem('aw_sess_' + k, JSON.stringify(v)); } catch (e) {} },
  del: async (k) => { try { sessionStorage.removeItem('aw_sess_' + k); } catch (e) {} },
};
const MAINNET_LAUNCH = 1799159880;   // C.LAUNCH_TIMESTAMP: until then an unreachable mainnet is reported as not started
/* A new wallet starts on the mainnet; the testnet is chosen with the network button. Only a page served by another site than the
   mainnet's own (the testnet explorer, a local node) starts on the testnet, because that site is its node. */
if (!localStorage.getItem('aw_network')) {
  const site = /^https?:/.test(location.protocol) && !window.ART_APP, main = !site || [EXPLORERS.mainnet, 'https://wallet.artcoin.network'].includes(location.origin);
  localStorage.setItem('aw_network', main ? 'mainnet' : 'testnet');
  if (!site && !localStorage.getItem('aw_node_url')) localStorage.setItem('aw_node_url', NODES.mainnet);
}
const notStarted = () => currentNetwork() === 'mainnet' && Date.now() / 1000 < MAINNET_LAUNCH;
/* Earlier versions stored an explorer's address (it forwards to the node) or the seed's IP as their default node. Replace
   it with the network's own address; a node the user entered stays. */
(() => {
  const old = u => ['https://artcoinexplorer.vercel.app', 'http://149.28.21.138', EXPLORERS.testnet, EXPLORERS.mainnet].includes(String(u || '').replace(/\/+$/, ''));
  for (const n of ['mainnet', 'testnet']) {
    const k = 'aw_node_' + n;
    if (old(localStorage.getItem(k))) localStorage.removeItem(k);
  }
  const u = localStorage.getItem('aw_node_url'), n = currentNetwork();
  if (NODES[n] && old(u)) localStorage.setItem('aw_node_url', localStorage.getItem('aw_node_' + n) || NODES[n]);
})();

let S = null;            // unlocked session {address, label, privHex, pubHex, keys: {address: privHex of every unlocked wallet}}
let info = null;         // last /address reply
let feeTiers = null, feePick = 'med', pending = null, nftPick = null, unlockAddr = null;
let extra = null;        // last assets / staking / prices for the current address
let stakeTo = null, unstakeFrom = null, tokenPick = null;
const hist = [];

/* ---------- screens ---------- */
function show(id, push = true, keepTrack = false) {
  if (id === 'done' && !keepTrack) { trackHash = null; resetDone(); $('d-track').classList.add('hidden'); $('d-exp').classList.add('hidden'); }
  const cur = document.querySelector('.scr.on');
  if (push && cur && cur.id !== 's-' + id) hist.push(cur.id.slice(2));
  document.querySelectorAll('.scr').forEach(e => e.classList.toggle('on', e.id === 's-' + id));
  $('menu').classList.add('hidden');
  const f = document.querySelector('#s-' + id + ' :is(input:not([type=checkbox]),textarea):not(:disabled)');   // the first field, whichever comes first
  if (f && !(f.closest('.hidden'))) setTimeout(() => { if (!document.activeElement || document.activeElement === document.body) f.focus(); }, 30);
  if (id !== 'home') stopPoll();
  ({ create: () => prepPw('c'), import: () => prepPw('i'), home: renderHome, send: openSend, receive: openReceive, accounts: renderAccounts, settings: openSettings,
     stake: openStake, vpick: openPick, stakeamt: openStakeAmt, token: openToken, wmanage: openManage, privacy: openPrivacy, request: openRequest })[id]?.();
  if (id !== 'privacy') hideSecret();
}
function back() { const p = hist.pop(); if (p) show(p, false); else home(); }
function home() { hist.length = 0; if (S) show('home', false); else start(); }
function toastMsg(t) { const e = $('toast'); e.textContent = t; e.classList.add('show'); clearTimeout(toastMsg.t); toastMsg.t = setTimeout(() => e.classList.remove('show'), 1800); }
const short = a => a ? a.slice(0, 8) + '…' + a.slice(-6) : '';
const err = (id, m) => { $(id).textContent = m || ''; };
function busy(btn, on, label) { btn.disabled = on; if (on) { btn.dataset.l = btn.textContent; btn.textContent = label || '…'; } else if (btn.dataset.l) btn.textContent = btn.dataset.l; }

/* ---------- session: one unlock opens every wallet that shares the password ---------- */
async function saveSession() { if (!S) return; await Sess.set('s', { ...S, until: Date.now() + lockMs() }); await syncDappState(S.address); }
/* what connected websites may read (background.js / content.js): the selected address and the network, never a key */
async function syncDappState(address) {
  if (!hasChrome || !chrome.storage.local) return;
  const want = expectedChain(), next = { address: address || null, network: want.network, chainId: want.chainId || null, node: getNodeUrl() };
  const cur = (await chrome.storage.local.get('aw_state')).aw_state || {};
  if (JSON.stringify(cur) !== JSON.stringify(next)) await chrome.storage.local.set({ aw_state: next });
}
async function loadSession() {
  const r = await Sess.get('s');
  if (!r || r.until < Date.now() || !getWalletRec(r.address)) { await Sess.del('s'); return null; }
  const keys = {};
  for (const [a, k] of Object.entries(r.keys || {})) if (getWalletRec(a) && /^[0-9a-f]{64}$/.test(k)) keys[a] = k;
  keys[r.address] = r.privHex;
  return { ...r, keys };
}
/* A page that stays open (the web wallet, the Android app in the background) locks by itself too: the popup closes, they do not. */
let lastUse = Date.now();
['pointerdown', 'keydown'].forEach(t => document.addEventListener(t, () => { lastUse = Date.now(); }, true));
function lockIfIdle() { if (S && Date.now() - lastUse > lockMs()) { lock(); return true; } return false; }
setInterval(lockIfIdle, 5000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) lockIfIdle(); });
async function lock() { S = null; info = null; extra = null; stopPoll(); closeSheets(); await Sess.del('s'); start(); }
const usable = (rec) => rec && /^[0-9a-f]{192}$/.test(rec.publicKeyHex || '');
// make `addr` the open wallet; its key must already be in the session
async function useWallet(addr) {
  const rec = getWalletRec(addr), keys = (S && S.keys) || {};
  if (!rec || !keys[addr]) return false;
  if (!S || S.address !== addr) { info = null; extra = null; actRows = null; nftRows = null; }
  S = { address: addr, label: rec.label, privHex: keys[addr], pubHex: rec.publicKeyHex, keys };
  localStorage.setItem('aw_popup_last', addr);
  await saveSession();
  return true;
}
// after an unlock: the same password opens the other wallets too (one by one in the background; each takes ~0.3 s)
async function unlockOthers(pw) {
  for (const a of getIndex()) {
    if (!S || S.keys[a]) continue;
    const rec = getWalletRec(a); if (!usable(rec)) continue;
    try { const sec = parseSecret(await decryptSecret(pw, rec)); if (S) { S.keys[a] = sec.priv; await saveSession(); } } catch (e) { /* another password */ }
  }
  if (!$('sheet').classList.contains('hidden')) renderSheet();
}

async function start() {
  const s = await loadSession();
  if (s) { S = s; await saveSession(); hist.length = 0; return show('home', false); }
  const idx = getIndex();
  if (!idx.length) return show('welcome', false);
  const last = localStorage.getItem('aw_popup_last');
  const pick = idx.includes(last) ? last : idx[0];
  await syncDappState(pick);
  askUnlock(pick);
}
function askUnlock(addr) {
  unlockAddr = addr; const rec = getWalletRec(addr);
  $('u-who').textContent = (rec && rec.label ? rec.label + ' · ' : '') + short(addr);
  $('u-note').classList.toggle('hidden', !S); $('u-cancel').classList.toggle('hidden', !S); $('u-switch').classList.toggle('hidden', !!S);
  $('u-pass').value = ''; err('u-err'); show('unlock', !!S);
}
async function doUnlock() {
  const b = $('u-go'); busy(b, true, 'Unlocking…');
  try {
    const rec = getWalletRec(unlockAddr), pw = $('u-pass').value;
    if (!usable(rec) || !isValidAddress(unlockAddr)) {
      busy(b, false); return err('u-err', 'This wallet uses an earlier ArtCoin address format: import it again from its seed phrase');
    }
    const sec = parseSecret(await decryptSecret(pw, rec));
    if ((rec.iter || KDF_ITER_LEGACY) < KDF_ITER) { try { saveWalletRec({ ...rec, ...(await encryptSecret(pw, packSecret(sec.priv, sec.seed, sec.scheme))) }); } catch (_) {} }
    const keys = (S && S.keys) || {}; keys[unlockAddr] = sec.priv;
    S = { ...(S || {}), keys };
    await useWallet(unlockAddr);
    $('u-pass').value = ''; hist.length = 0; show('home', false);
    unlockOthers(pw);
  } catch (e) { err('u-err', 'Wrong password'); }
  busy(b, false);
}

/* ---------- create / import ---------- */
// while a wallet is open, a new one takes the same password (checked against the open wallet), so switching needs none
function prepPw(pre) {
  const same = !!S;
  $(pre + '-p1l').textContent = same ? 'Your wallet password' : 'New password';
  $(pre + '-p1').placeholder = same ? 'The password you unlock with' : 'At least 8 characters';
  $(pre + '-p1').autocomplete = same ? 'current-password' : 'new-password';
  $(pre + '-p2w').classList.toggle('hidden', same); $(pre + '-same').classList.toggle('hidden', !same);
}
async function checkPw(p1, p2, id) {
  if (S) {
    try { await decryptSecret(p1, getWalletRec(S.address)); return true; }
    catch (e) { err(id, 'This is not the password of your open wallet'); return false; }
  }
  if (p1.length < 8) { err(id, 'The password needs at least 8 characters'); return false; }
  if (p1 !== p2) { err(id, 'The passwords do not match'); return false; }
  return true;
}
let newWallet = null;
async function doCreate() {
  const p1 = $('c-p1').value, p2 = $('c-p2').value; err('c-err');
  const b = $('c-go'); busy(b, true, 'Creating…');
  if (!(await checkPw(p1, p2, 'c-err'))) return busy(b, false);
  const { priv, pub, address, seed } = await phraseWallet(entropyToMnemonic(randomHex(16)), 'bip44');
  const label = $('c-name').value.trim() || 'Account ' + (getIndex().length + 1);
  saveWalletRec({ address, label, publicKeyHex: pub, backedUp: false, ...(await encryptSecret(p1, packSecret(priv, seed, 'bip44'))) });
  newWallet = { address, priv };
  $('seedWords').innerHTML = seed.split(' ').map(w => `<li>${esc(w)}</li>`).join('');
  $('seedOk').checked = false; $('seedDone').disabled = true;
  ['c-name', 'c-p1', 'c-p2'].forEach(i => $(i).value = '');
  busy(b, false); show('seed');
}
async function seedDone() {
  const rec = getWalletRec(newWallet.address); if (rec) { rec.backedUp = true; saveWalletRec(rec); }
  $('seedWords').innerHTML = '';
  const keys = (S && S.keys) || {}; keys[newWallet.address] = newWallet.priv; S = { ...(S || {}), keys };
  await useWallet(newWallet.address); newWallet = null; hist.length = 0; show('home', false);
}
async function doImport() {
  const raw = $('i-secret').value.trim().toLowerCase().replace(/\s+/g, ' '), p1 = $('i-p1').value, p2 = $('i-p2').value; err('i-err');
  let priv, seed = '', rescue = NO_RESCUE_HEX, found = null;
  try {
    // the 128-character key from the web wallet's "Show private key" = private key + rescue commitment and restores the same address;
    // 64 characters alone give the no-rescue address, a different one for any wallet made from a seed phrase (docs/29-address-v1.md)
    const pk = raw.replace(/ /g, '').match(/^([0-9a-f]{64})([0-9a-f]{64})?$/);
    if (pk) {
      priv = pk[1]; if (pk[2]) rescue = pk[2];
      else if (window.__pkNoRescueOk !== raw) { window.__pkNoRescueOk = raw; return err('i-err', 'A 64-character key restores a different address than a seed wallet, and that address has no rescue key: if a quantum computer ever forces ECDSA off, its coins cannot be recovered. Use the 12/24 words or the 128-character key. Press Import again only if this key never had a seed phrase.'); }
    }
    else { seed = raw; mnemonicToEntropy(seed); }           // a mistyped phrase is refused here
  } catch (e) { return err('i-err', e.message); }
  const b = $('i-go'); busy(b, true, 'Importing…');
  if (!(await checkPw(p1, p2, 'i-err'))) return busy(b, false);
  if (seed) {
    try { found = await walletsOfPhrase(seed, $('i-scheme').value); }
    catch (e) { busy(b, false); return err('i-err', e.message); }
  } else {
    const pub = pubKeyFromPriv(priv) + rescue; found = [{ priv, pub, address: deriveAddress(pub), seed: '', scheme: '' }];
  }
  const address = found[0].address; priv = found[0].priv;
  const label = $('i-name').value.trim() || (getWalletRec(address) || {}).label || 'Account ' + (getIndex().length + 1);
  for (const w of found) {
    saveWalletRec({ address: w.address, label: w === found[0] ? label : label + ' (earlier)', publicKeyHex: w.pub, backedUp: true,
                    ...(await encryptSecret(p1, packSecret(w.priv, w.seed, w.scheme))) });
  }
  ['i-secret', 'i-name', 'i-p1', 'i-p2'].forEach(i => $(i).value = '');
  const keys = (S && S.keys) || {}; for (const w of found) keys[w.address] = w.priv; S = { ...(S || {}), keys };
  busy(b, false);
  if (found[1]) toastMsg('This phrase was used in both versions: both accounts were added'); await useWallet(address); hist.length = 0; show('home', false);
}

/* ---------- home ---------- */
function avatar(addr) { const h = parseInt(sha256Utf8(addr).slice(0, 6), 16); return `linear-gradient(135deg,hsl(${h % 360} 70% 55%),hsl(${(h >> 8) % 360} 70% 45%))`; }
let actRows = null, actPend = [], actLimit = 25, actMore = false, nftRows = null, nftTotal = 0, chainTip = 0, lockedTip = 0;
function renderHome() {
  if (!S) return start();
  $('h-name').textContent = S.label || 'Account';
  $('h-short').textContent = short(S.address);
  $('h-ava').style.background = avatar(S.address);
  $('h-addr').textContent = short(S.address) + '  ⧉';
  $('h-net').querySelector('span').textContent = currentNetwork() === 'mainnet' ? 'Mainnet' : 'Testnet';
  if ((!info || info.address !== S.address) && loadView(S.address)) { renderAssets(); renderActivity(); $('h-sub').textContent = 'Updating…'; }
  else if (!info || info.address !== S.address) {
    $('h-bal').innerHTML = '—'; $('h-sub').textContent = ''; $('h-nftn').textContent = ''; $('h-pend').textContent = '';
    $('t-ast').innerHTML = $('t-act').innerHTML = '<div class="skel"></div><div class="skel"></div><div class="skel"></div>';
    $('t-ast').dataset.h = $('t-act').dataset.h = '';
    $('t-nft').innerHTML = ''; $('nft-more').classList.add('hidden'); actLimit = 25; actPend = [];
  } else { renderAssets(); renderActivity(); }
  refresh(true);
  startPoll();
}
/* Refreshing: a tiny /chainlock call every few seconds; the address itself is reloaded only when a block arrives, while one
   of its transactions is still pending, or once a minute. The old page reloaded everything every 15 s and redrew it all. */
let pollT = null, lastFull = 0, busyRefresh = false, stale = false;
// The last balance and activity seen for an address (per network), shown the moment the popup opens and replaced as soon
// as the node answers. Public data only: what the explorer shows for the address.
const viewKey = (addr) => 'aw_view_' + currentNetwork() + '_' + getNodeUrl() + '_' + addr;
function saveView(addr) {
  try { if (info && info.address === addr) localStorage.setItem(viewKey(addr), JSON.stringify({ at: Date.now(), info, act: (actRows || []).slice(0, 25), pend: actPend })); } catch (e) {}
}
function loadView(addr) {
  try {
    const v = JSON.parse(localStorage.getItem(viewKey(addr)) || 'null');
    if (!v || !v.info || v.info.address !== addr) return false;
    info = v.info; actRows = v.act || []; actPend = v.pend || []; stale = true; return true;
  } catch (e) { return false; }
}
function startPoll() { stopPoll(); pollT = setInterval(poll, 4000); }
function stopPoll() { clearInterval(pollT); pollT = null; }
async function poll() {
  if (!S || document.hidden || !$('s-home').classList.contains('on')) return;
  try {
    const c = await getJson('/chainlock');
    const moved = c.tip !== chainTip; chainTip = c.tip; lockedTip = c.locked_height || 0;
    if (moved || actPend.length || Date.now() - lastFull > 60000) refresh(false);
    $('h-net').className = 'net ok';
  } catch (e) { $('h-net').className = 'net bad'; }
}
async function refresh(full) {
  if (!S || busyRefresh) return;
  busyRefresh = true;
  const addr = S.address;
  try {
    // the balance shows as soon as /address answers; the activity list follows on its own (it used to wait for both)
    const tP = getJson(`/address/${addr}/txs?limit=${actLimit}`).catch(() => null);
    const d = await getJson(`/address/${addr}?nft_limit=1`);
    if (!S || S.address !== addr) return;
    info = { ...d, address: addr }; lastFull = Date.now(); stale = false;
    $('h-net').className = 'net ok';
    if (nftRows === null || d.nft_count !== nftTotal) loadNfts(true);
    renderAssets();
    tP.then(t => {
      if (!t || !S || S.address !== addr) return;
      actRows = t.txs || []; actPend = t.pending || []; actMore = (t.total || 0) > actRows.length; if (t.height) chainTip = t.height;
      renderAssets(); renderActivity(); saveView(addr);
    });
    saveView(addr);
    if (full || !extra || extra.address !== addr || Date.now() - (extra.at || 0) > 120000) loadExtra(addr);
  } catch (e) {
    $('h-net').className = 'net bad';
    if (!info && notStarted()) { $('h-bal').innerHTML = '—'; $('t-ast').innerHTML = $('t-act').innerHTML = '<div class="empty">The mainnet has not started yet.<br>Your address is ready for it.<br><button class="btn ghost" data-net="testnet">Try the testnet</button></div>'; }
    else if (!info) { $('h-bal').innerHTML = '—'; $('t-ast').innerHTML = $('t-act').innerHTML = `<div class="empty">${esc(e.message || 'Cannot reach the node')}<br><span class="small">${esc(getNodeUrl())}</span></div>`; }
    else if (stale) $('h-sub').textContent = 'Last known balance · the node is not answering';
  } finally { busyRefresh = false; }
}
const TL = { token_transfer: 'Token transfer', token_multisend: 'Token transfer', art_multisend: 'Multi-send', transfer: 'Transfer', coinbase: 'Mining reward', nft_transfer: 'NFT transfer', validator_reg: 'Validator registration', stake: 'Stake', unstake: 'Unstake', unstake_release: 'Unstake returned', staker_reward: 'Staking reward', validator_reward: 'Validator reward', claim: 'Claim rewards' };
const pretty = (t) => TL[t] || String(t || '').replace(/_/g, ' ').replace(/^./, c => c.toUpperCase());
// a token's symbol and decimals, from the tokens this address holds (others show their raw units)
function tokMeta(asset) { const t = extra && extra.tokens.find(x => x.asset === asset); return t ? { sym: t.symbol, dec: t.decimals } : null; }
/* one line of the activity list: what happened, in words */
function describe(t) {
  const me = S.address, dir = t.direction || (t.sender === me ? (t.recipient === me ? 'self' : 'out') : 'in');
  const p = t.payload || {}, tt = t.tx_type;
  let title = pretty(tt), val = '', cls = dir === 'in' ? 'in' : 'out', peer = '';
  if (tt === 'coinbase' || /reward|release/.test(tt)) { cls = 'sys'; val = '+₳' + fmtArt(t.amount); }
  else if (tt === 'transfer') { title = dir === 'in' ? 'Received' : dir === 'self' ? 'To yourself' : 'Sent'; peer = dir === 'in' ? t.sender : t.recipient; val = (dir === 'in' ? '+' : '−') + '₳' + fmtArt(t.amount); }
  else if (tt === 'nft_transfer') { title = dir === 'in' ? 'NFT received' : 'NFT sent'; peer = dir === 'in' ? t.sender : t.recipient; val = 'NFT'; }
  else if ((tt === 'token_transfer') && p.asset) {
    const m = tokMeta(p.asset), inn = p.to === me && t.sender !== me; cls = inn ? 'in' : 'out';
    title = inn ? 'Token received' : 'Token sent'; peer = inn ? t.sender : p.to;
    val = (inn ? '+' : '−') + (m ? fmtUnits(p.amount, m.dec) + ' ' + m.sym : String(p.amount) + ' units');
  }
  else if (tt === 'claim') { cls = 'sys'; val = t.claimed_amount != null ? '+₳' + fmtArt(t.claimed_amount) : ''; }   // a claim carries no amount: the node reports what it paid
  else if (tt === 'stake' || tt === 'unstake') { val = p.amount ? '₳' + fmtArt(p.amount) : ''; peer = p.validator || ''; cls = 'sys'; }
  else if (t.sender === me && t.amount) val = '−₳' + fmtArt(t.amount);
  return { title, val, cls, peer, dir };
}
function dayLabel(ts) {
  const d = new Date(ts * 1000), n = new Date(), y = new Date(Date.now() - 864e5);
  if (d.toDateString() === n.toDateString()) return 'Today';
  if (d.toDateString() === y.toDateString()) return 'Yesterday';
  return d.toLocaleDateString(undefined, { month: 'long', day: 'numeric', year: d.getFullYear() === n.getFullYear() ? undefined : 'numeric' });
}
let txIndex = [];
function txRow(t, i, pending) {
  const x = describe(t), when = t.timestamp ? new Date(t.timestamp * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }) : '';
  const chip = pending ? (t.instant_locked ? '<span class="chip inst">⚡ Instant</span>' : '<span class="chip pend">Pending</span>') : '';
  const sub = [x.peer ? (x.dir === 'in' ? 'From ' : 'To ') + (contactName(x.peer) || short(x.peer)) : '', when].filter(Boolean).join(' · ');
  const ic = x.cls === 'in' ? '↓' : x.cls === 'sys' ? '◆' : '↑';
  return `<div class="row click${pending ? ' pending' : ''}" data-tx="${i}"><div class="ic ${x.cls}">${ic}</div><div class="mid"><div>${esc(x.title)}${chip}</div><div>${esc(sub)}</div></div><div class="val${x.cls === 'in' ? ' in' : ''}">${esc(x.val)}</div></div>`;
}
function renderActivity() {
  if (!S || actRows === null) return;
  txIndex = [...actPend.map(t => ({ ...t, _p: 1 })), ...actRows];
  $('h-pend').textContent = actPend.length ? actPend.length : '';
  $('h-pend').className = actPend.length ? 'pend' : '';
  if (!txIndex.length) { $('t-act').innerHTML = '<div class="empty">No transactions yet</div>'; return; }
  let html = '', lastDay = '';
  if (actPend.length) html += '<div class="daysep">Pending</div>' + actPend.map((t, i) => txRow(t, i, true)).join('');
  actRows.forEach((t, j) => {
    const dl = t.timestamp ? dayLabel(t.timestamp) : '';
    if (dl !== lastDay) { html += `<div class="daysep">${esc(dl)}</div>`; lastDay = dl; }
    html += txRow(t, actPend.length + j, false);
  });
  if (actMore) html += '<button class="morebtn" id="act-more">Show more</button>';
  const box = $('t-act');
  if (box.dataset.h !== html) { box.innerHTML = html; box.dataset.h = html; }     // redraw only when something changed
}
async function moreActivity() { actLimit = Math.min(actLimit + 25, 100); const b = $('act-more'); if (b) busy(b, true, 'Loading…'); await refresh(false); }
/* one transaction */
let txPick = null;
async function openTx(t) {
  txPick = t; show('tx');
  const x = describe(t);
  $('tx-title').textContent = x.title; $('tx-amt').textContent = x.val || '—';
  const rows = [];
  const add = (k, v, cp) => rows.push(`<div><span>${esc(k)}</span><b${cp ? ` class="mono cp" data-copy="${esc(cp)}"` : ''}>${esc(v)}</b></div>`);
  add('Type', pretty(t.tx_type));
  if (t.sender && t.sender !== '0'.repeat(64)) add('From', t.sender === S.address ? 'This wallet' : (contactName(t.sender) ? contactName(t.sender) + ' · ' : '') + short(t.sender), t.sender);
  const to = (t.payload && t.payload.to) || t.recipient;
  if (to && /^ART1/.test(to)) add('To', to === S.address ? 'This wallet' : (contactName(to) ? contactName(to) + ' · ' : '') + short(to), to);
  if (t.payload && t.payload.validator) add('Validator', short(t.payload.validator), t.payload.validator);
  if (t.fee) add('Network fee', '₳' + fmtArt(t.fee));
  if (t.timestamp) add('Time', new Date(t.timestamp * 1000).toLocaleString());
  if (t.memo) add('Reference', t.memo);
  if (t.nft_id) add('NFT', short(t.nft_id), t.nft_id);
  if (t.block_idx !== undefined) add('Block', '#' + t.block_idx);
  add('Hash', short(t.tx_hash), t.tx_hash);
  $('tx-rows').innerHTML = rows.join('');
  setTxStat(t);
  if (t._p) {               // pending: follow it while the screen is open
    const h = t.tx_hash, tick = async () => {
      if (!txPick || txPick.tx_hash !== h || !$('s-tx').classList.contains('on')) return;
      try { const d = await getJson('/tx/' + h); if (d.status === 'dropped') { txPick = { ...t, ...d, _p: 0, _dropped: 1 }; setTxStat(txPick); return; } if (d.status !== 'pending') { txPick = { ...t, ...d, _p: 0 }; setTxStat(txPick); return; } txPick.instant_locked = !!(d.instant && d.instant.locked); setTxStat(txPick); } catch (e) {}
      setTimeout(tick, 2000);
    };
    setTimeout(tick, 1500);
  }
}
function setTxStat(t) {
  const e = $('tx-stat');
  if (t._dropped) { e.className = 'txstat wait'; e.textContent = 'Not sent: a higher fee took its place in a full mempool. Nothing was spent; send it again.'; return; }
  if (t._p) { e.className = 'txstat ' + (t.instant_locked ? 'inst' : 'wait'); e.textContent = t.instant_locked ? '⚡ Instant-locked: safe to rely on, waiting for its block' : 'Pending: waiting for a block'; return; }
  const fin = lockedTip && t.block_idx <= lockedTip;
  const conf = t.confirmations || (chainTip && t.block_idx !== undefined ? chainTip - t.block_idx + 1 : 0);
  e.className = 'txstat ok'; e.textContent = (fin ? '✓ Final (ChainLocked)' : '✓ Confirmed') + (conf ? ' · ' + conf + ' confirmation' + (conf === 1 ? '' : 's') : '');
}
/* NFTs: a page at a time */
async function loadNfts(reset) {
  if (!S) return;
  const addr = S.address, off = reset ? 0 : (nftRows || []).length;
  try {
    const d = await getJson(`/address/${addr}/nfts?limit=48&offset=${off}`);
    if (!S || S.address !== addr) return;
    nftRows = reset ? d.nfts : [...(nftRows || []), ...d.nfts]; nftTotal = d.all;
    renderNfts(reset);
  } catch (e) { /* keep what is shown */ }
}
function renderNfts(reset) {
  $('h-nftn').textContent = nftTotal ? nftTotal : '';
  const box = $('t-nft');
  if (!nftRows || !nftRows.length) { box.innerHTML = '<div class="empty" style="grid-column:1/-1">No NFTs yet</div>'; $('nft-more').classList.add('hidden'); return; }
  if (reset) box.innerHTML = '';
  for (let i = box.children.length; i < nftRows.length; i++) {
    const n = nftRows[i], t = document.createElement('div'); t.className = 't';
    const c = document.createElement('canvas'); drawGrid(c, n.grid || hashToGrid(n.art_hash || n.nft_id), n.rarity);
    t.appendChild(c); t.appendChild(document.createTextNode(n.rarity + (n.staked_to ? ' · locked' : '')));
    t.onclick = () => { nftPick = n; show('nft'); openNft(); };
    box.appendChild(t);
  }
  $('nft-more').classList.toggle('hidden', nftRows.length >= nftTotal);
}

/* ---------- assets: ART first, then the native tokens this address holds ---------- */
const big = (v) => { try { return BigInt(v || 0); } catch (e) { return 0n; } };
const artFloat = (sat) => Number(sat) / 1e8;
// Every node request has a deadline: one stalled request (a busy node, a dead connection) used to hold the whole screen
// on its placeholders. A timeout or network error is tried once more; an HTTP error answer is not.
async function fetchT(url, ms = 8000, opts = {}) {
  const ac = new AbortController(), t = setTimeout(() => ac.abort(), ms);
  try { return await fetch(url, { ...opts, signal: ac.signal }); }
  catch (e) { throw new Error(e && e.name === 'AbortError' ? 'The node did not answer in time' : 'Cannot reach the node'); }
  finally { clearTimeout(t); }
}
async function getJson(path, ms = 8000) {
  let r;
  try { r = await fetchT(getNodeUrl() + path, ms); }
  catch (e) { await new Promise(ok => setTimeout(ok, 400)); r = await fetchT(getNodeUrl() + path, ms); }
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}
// units of a token -> "12.5"
function fmtUnits(u, dec) { let x = big(u).toString(); if (!dec) return x; x = x.padStart(dec + 1, '0'); const f = x.slice(-dec).replace(/0+$/, ''); return x.slice(0, -dec) + (f ? '.' + f : ''); }
function parseUnits(s, dec) {
  s = String(s).trim().replace(',', '.');
  if (!new RegExp('^\\d+(\\.\\d{1,' + Math.max(dec, 0) + '})?$').test(s) || (dec === 0 && s.includes('.'))) return null;
  const [w, f = ''] = s.split('.'); return BigInt(w) * 10n ** BigInt(dec) + BigInt((f + '0'.repeat(dec)).slice(0, dec) || '0');
}
const canon = (o) => JSON.stringify(Object.fromEntries(Object.keys(o).sort().map(k => [k, o[k]])));

async function loadExtra(addr) {
  const [assets, staker, pools, vals, price] = await Promise.all([
    getJson('/assets/address/' + addr).catch(() => null), getJson('/staker/' + addr).catch(() => null),
    getJson('/amm/pools?limit=500').catch(() => null), getJson('/validators').catch(() => null), usdPrice(),
  ]);
  if (!S || S.address !== addr) return;
  const spot = {};
  for (const p of (pools && pools.pools) || []) if (big(p.token) > 0n) spot[p.asset] = (big(p.art) * 10n ** BigInt(p.decimals)) / big(p.token);  // artoshi per whole token
  extra = { at: Date.now(), address: addr, tokens: (assets && assets.tokens) || [], lp: (assets && assets.lp_shares) || [], spot, staker, vals: (vals && vals.validators) || [], price };
  renderAssets();
  if ($('s-stake').classList.contains('on')) renderStake();
}
async function usdPrice() {
  const u = (localStorage.getItem('aw_price_url') || '').trim();
  if (!u) return null;
  try {
    const d = await (await fetchT(u, 6000)).json();
    const v = Number(d.usd ?? d.price ?? (d.artcoin && d.artcoin.usd) ?? (d.data && d.data.price));
    return isFinite(v) && v > 0 ? v : null;
  } catch (e) { return null; }
}
function tokenValue(t) { const p = extra && extra.spot[t.asset]; return p === undefined ? null : (big(t.balance) * p) / 10n ** BigInt(t.decimals); }
function money(sat) {
  const unit = localStorage.getItem('aw_unit') === 'usd' ? 'usd' : 'art';
  if (unit === 'usd') return extra && extra.price ? '$' + (artFloat(sat) * extra.price).toLocaleString('en-US', { maximumFractionDigits: 2, minimumFractionDigits: 2 }) : '$—';
  return '₳' + fmtShortArt(sat);
}
// totals: 2 decimals from 1 ART up, more below it (the exact amounts are one tap away)
function fmtShortArt(sat) {
  const x = artFloat(sat);
  return x >= 1 || x === 0 ? x.toLocaleString('en-US', { maximumFractionDigits: 2, minimumFractionDigits: 2 }) : x.toLocaleString('en-US', { maximumFractionDigits: 6 });
}
/* What this address has sent or is about to receive in payments that wait for a block. The node's balance still holds the
   sent ART until then; the wallet takes it off at once (the node would refuse to spend it twice). If a payment leaves the
   mempool without being mined, it leaves this list too and the ART is available again. */
function waiting() {
  const me = S && S.address, r = { out: 0n, back: 0n, inn: 0n, inst: true };
  if (!info || info.address !== me) return r;
  let own = actPend.filter(t => t.sender === me);
  // the balance and this list come in two answers: when a block arrived in between, the earliest of them are in the balance already
  if (Number.isInteger(info.next_nonce) && Number.isInteger(info.nonce)) {
    const n = Math.max(0, info.next_nonce - 1 - info.nonce);
    own = n ? own.slice(-n) : [];
  }
  for (const t of own) { r.out += big(t.amount) + big(t.fee); if (t.recipient === me) r.back += big(t.amount); }
  for (const t of actPend) if (t.sender !== me && t.recipient === me && t.tx_type === 'transfer') { r.inn += big(t.amount); if (!t.instant_locked) r.inst = false; }
  return r;
}
function spendable() { const v = big(info && info.balance) - waiting().out; return v > 0n ? v : 0n; }
function renderAssets() {
  if (!info || !S) return;
  const b = info.breakdown || {};
  const utxo = big(b.utxo ?? info.balance), locked = big(b.locked), claim = big(b.unclaimed_staker_rewards) + big(b.unclaimed_validator_earnings), mat = big(b.immature);
  const toks = (extra && extra.address === S.address) ? extra.tokens : [];
  let tokArt = 0n;
  for (const t of toks) { const v = tokenValue(t); if (v) tokArt += v; }
  const w = waiting(), gone = w.out - w.back, left = utxo > gone ? utxo - gone : 0n;
  const total = left + claim + tokArt;
  const usd = localStorage.getItem('aw_unit') === 'usd';
  $('h-unit').textContent = usd ? 'USD ⇄ ART' : 'ART ⇄ USD';
  $('h-bal').innerHTML = esc(money(total)) + (usd ? '' : '<span>ART</span>');
  const want = expectedChain();
  if (info.chain_id && want.chainId && info.chain_id !== want.chainId) {
    $('h-net').className = 'net bad'; $('h-sub').innerHTML = `<span class="netwarn">${want.network === 'mainnet' ? 'This node is not on mainnet (mainnet is not live yet).' : 'This node is on another network.'} Nothing can be signed.</span>`;
    return renderAssetsList(left, claim, locked, toks, usd);
  }
  $('h-sub').textContent = usd && !(extra && extra.price) ? 'No USD price yet (Settings)' :
    ['Available ₳' + fmtArt(spendable()), w.out > 0n ? 'sending ₳' + fmtArt(w.out) : '', w.inn > 0n ? 'receiving ₳' + fmtArt(w.inn) + (w.inst ? ' ⚡' : '') : '', locked > 0n ? 'staked ₳' + fmtArt(locked) : '', mat > 0n ? 'maturing ₳' + fmtArt(mat) : ''].filter(Boolean).join(' · ');
  renderAssetsList(left, claim, locked, toks, usd);
}
function renderAssetsList(utxo, claim, locked, toks, usd) {
  const art = `<div class="row art click" data-go="stake"><div class="tic">₳</div><div class="mid"><div>ArtCoin</div><div>${esc(['₳' + fmtArt(spendable()) + ' available', locked > 0n ? '₳' + fmtArt(locked) + ' staked' : '', claim > 0n ? '₳' + fmtArt(claim) + ' to claim' : ''].filter(Boolean).join(' · '))}</div></div>
    <div class="val"><div>${esc(fmtArt(utxo + claim))} ART</div><div>${esc(usd ? money(utxo + claim) : '')}</div></div></div>`;
  const rows = toks.map((t, i) => {
    const v = tokenValue(t), h = parseInt(sha256Utf8(t.asset).slice(0, 4), 16) % 360;
    return `<div class="row click" data-tok="${i}"><div class="tic" style="background:hsl(${h} 55% 45%)">${esc(t.symbol.slice(0, 3))}</div><div class="mid"><div>${esc(t.name)}</div><div>${esc(t.symbol)} · ${esc(short(t.asset))}</div></div>
      <div class="val"><div>${esc(fmtUnits(t.balance, t.decimals))} ${esc(t.symbol)}</div><div>${v === null ? 'no market' : esc(money(v))}</div></div></div>`;
  }).join('');
  const html = art + (toks.length ? `<div class="secthead">Tokens · ${toks.length}</div>` + rows : (extra ? '<div class="empty small">No other tokens yet</div>' : ''));
  if ($('t-ast').dataset.h !== html) { $('t-ast').innerHTML = html; $('t-ast').dataset.h = html; }
}

/* ---------- staking ---------- */
const vname = (a) => { const v = extra && extra.vals.find(x => x.address === a); return v && v.name ? v.name : short(a); };
function openStake() { err('k-err'); renderStake(); if (S) loadExtra(S.address); }
function renderStake() {
  const st = extra && extra.staker, b = (info && info.breakdown) || {};
  const stakes = (st && st.stakes) || [];
  let staked = 0n, ownExtra = 0n;
  // a validator's stake on itself is its own stake, not a delegation: the registration stake is
  // registered_validator_stake (back only when the validator exits) and every later `stake` to itself is listed among
  // its stakes and can be unstaked like any other
  const list = stakes.map(x => {
    const a = artToArtoshi(String(x.amount)), own = x.validator === S.address;
    if (own) ownExtra += a; else staked += a;
    return { v: x.validator, a, own };
  }).sort((x, y) => y.own - x.own);
  const reg = big(b.registered_validator_stake), own = reg + ownExtra;
  const unb = b.unbonding !== undefined ? big(b.unbonding) : big(b.locked) - staked - own;
  const rew = big(b.unclaimed_staker_rewards) + big(b.unclaimed_validator_earnings);
  $('k-staked').textContent = '₳' + fmtArt(staked) + (own > 0n ? ' (+₳' + fmtArt(own) + ' own validator stake)' : '');
  $('k-unb').textContent = '₳' + fmtArt(unb > 0n ? unb : 0n);
  $('k-rew').textContent = '₳' + fmtArt(rew);
  $('k-claim').classList.toggle('hidden', rew <= 0n);
  $('k-list').innerHTML = list.length ? list.map((x, i) => `<div class="mystk"><span class="dot-id" style="background:${avatar(x.v)}"></span><div class="mid"><div>${esc(vname(x.v))}${x.own ? ' <span class="muted">(yours)</span>' : ''}</div><div class="mono">${esc(short(x.v))}</div></div>
      <b>₳${esc(fmtArt(x.a))}</b> <button class="link small" data-unstake="${i}">Unstake</button> <button class="link small" data-addto="${i}">Add</button></div>`).join('')
    : own > 0n ? '' : '<p class="muted small">You are not staking yet.</p>';
  if (reg > 0n) $('k-list').innerHTML += `<p class="muted small" style="margin-top:8px">₳${esc(fmtArt(reg))} is your validator's registration stake. It returns when the validator exits.</p>`;
  renderStake.list = list;
}
function openPick() { $('v-q').value = ''; renderPick(true); }
function renderPick(shuffle) {
  const all = ((extra && extra.vals) || []).filter(v => !v.exited);
  if (shuffle) { renderPick.order = all.map(v => [Math.random(), v.address]).sort((a, b) => a[0] - b[0]).map(x => x[1]); }
  const q = $('v-q').value.trim().toLowerCase();
  const total = all.reduce((t, v) => t + Number(v.stake || 0), 0) || 1;
  const L = (renderPick.order || []).map(a => all.find(v => v.address === a)).filter(Boolean)
    .filter(v => !q || (v.name || '').toLowerCase().includes(q) || v.address.toLowerCase().includes(q));
  $('v-list').innerHTML = L.length ? L.map(v => {
    const full = v.stake_room !== null && v.stake_room !== undefined && big(v.stake_room) < 100000000n, off = !v.is_active || full;
    return `<div class="vrow${off ? ' off' : ''}" ${off ? '' : `data-pick="${v.address}"`}><span class="dot-id" style="background:${avatar(v.address)}"></span>
      <div class="mid"><div>${v.name ? esc(v.name) : '<span class="muted">Unnamed</span>'}</div><div>${(v.commission * 100).toFixed(1)}% commission · ${(Number(v.stake) / total * 100).toFixed(1)}% of stake</div></div>
      ${full ? '<span class="tag full">Full</span>' : !v.is_active ? '<span class="tag">Warming up</span>' : ''}</div>`;
  }).join('') : '<div class="empty">No validators found</div>';
}
function openStakeAmt() {
  err('sa-err'); $('sa-amt').value = '';
  const mode = unstakeFrom ? 'unstake' : 'stake', a = unstakeFrom ? unstakeFrom.v : stakeTo;
  const v = (extra && extra.vals.find(x => x.address === a)) || { address: a, commission: 0 };
  $('sa-title').textContent = mode === 'stake' ? 'Stake' : 'Unstake';
  $('sa-go').textContent = mode === 'stake' ? 'Stake' : 'Unstake';
  $('sa-max').textContent = mode === 'stake' ? 'Max' : 'All';
  $('sa-ava').style.background = avatar(a); $('sa-name').textContent = v.name || 'Unnamed validator'; $('sa-addr').textContent = short(a);
  $('sa-avail').textContent = mode === 'stake' ? 'Available: ₳' + fmtArt(spendable()) : 'Staked here: ₳' + fmtArt(unstakeFrom.a);
  const room = v.stake_room !== null && v.stake_room !== undefined ? big(v.stake_room) : null;
  $('sa-rows').innerHTML = [['Commission', (Number(v.commission) * 100).toFixed(1) + '%'],
    mode === 'stake' && room !== null ? ['Room before the 15% cap', '₳' + fmtArt(room)] : null,
    [mode === 'stake' ? 'Unstaking takes' : 'Available again after', '10 blocks'],
    ['Network fee', '₳' + fmtArt(stakeFee())]].filter(Boolean).map(([k, x]) => `<div><span>${esc(k)}</span><b>${esc(x)}</b></div>`).join('');
  openStakeAmt.room = room;
}
const stakeFee = () => BigInt(calcMinFee(canon({ amount: 2100000000000000, validator: 'ART1' + '0'.repeat(72) })));
function maxStake() {
  if (unstakeFrom) return unstakeFrom.a;
  let m = spendable() - stakeFee();
  if (openStakeAmt.room !== null && openStakeAmt.room !== undefined && openStakeAmt.room < m) m = openStakeAmt.room;
  return m > 0n ? m : 0n;
}
async function doStake() {
  err('sa-err');
  const s = $('sa-amt').value.trim().replace(',', '.');
  if (!/^\d+(\.\d{1,8})?$/.test(s)) return err('sa-err', 'Enter an amount in ART');
  const amt = artToArtoshi(s), max = maxStake(), ONE = 100000000n;
  if (amt <= 0n) return err('sa-err', 'Enter an amount');
  if (unstakeFrom) {
    const left = unstakeFrom.a - amt;
    if (left < 0n) return err('sa-err', 'At most ₳' + fmtArt(unstakeFrom.a));
    if (left > 0n && left < ONE) return err('sa-err', 'Leave nothing or at least 1 ART staked');
  } else {
    if (amt < ONE) return err('sa-err', 'The minimum stake is 1 ART');
    if (amt > max) return err('sa-err', openStakeAmt.room !== null && amt > openStakeAmt.room ? 'This validator can take at most ₳' + fmtArt(openStakeAmt.room) + ' more' : 'Not enough available ART');
  }
  const v = unstakeFrom ? unstakeFrom.v : stakeTo;
  const memo = canon({ amount: Number(amt), validator: v });
  const b = $('sa-go'); busy(b, true, 'Signing…');
  try {
    const out = await signAndSend(unstakeFrom ? 'unstake' : 'stake', '0'.repeat(64), 0n, await netFee(calcMinFee(memo)), memo);
    $('d-title').textContent = (unstakeFrom ? 'Unstaking ₳' : 'Staked ₳') + fmtArt(amt);
    $('d-text').textContent = unstakeFrom ? 'It becomes spendable 10 blocks after the next block.' : 'It counts from the next block; rewards are paid every epoch.';
    $('sa-amt').value = ''; extra = null; hist.length = 0; show('done', false, true); trackTx(out.hash);
  } catch (e) { err('sa-err', e.message); }
  busy(b, false); await saveSession();
}
async function doClaim() {
  const b = $('k-claim'); busy(b, true, '…'); err('k-err');
  try {
    const rew = $('k-rew').textContent;
    const out = await signAndSend('claim', '0'.repeat(64), 0n, await netFee(calcMinFee('')), '');
    $('d-title').textContent = 'Claimed ' + rew; $('d-text').textContent = 'Rewards are added to your balance with the next block (spendable after they mature).';
    extra = null; hist.length = 0; show('done', false, true); trackTx(out.hash);
  } catch (e) { err('k-err', e.message); }
  busy(b, false); await saveSession();
}

/* ---------- token detail and send ---------- */
function openToken() {
  const t = tokenPick; if (!t) return;
  err('tk-err'); $('tk-to').value = ''; $('tk-amt').value = ''; $('tk-toh').textContent = '';
  $('tk-title').textContent = t.name; $('tk-sym').textContent = t.symbol;
  $('tk-bal').textContent = fmtUnits(t.balance, t.decimals) + ' ' + t.symbol;
  const v = tokenValue(t);
  $('tk-rows').innerHTML = [['Value', v === null ? 'no market (no pool yet)' : money(v)], ['Token id', short(t.asset)], ['Decimals', String(t.decimals)]]
    .map(([k, x]) => `<div><span>${esc(k)}</span><b>${esc(x)}</b></div>`).join('');
}
async function sendToken() {
  const t = tokenPick; err('tk-err');
  let to;
  try { to = (await finalTo('tk-to')).address; } catch (e) { return err('tk-err', e.message); }
  if (to === S.address) return err('tk-err', 'This is your own address');
  const u = parseUnits($('tk-amt').value, t.decimals);
  if (u === null || u <= 0n) return err('tk-err', 'Enter an amount (up to ' + t.decimals + ' decimals)');
  if (u > big(t.balance)) return err('tk-err', 'More than your balance');
  const memo = `{"amount":${u.toString()},"asset":${JSON.stringify(t.asset)},"to":${JSON.stringify(to)}}`;   // sorted keys; units may exceed 2^53
  const fee = await netFee(calcMinFee(memo));
  if (spendable() < fee) return err('tk-err', 'Not enough ART for the network fee (₳' + fmtArt(fee) + ')');
  const b = $('tk-go'); busy(b, true, 'Sending…');
  try {
    const out = await signAndSend('token_transfer', '0'.repeat(64), 0n, fee, memo);
    $('d-title').textContent = 'Sent ' + fmtUnits(u, t.decimals) + ' ' + t.symbol; $('d-text').textContent = 'It moves when the next block is mined.';
    extra = null; hist.length = 0; show('done', false, true); trackTx(out.hash);
  } catch (e) { err('tk-err', e.message); }
  busy(b, false); await saveSession();
}

/* ---------- recipients: an address, or an ArtName (name.art) resolved on the wallet's own node ---------- */
const bareName = (s) => { const n = String(s || '').trim().toLowerCase(); return ArtPay.NAME.test(n) ? n.slice(0, -4) : null; };
async function resolveTo(input) {
  const got = ArtPay.read(input), s = got ? got.value : String(input || '').trim();
  if (got && got.kind === 'request') {                    // in a token or NFT form: a request without an amount is just an address
    const r = ArtPay.parse(s);
    if (r.amount !== null || !r.to) throw new Error('This is a payment request for ART. Go back, press Send and paste it there.');
    if (!isValidAddress(r.to)) throw new Error('The address in this request is not valid');
    return { address: r.to, name: '' };
  }
  if (isValidAddress(s)) return { address: s, name: '' };
  const n = bareName(s);
  if (!n && /^art1/i.test(s)) throw new Error('This address is not complete or has a typo (76 characters, starting with ART1). Copy it again.');
  if (!n) throw new Error('Enter an ART1 address, a name ending in .art or a payment link');
  let d = null;
  try { d = await getJson('/name/resolve/' + encodeURIComponent(n)); } catch (e) { throw new Error(n + '.art is not registered'); }
  if (!d || !d.address || !isValidAddress(d.address)) throw new Error(n + '.art does not point to an address');
  return { address: d.address, name: n + '.art' };
}
// live "name.art → ART1…" under a recipient field; the value shown is what is checked again right before signing
const toHint = {};
function watchTo(inp, hint) {
  let t = null;
  $(inp).addEventListener('input', () => {
    clearTimeout(t); toHint[inp] = null;
    const got = ArtPay.read($(inp).value);                   // text around a pasted link or address goes away
    if (got && got.kind !== 'name' && $(inp).value !== got.value) $(inp).value = got.value;
    const v = $(inp).value.trim(), h = $(hint); h.className = 'toh muted small'; h.textContent = '';
    if (inp === 'x-to') applyRequest(v);
    if (!v || isValidAddress(v) || ArtPay.isRequest(v)) return;
    if (!bareName(v)) return;
    h.textContent = 'Looking up ' + v.toLowerCase() + '…';
    t = setTimeout(async () => {
      try { const r = await resolveTo(v); if ($(inp).value.trim() !== v) return; toHint[inp] = r; h.className = 'toh ok small'; h.textContent = r.name + ' → ' + r.address; }
      catch (e) { if ($(inp).value.trim() === v) { h.className = 'toh bad small'; h.textContent = e.message; } }
    }, 350);
  });
}
// resolve again right before signing: stop if the name now points somewhere else than what the user saw
async function finalTo(inp) {
  const r = await resolveTo($(inp).value);
  const seen = toHint[inp];
  if (r.name && seen && seen.address !== r.address) throw new Error(r.name + ' changed owner a moment ago. Check the address and try again.');
  if (r.name && !seen) throw new Error('Wait for the name to be looked up, then check the address');
  return r;
}

/* ---------- send ART ---------- */
async function openSend() {
  err('x-err'); renderRecent();
  $('x-avail').textContent = info ? 'Available: ₳' + fmtArt(spendable()) : '';
  feeTiers = null; showFee();
  // a transfer is ~370 bytes, more with a reference
  try { const r = await fetch(`${getNodeUrl()}/fee?size=440`); if (r.ok) { feeTiers = await r.json(); showFee(); } } catch (e) {}
}
function feeArtoshi() {
  const k = { low: 'low_priority', med: 'medium_priority', high: 'high_priority' }[feePick];
  const t = feeTiers && feeTiers[k], min = BigInt(calcMinFee(''));
  const asked = t && t.total_fee ? BigInt(Math.max(0, Math.floor(Number(t.total_fee)) || 0)) : min;
  // the node's figure is advice, never trusted beyond MAX_FEE_MULT times the minimum (a hostile node or a MITM on HTTP)
  return asked < min ? min : asked > min * BigInt(MAX_FEE_MULT) ? min * BigInt(MAX_FEE_MULT) : asked;
}
// the DEAD address (docs/29-address-v1.md): valid, nobody's key; what is sent there is locked for ever
const DEAD_ADDRESS = 'ART1dead00000000000000000000000000000000000000000000000000000000ad569634dead';
// the most a node's "busy network" figure may raise a fee: 10x the minimum (review of release67)
const MAX_FEE_MULT = 10;
// the minimum fee times what a busy mempool asks right now (/fee: min_multiplier, 1 when it is not busy)
async function netFee(minFee) {
  let m = 1;
  try { const r = await fetch(`${getNodeUrl()}/fee?size=440`); if (r.ok) m = Math.min(MAX_FEE_MULT, Math.max(1, Math.floor(Number((await r.json()).min_multiplier)) || 1)); } catch (e) {}
  return BigInt(minFee) * BigInt(m);
}
function showFee() {
  document.querySelectorAll('#x-fee button').forEach(b => b.classList.toggle('on', b.dataset.f === feePick));
  $('x-feev').textContent = '₳' + fmtArt(feeArtoshi()) +
    (feeTiers && feeTiers.busy ? ` · the network is busy: fees are ${feeTiers.min_multiplier}× the usual until it clears` : '');
}
let payReq = null;     // a payment request pasted into "To" (artcoin: URI or …/pay link)
function applyRequest(v) {
  payReq = null; $('x-req').classList.add('hidden'); $('x-amt').disabled = false;
  if (!ArtPay.isRequest(v)) return;
  try {
    const r = ArtPay.parse(v), want = expectedChain().network;
    if (r.net && r.net !== want) throw new Error('This request is for ' + r.net + '; the wallet is on ' + want);
    if (ArtPay.expired(r)) throw new Error('This payment request expired on ' + new Date(r.exp * 1000).toLocaleString());
    payReq = r;
    if (r.amount !== null) { $('x-amt').value = ArtPay.artString(r.amount); $('x-amt').disabled = true; }
    $('x-req').innerHTML = [r.label && '<b>' + esc(r.label) + '</b>', r.message && esc(r.message), r.invoice && 'Invoice ' + esc(r.invoice),
      r.name && esc(r.name), r.exp && 'valid until ' + esc(new Date(r.exp * 1000).toLocaleString())].filter(Boolean).join(' · ') || 'Payment request';
    $('x-req').classList.remove('hidden');
    $('x-toh').className = 'toh muted small'; $('x-toh').textContent = r.to ? 'Pays ' + r.to : 'Pays ' + r.name;
    if (!r.to && r.name) resolveTo(r.name).then(x => { if (payReq === r) { r.to = x.address; r.resolved = true; $('x-toh').textContent = r.name + ' → ' + x.address; } }, e => { $('x-toh').className = 'toh bad small'; $('x-toh').textContent = e.message; });
  } catch (e) { $('x-toh').className = 'toh bad small'; $('x-toh').textContent = e.message; }
}
async function reviewSend() {
  err('x-err');
  const raw = $('x-to').value.trim(), amtS = $('x-amt').value.trim().replace(',', '.');
  let to, name = '', req = null;
  try {
    if (ArtPay.isRequest(raw)) {
      if (!payReq) return err('x-err', $('x-toh').textContent || 'This payment request cannot be paid');
      req = payReq;
      if (req.name) { const r = await resolveTo(req.name); if (req.to && r.address !== req.to) return err('x-err', req.name + ' no longer points to the address in this request. Do not pay; ask for a new request.'); to = r.address; name = r.name; }
      else to = req.to;
      if (!isValidAddress(to)) return err('x-err', 'The address in this request is not valid');
    } else { const r = await finalTo('x-to'); to = r.address; name = r.name; }
  } catch (e) { return err('x-err', e.message); }
  if (to === S.address) return err('x-err', req ? 'You made this payment request with this same account. Pay it from another account or send the link to the payer.' : 'This is your own address');
  if (!/^\d+(\.\d{1,8})?$/.test(amtS) || artToArtoshi(amtS) <= 0n) return err('x-err', 'Enter an amount');
  const amt = artToArtoshi(amtS), memo = req ? ArtPay.memo(req) : '';
  const fee = feeArtoshi() + BigInt(calcMinFee(memo) - calcMinFee(''));     // the memo adds bytes, so the same fee rate costs a little more
  if (info && amt + fee > spendable()) return err('x-err', 'Not enough ART (amount + fee is ₳' + fmtArt(amt + fee) + ')');
  pending = { to, name, amt, fee, memo, req };
  $('r-amt').textContent = '₳' + fmtArt(amt) + ' ART';
  $('r-to').textContent = to; $('r-fee').textContent = '₳' + fmtArt(fee); $('r-tot').textContent = '₳' + fmtArt(amt + fee);
  const rowIf = (id, v) => { $(id + 'row').classList.toggle('hidden', !v); $(id).textContent = v || ''; };
  rowIf('r-name', name); rowIf('r-for', req ? [req.label, req.message].filter(Boolean).join(' · ') : '');
  rowIf('r-inv', memo); rowIf('r-exp', req && req.exp ? new Date(req.exp * 1000).toLocaleString() : '');
  const known = knownAddrs(), look = known.find(k => k !== to && lookAlike(k, to));
  const w = $('r-warn'); w.classList.add('hidden'); w.classList.remove('danger');
  if (to === DEAD_ADDRESS) { w.innerHTML = '<b>This is the DEAD address.</b> Nobody holds its key: what you send here is locked for ever and can never be moved or returned.'; w.classList.add('danger'); w.classList.remove('hidden'); }
  else if (look) { w.innerHTML = '<b>Check this address carefully.</b> It starts and ends like ' + esc(contactName(look) || short(look)) + ' (' + esc(short(look)) + ') but it is a different address. Scammers send tiny amounts from look-alike addresses so that you copy the wrong one from your history.'; w.classList.add('danger'); w.classList.remove('hidden'); }
  else if (!known.includes(to) && !name) { w.textContent = 'You have not sent to this address before. Check the whole address with the recipient.'; w.classList.remove('hidden'); }
  $('r-new').classList.toggle('hidden', !!contactName(to) || getIndex().includes(to)); $('r-cname').value = '';
  err('r-err'); show('review');
}
async function signAndSend(txType, recipient, amount, fee, memo) {
  const r = await fetch(`${getNodeUrl()}/address/${S.address}?nft_limit=1`);   // only the nonce and chain id
  const d = await r.json();
  const nonce = d.next_nonce || ((d.nonce || 0) + 1), chainId = d.chain_id || '';
  if (!chainId) throw new Error('The node did not return a chain id');
  assertPinnedChain(chainId);
  const timestamp = Math.floor(Date.now() / 1000);
  const f = { sender: S.address, recipient, amount: amount.toString(), fee: fee.toString(), nonce: String(nonce), timestamp: String(timestamp), tx_type: txType, memo, chain_id: chainId };
  const sg = signTx(S.privHex, f);
  const body = { sender: S.address, recipient, amount: Number(amount), fee: Number(fee), nonce, timestamp: sg.timestamp, tx_type: txType, memo, signature: sg.signature, public_key: S.pubHex, chain_id: chainId };
  const res = await fetch(`${getNodeUrl()}/tx/receive`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const out = await res.json();
  if (!out.ok) throw new Error(out.error || out.msg || 'The node refused the transaction');
  return { ...out, hash: sg.hash || txHash(f) };
}
async function confirmSend() {
  const b = $('r-go'); busy(b, true, 'Sending…'); err('r-err');
  try {
    if (pending.req && ArtPay.expired(pending.req)) throw new Error('This payment request has expired');
    if (pending.name) { const r = await resolveTo(pending.name); if (r.address !== pending.to) throw new Error(pending.name + ' changed owner. Nothing was sent.'); }
    const out = await signAndSend('transfer', pending.to, pending.amt, pending.fee, pending.memo || '');
    const cn = $('r-cname').value.trim(); if (cn) saveContact(pending.to, cn);
    addRecent(pending.to, pending.name);
    $('d-title').textContent = 'Sent ₳' + fmtArt(pending.amt);
    $('d-text').textContent = 'To ' + (pending.name || contactName(pending.to) || short(pending.to));
    trackTx(out.hash);
    $('x-to').value = ''; $('x-amt').value = ''; $('x-amt').disabled = false; $('x-req').classList.add('hidden'); $('x-toh').textContent = ''; payReq = null; pending = null;
    hist.length = 0; show('done', false, true);
  } catch (e) {
    // The network got busier between the review and the send (its minimum fee doubles every 10 % of fill above 50 %):
    // show the fee it asks now and let the user send again with it -- never pay more without asking.
    const m = /needs at least (\d+) artoshi/.exec(e.message || '');
    if (m && pending) {
      const need = BigInt(m[1]);                       // the node's figure is for this very transaction (memo included)
      if (info && pending.amt + need > spendable()) err('r-err', 'The network is busy and the fee is now ₳' + fmtArt(need) + ': not enough ART for amount + fee.');
      else {
        pending.fee = need; $('r-fee').textContent = '₳' + fmtArt(need); $('r-tot').textContent = '₳' + fmtArt(pending.amt + need);
        err('r-err', 'The network got busy while you were confirming. The fee is now ₳' + fmtArt(need) + ' (updated above): press Send again to pay it.');
      }
    } else err('r-err', e.message);
  }
  busy(b, false); await saveSession();
}

/* ---------- send NFT ---------- */
function openNft() {
  if (!nftPick) return;
  drawGrid($('n-cv'), hashToGrid(nftPick.art_hash || nftPick.nft_id), nftPick.rarity);
  $('n-rar').textContent = nftPick.rarity + ' ArtNFT'; $('n-id').textContent = short(nftPick.nft_id); $('n-to').value = ''; $('n-toh').textContent = ''; err('n-err');
}
async function sendNftNow() {
  err('n-err'); let to;
  try { to = (await finalTo('n-to')).address; } catch (e) { return err('n-err', e.message); }
  if (to === S.address) return err('n-err', 'This is your own address');
  const b = $('n-go'); busy(b, true, 'Sending…');
  try {
    const memo = nftPick.nft_id;
    const out = await signAndSend('nft_transfer', to, 0n, await netFee(calcMinFee(memo + 'x'.repeat(16))), memo);
    $('d-title').textContent = 'NFT sent'; $('d-text').textContent = 'It moves when the next block is mined.';
    hist.length = 0; show('done', false, true); trackTx(out.hash);
  } catch (e) { err('n-err', e.message); }
  busy(b, false);
}

/* ---------- receive ---------- */
function openReceive() {
  const q = qrcode(0, 'M'); q.addData(S.address); q.make();
  $('q-qr').innerHTML = q.createSvgTag({ cellSize: 5, margin: 0, scalable: true });
  $('q-addr').textContent = S.address;
}
/* ---------- requesting a payment: QR + link, then watch for the payment (InstantLock shows it within seconds) ---------- */
const RQ_KEY = () => 'aw_requests_' + (S ? S.address : '');
const rqList = () => { try { return JSON.parse(localStorage.getItem(RQ_KEY()) || '[]'); } catch (e) { return []; } };
const rqSave = (l) => localStorage.setItem(RQ_KEY(), JSON.stringify(l.slice(0, 20)));
let rqExp = 3600, ivReq = null, ivTimer = null;
function openRequest() {
  err('rq-err'); $('rq-amt').value = ''; $('rq-msg').value = ''; $('rq-inv').value = ArtPay.newInvoice();
  if (!$('rq-label').value) $('rq-label').value = localStorage.getItem('aw_rq_label') || '';
  document.querySelectorAll('#rq-exp button').forEach(b => b.classList.toggle('on', +b.dataset.e === rqExp));
  const l = rqList();
  $('rq-list').innerHTML = l.length ? '<label>Recent requests</label>' + l.map((r, i) => `<div class="rqrow" data-rq="${i}"><span>${esc(r.invoice)}${r.message ? ' · ' + esc(r.message) : ''}</span><b>${r.amount ? '₳' + esc(r.amount) : 'any'} · ${esc(r.state || 'open')}</b></div>`).join('') : '';
}
function createRequest() {
  err('rq-err');
  try {
    const a = $('rq-amt').value.trim().replace(',', '.');
    const f = { to: S.address, amount: a || null, label: $('rq-label').value, message: $('rq-msg').value, invoice: $('rq-inv').value.trim() || ArtPay.newInvoice(),
                exp: rqExp ? Math.floor(Date.now() / 1000) + rqExp : null, net: expectedChain().network };
    const r = ArtPay.check(f);
    localStorage.setItem('aw_rq_label', r.label);
    const rec = { ...f, amount: r.amount === null ? '' : ArtPay.artString(r.amount), label: r.label, message: r.message, invoice: r.invoice, at: Date.now(), state: 'open' };
    rqSave([rec, ...rqList().filter(x => x.invoice !== rec.invoice)]);
    showInvoice(rec);
  } catch (e) { err('rq-err', e.message); }
}
function showInvoice(rec) {
  ivReq = rec; show('invoice');
  const r = ArtPay.check(rec), uri = ArtPay.build(rec);
  $('iv-amt').textContent = r.amount === null ? 'Any amount' : '₳' + ArtPay.artString(r.amount) + ' ART';
  $('iv-for').textContent = [r.label, r.message].filter(Boolean).join(' · ');
  const q = qrcode(0, 'M'); q.addData(uri); q.make(); $('iv-qr').innerHTML = q.createSvgTag({ cellSize: 4, margin: 0, scalable: true });
  $('iv-inv').textContent = r.invoice; $('iv-to').textContent = short(r.to);
  $('iv-exp').textContent = r.exp ? new Date(r.exp * 1000).toLocaleString() : 'no expiry';
  setStat(rec.state === 'paid' ? 'paid' : 'wait', rec.paidText);
  clearInterval(ivTimer); if (rec.state !== 'paid') { watchPayment(); ivTimer = setInterval(watchPayment, 2000); }
}
function setStat(kind, txt) {
  const e = $('iv-stat'); e.className = 'ivstat ' + ({ paid: 'paid', seen: 'seen', gone: 'gone' }[kind] || '');
  e.textContent = txt || ({ wait: 'Waiting for payment…', gone: 'Expired, not paid' }[kind] || '');
}
async function watchPayment() {
  const rec = ivReq;
  if (!rec || !S || !$('s-invoice').classList.contains('on')) { clearInterval(ivTimer); return; }
  const r = ArtPay.check(rec);
  try {
    const d = await getJson(`/address/${S.address}/txs?type=art&limit=50`);
    if (ivReq !== rec) return;
    const conf = (d.txs || []).find(t => ArtPay.pays(t, r, S.address)), pend = (d.pending || []).find(t => ArtPay.pays(t, r, S.address));
    let state = null, text = '';
    if (conf) { state = 'paid'; text = `Paid ✓ ₳${fmtArt(conf.amount)} · confirmed in block ${conf.block_idx}`; }
    else if (pend && pend.instant_locked) { state = 'paid'; text = `Paid (Instant) ✓ ₳${fmtArt(pend.amount)}`; }
    else if (pend) { setStat('seen', `Payment seen (₳${fmtArt(pend.amount)}) · confirming…`); return; }
    if (state) {
      setStat('paid', text);
      rqSave(rqList().map(x => x.invoice === rec.invoice ? { ...x, state: 'paid', paidText: text } : x));
      if (conf) clearInterval(ivTimer);
      return;
    }
    if (ArtPay.expired(r)) { setStat('gone'); rqSave(rqList().map(x => x.invoice === rec.invoice ? { ...x, state: 'expired' } : x)); clearInterval(ivTimer); }
  } catch (e) { setStat('wait', 'Waiting for payment… (node not reachable)'); }
}
function copyText(t, m) { navigator.clipboard.writeText(t); toastMsg(m); }

function copyAddr() { navigator.clipboard.writeText(S.address); toastMsg('Address copied'); }

/* ---------- address book and recent recipients (this browser only) ---------- */
const jget = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch (e) { return d; } };
const contacts = () => jget('aw_contacts', {});
const contactName = (a) => (a && contacts()[a]) || '';
function saveContact(a, n) { const c = contacts(); if (n) c[a] = n.slice(0, 40); else delete c[a]; localStorage.setItem('aw_contacts', JSON.stringify(c)); }
const recents = () => jget('aw_recent', []).filter(r => r && isValidAddress(r.address));
function addRecent(a, name) { localStorage.setItem('aw_recent', JSON.stringify([{ address: a, name: name || '', at: Date.now() }, ...recents().filter(r => r.address !== a)].slice(0, 8))); }
// addresses this browser knows: contacts, recent recipients and its own wallets
const knownAddrs = () => [...new Set([...Object.keys(contacts()), ...recents().map(r => r.address), ...getIndex()])];
// same first 6 and last 4 characters after "ART1", but another address: the shape of an address-poisoning attack
const lookAlike = (a, b) => a !== b && a.slice(4, 10) === b.slice(4, 10) && a.slice(-4) === b.slice(-4);
function renderRecent() {
  const box = $('x-recent'), c = contacts(), r = recents().filter(x => !c[x.address]);
  const own = getIndex().filter(a => S && a !== S.address);
  const item = (a, title) => `<button class="rc" data-to="${esc(a)}"><span class="dot-id" style="background:${avatar(a)}"></span><span class="mid"><div>${esc(title)}</div><div>${esc(short(a))}</div></span></button>`;
  let h = '';
  if (Object.keys(c).length) h += '<div class="hd">Address book</div>' + Object.entries(c).slice(0, 8).map(([a, n]) => item(a, n)).join('');
  if (r.length) h += '<div class="hd">Recent</div>' + r.slice(0, 5).map(x => item(x.address, x.name || 'Address')).join('');
  if (own.length) h += '<div class="hd">My wallets</div>' + own.slice(0, 5).map(a => item(a, (getWalletRec(a) || {}).label || 'Account')).join('');
  box.innerHTML = h; box.classList.toggle('hidden', !!$('x-to').value.trim());
}
function renderContactsSettings() {
  const c = contacts(), box = $('st-contacts');
  const ks = Object.keys(c);
  if (!ks.length) { box.innerHTML = '<p class="muted small">Name an address when you send to it, and it appears here and in Send.</p>'; return; }
  box.innerHTML = ks.map(a => `<div class="site-row"><span><b>${esc(c[a])}</b><br><span class="muted small mono">${esc(short(a))}</span></span><button class="link" data-uncontact="${esc(a)}">Remove</button></div>`).join('');
}

/* ---------- after sending: follow the transaction live ---------- */
let trackHash = null;
function trackTx(hash) {
  resetDone();
  trackHash = hash; const t0 = Date.now();
  ['d-s1', 'd-s2', 'd-s3', 'd-s4'].forEach((id, i) => { $(id).className = i === 0 ? 'done' : i === 1 ? 'now' : ''; $(id).querySelector('small')?.remove(); });
  $('d-track').classList.remove('hidden'); $('d-exp').classList.remove('hidden');
  const mark = (id, txt) => { const e = $(id); if (e.className === 'done') return; e.className = 'done'; if (txt) { const s = document.createElement('small'); s.textContent = txt; e.appendChild(s); } };
  const tick = async () => {
    if (trackHash !== hash || !$('s-done').classList.contains('on')) return;
    let next = 1500;
    try {
      const d = await getJson('/tx/' + hash);
      if (d.status === 'dropped') { showDropped(d); return; }
      if (d.status === 'pending') {
        if (d.instant && d.instant.locked) { mark('d-s2', ((Date.now() - t0) / 1000).toFixed(1) + ' s'); $('d-s3').className = 'now'; }
      } else if (d.block_idx !== undefined) {
        if ($('d-s2').className !== 'done') { $('d-s2').className = 'skip'; }
        mark('d-s3', '#' + d.block_idx); $('d-s4').className = 'now'; next = 4000;
        const c = await getJson('/chainlock').catch(() => null);
        if (c && !c.enabled) { $('d-s4').className = 'skip'; return; }       // no validators on this network: no locks
        if (c && c.locked_height >= d.block_idx) { mark('d-s4'); refresh(false); return; }
      }
    } catch (e) { next = 3000; }
    if (Date.now() - t0 < 15 * 60 * 1000) setTimeout(tick, next);
  };
  setTimeout(tick, 600);
}

// A payment the node accepted and later gave up: a better-paying one took its place in a full mempool (node: /tx/<hash>
// "dropped"). Nothing was spent and its nonce is free again, so it can be sent again with a higher fee.
let dropped = null;
function showDropped(d) {
  dropped = d;
  $('d-title').textContent = 'Not sent';
  $('d-text').textContent = 'The network was full and payments with a higher fee took this one\'s place. Nothing left your wallet.' +
    (d.tx_type === 'transfer' ? ' Send it again with a higher fee.' : ' Try again with a higher fee.');
  document.querySelector('#s-done .okmark').textContent = '!';
  $('d-track').classList.add('hidden');
  $('d-again').classList.toggle('hidden', d.tx_type !== 'transfer');
}
function sendAgain() {
  const d = dropped; if (!d) return;
  hist.length = 0; show('home', false); show('send');
  $('x-to').value = d.recipient; $('x-to').dispatchEvent(new Event('input'));
  $('x-amt').value = artoshiToArtStr(d.amount);
  feePick = 'high'; showFee();
}
function resetDone() {
  dropped = null; $('d-again').classList.add('hidden'); document.querySelector('#s-done .okmark').textContent = '✓';
}

/* ---------- wallet switcher (no password for wallets already unlocked) ---------- */
function closeSheets() { $('sheet').classList.add('hidden'); $('addsheet').classList.add('hidden'); }
const balCache = {};
function renderSheet() {
  const box = $('sh-list'), hid = hiddenList();
  box.innerHTML = getIndex().filter(a => !hid.includes(a) || (S && S.address === a)).map(a => {
    const rec = getWalletRec(a) || {}, open = S && S.keys && S.keys[a], cur = S && S.address === a;
    const b = balCache[a];
    return `<div class="row${cur ? ' cur' : ''}" data-sw="${esc(a)}"><span class="dot-id" style="background:${avatar(a)}"></span><div class="mid"><div>${esc(rec.label || 'Account')}</div><div class="mono">${esc(short(a))}</div></div>
      <div class="val"><div>${b === undefined ? '' : '₳' + esc(fmtShortArt(b))}</div><div class="lk">${cur ? '✓ open' : open ? '' : '🔒 password'}</div></div></div>`;
  }).join('') || '<div class="empty">No wallets</div>';
}
async function openSheet() {
  renderSheet(); $('sheet').classList.remove('hidden');
  for (const a of getIndex()) {
    if (balCache[a] !== undefined && Date.now() - (balCache._t || 0) < 30000) continue;
    getJson(`/address/${a}?nft_limit=1`).then(d => { balCache[a] = big(d.balance) + big((d.breakdown || {}).locked); balCache._t = Date.now(); if (!$('sheet').classList.contains('hidden')) renderSheet(); }).catch(() => {});
  }
}
async function switchTo(a) {
  closeSheets();
  if (S && S.address === a) return home();
  if (S && S.keys && S.keys[a]) { await useWallet(a); hist.length = 0; toastMsg('Switched to ' + (S.label || 'wallet')); return show('home', false); }
  askUnlock(a);
}

/* ---------- accounts ---------- */
const hiddenList = () => { try { return JSON.parse(localStorage.getItem('aw_hidden') || '[]'); } catch (e) { return []; } };
const setHidden = (l) => localStorage.setItem('aw_hidden', JSON.stringify([...new Set(l)]));
let showHidden = false, manageAddr = null;
function renderAccounts() {
  $('a-list').innerHTML = '';
  const hid = hiddenList().filter(a => getIndex().includes(a));
  getIndex().forEach(a => {
    const rec = getWalletRec(a); if (!rec) return;
    const isHidden = hid.includes(a);
    if (isHidden && !showHidden) return;
    const d = document.createElement('div'); d.className = 'row click';
    d.innerHTML = `<span class="dot-id" style="background:${avatar(a)}"></span><div class="mid"><div>${esc(rec.label || 'Account')}${isHidden ? ' <span class="tag">hidden</span>' : ''}</div><div class="mono">${esc(short(a))}</div></div>${S && S.address === a ? '<span class="sel">✓</span>' : ''}<button class="more" title="Manage" data-manage="${a}">⋯</button>`;
    d.onclick = async (e) => {
      if (e.target.closest('[data-manage]')) { manageAddr = a; return show('wmanage'); }
      if (S && S.address === a) return home();
      return switchTo(a);
    };
    $('a-list').appendChild(d);
  });
  if (hid.length) {
    const b = document.createElement('button'); b.className = 'showhidden';
    b.textContent = showHidden ? 'Hide hidden wallets' : `Show hidden wallets (${hid.length})`;
    b.onclick = () => { showHidden = !showHidden; renderAccounts(); };
    $('a-list').appendChild(b);
  }
}

/* ---------- manage a wallet: rename, hide, remove ---------- */
function openManage() {
  const a = manageAddr, rec = a && getWalletRec(a); if (!rec) return back();
  $('wm-ava').style.background = avatar(a); $('wm-name').textContent = rec.label || 'Account'; $('wm-addr').textContent = short(a);
  $('wm-label').value = rec.label || ''; $('wm-pass').value = ''; $('wm-ok').checked = false; $('wm-remove').disabled = true; err('wm-err');
  const hid = hiddenList().includes(a);
  $('wm-hide').textContent = hid ? 'Show in the list again' : 'Hide from the list';
}
function renameWallet() {
  const rec = getWalletRec(manageAddr); if (!rec) return;
  rec.label = $('wm-label').value.trim().slice(0, 40) || rec.label; saveWalletRec(rec);
  if (S && S.address === manageAddr) S.label = rec.label;
  toastMsg('Saved'); openManage();
}
function toggleHide() {
  const a = manageAddr, hid = hiddenList();
  if (hid.includes(a)) { setHidden(hid.filter(x => x !== a)); toastMsg('Shown again'); return back(); }
  if (S && S.address === a) return err('wm-err', 'This wallet is open. Switch to another wallet first.');
  setHidden([...hid, a]); toastMsg('Hidden'); back();
}
async function removeWallet() {
  const a = manageAddr, rec = getWalletRec(a); err('wm-err');
  if (!rec || !$('wm-ok').checked) return;
  const b = $('wm-remove'); busy(b, true, 'Checking…');
  try { await decryptSecret($('wm-pass').value, rec); }
  catch (e) { busy(b, false); return err('wm-err', 'Wrong password'); }
  removeWalletRec(a); setHidden(hiddenList().filter(x => x !== a));
  if (localStorage.getItem('aw_popup_last') === a) localStorage.removeItem('aw_popup_last');
  busy(b, false); $('wm-pass').value = '';
  toastMsg('Wallet removed');
  if (S && S.keys) delete S.keys[a];
  if (S && S.address === a) { const next = Object.keys(S.keys || {})[0]; if (next) { await useWallet(next); hist.length = 0; return show('home', false); } S = null; info = null; extra = null; await Sess.del('s'); await syncDappState(null); return start(); }
  await saveSession(); back();
}

/* ---------- privacy: show the seed phrase or the private key (after the password) ---------- */
let pvKind = 'seed', pvSecret = '', pvTimer = null;
function openPrivacy() {
  if (!S) return start();
  $('pv-who').textContent = S.label || short(S.address); $('pv-pass').value = ''; err('pv-err');
  pvKind = 'seed'; document.querySelectorAll('#pv-kind button').forEach(b => b.classList.toggle('on', b.dataset.k === 'seed'));
  hideSecret();
}
function hideSecret() {
  clearInterval(pvTimer); pvTimer = null; pvSecret = '';
  if ($('pv-out')) { $('pv-out').classList.add('hidden'); $('pv-old').classList.add('hidden'); $('pv-words').innerHTML = ''; $('pv-key').textContent = ''; $('pv-go').classList.remove('hidden'); }
}
async function revealSecret() {
  err('pv-err');
  const rec = getWalletRec(S.address); if (!rec) return;
  const b = $('pv-go'); busy(b, true, 'Checking…');
  let sec;
  try { sec = parseSecret(await decryptSecret($('pv-pass').value, rec)); }
  catch (e) { busy(b, false); return err('pv-err', 'Wrong password'); }
  busy(b, false); $('pv-pass').value = '';
  if (pvKind === 'seed') {
    if (!sec.seed) return err('pv-err', 'This wallet was imported from a private key, so it has no seed phrase. Show the private key instead.');
    pvSecret = sec.seed; $('pv-old').classList.toggle('hidden', sec.scheme !== 'v2');
    $('pv-words').innerHTML = sec.seed.split(' ').map(w => `<li>${esc(w)}</li>`).join(''); $('pv-words').classList.remove('hidden'); $('pv-key').classList.add('hidden');
  } else {
    const rescue = (rec.publicKeyHex || '').slice(128);
    pvSecret = sec.priv + (rescue.length === 64 ? rescue : '');   // 128 hex: key + rescue commitment, restores the same address
    $('pv-key').textContent = pvSecret; $('pv-key').classList.remove('hidden'); $('pv-words').classList.add('hidden');
  }
  $('pv-out').classList.remove('hidden'); $('pv-go').classList.add('hidden');
  let left = 60; $('pv-timer').textContent = `Hidden again in ${left} s`;
  pvTimer = setInterval(() => { left -= 1; $('pv-timer').textContent = `Hidden again in ${left} s`; if (left <= 0) hideSecret(); }, 1000);
}

/* ---------- network: mainnet / testnet, each with its own node ---------- */
const NET_NODES = NODES;               // defaults
function nodeFor(n) { return localStorage.getItem('aw_node_' + n) || NET_NODES[n]; }
async function switchNetwork(n) {
  const cur = currentNetwork();
  if (n !== 'mainnet' && n !== 'testnet') return;
  localStorage.setItem('aw_node_' + cur, getNodeUrl());
  localStorage.setItem('aw_network', n); localStorage.setItem('aw_node_url', nodeFor(n));
  info = null; extra = null; await syncDappState(S ? S.address : localStorage.getItem('aw_popup_last'));
  toastMsg(n === 'mainnet' ? 'Mainnet' : 'Testnet'); home();
}

/* ---------- settings ---------- */
function setLockSeg(m) { document.querySelectorAll('#st-lock button').forEach(b => b.classList.toggle('on', +b.dataset.l === m)); setLockSeg.v = m; }
function openSettings() { setLockSeg(Number(localStorage.getItem('aw_lock_min')) || 15); renderContactsSettings(); setNetSeg(currentNetwork() === 'mainnet' ? 'mainnet' : 'testnet'); $('st-node').value = getNodeUrl(); $('st-price').value = localStorage.getItem('aw_price_url') || ''; err('st-err'); renderSites(); }
function setNetSeg(n) { $('st-net').value = n; document.querySelectorAll('#st-netseg button').forEach(b => b.classList.toggle('on', b.dataset.n === n)); }
/* websites connected through window.artcoin (background.js keeps the list) */
async function renderSites() {
  const box = $('st-sites'); box.innerHTML = '';
  if (!hasChrome || !chrome.storage.local) return;
  const conn = (await chrome.storage.local.get('aw_connected')).aw_connected || {};
  const sites = Object.keys(conn).sort();
  if (!sites.length) { box.innerHTML = '<p class="muted small">No websites are connected.</p>'; return; }
  for (const o of sites) {
    const d = document.createElement('div'); d.className = 'site-row';
    const n = document.createElement('span'); n.textContent = o.replace(/^https?:\/\//, '');
    const b = document.createElement('button'); b.className = 'link'; b.textContent = 'Disconnect';
    b.onclick = async () => { const c = (await chrome.storage.local.get('aw_connected')).aw_connected || {}; delete c[o]; await chrome.storage.local.set({ aw_connected: c }); renderSites(); };
    d.append(n, b); box.append(d);
  }
}
function saveSettings() {
  const u = $('st-node').value.trim().replace(/\/+$/, '');
  if (!/^https?:\/\/[^\s]+$/.test(u)) return err('st-err', 'Enter a URL that starts with https://');
  const pu = $('st-price').value.trim();
  if (pu && !/^https:\/\/[^\s]+$/.test(pu)) return err('st-err', 'The price source must be an https:// URL');
  localStorage.setItem('aw_node_url', u); localStorage.setItem('aw_node_' + $('st-net').value, u); localStorage.setItem('aw_network', $('st-net').value);
  if (pu) localStorage.setItem('aw_price_url', pu); else localStorage.removeItem('aw_price_url');
  if (setLockSeg.v) { localStorage.setItem('aw_lock_min', String(setLockSeg.v)); saveSession(); }
  info = null; syncDappState(S ? S.address : localStorage.getItem('aw_popup_last')); toastMsg('Saved'); home();
}

/* ---------- wiring ---------- */
document.addEventListener('click', e => {
  const g = e.target.closest('[data-go]'); if (g) return show(g.dataset.go);
  if (e.target.closest('[data-back]')) return back();
  if (e.target.closest('[data-home]')) return home();
  const t = e.target.closest('.tabs button');
  if (t) { document.querySelectorAll('.tabs button').forEach(x => x.classList.toggle('on', x === t)); ['ast', 'act', 'nftw'].forEach(k => $('t-' + k).classList.toggle('hidden', t.dataset.tab !== k.slice(0, 3))); return; }
  const ns = e.target.closest('#st-netseg button'); if (ns) { setNetSeg(ns.dataset.n); $('st-node').value = nodeFor(ns.dataset.n); return; }
  const pk2 = e.target.closest('#pv-kind button'); if (pk2) { pvKind = pk2.dataset.k; document.querySelectorAll('#pv-kind button').forEach(b => b.classList.toggle('on', b === pk2)); hideSecret(); return; }
  const nm = e.target.closest('[data-net]'); if (nm) { $('netmenu').classList.add('hidden'); return switchNetwork(nm.dataset.net); }
  const tk = e.target.closest('[data-tok]'); if (tk && extra) { tokenPick = extra.tokens[+tk.dataset.tok]; return show('token'); }
  const pk = e.target.closest('[data-pick]'); if (pk) { stakeTo = pk.dataset.pick; unstakeFrom = null; return show('stakeamt'); }
  const us = e.target.closest('[data-unstake]'); if (us) { unstakeFrom = renderStake.list[+us.dataset.unstake]; stakeTo = null; return show('stakeamt'); }
  const ad = e.target.closest('[data-addto]'); if (ad) { stakeTo = renderStake.list[+ad.dataset.addto].v; unstakeFrom = null; return show('stakeamt'); }
  const f = e.target.closest('#x-fee button'); if (f) { feePick = f.dataset.f; return showFee(); }
  const ex = e.target.closest('#rq-exp button'); if (ex) { rqExp = +ex.dataset.e; document.querySelectorAll('#rq-exp button').forEach(b => b.classList.toggle('on', b === ex)); return; }
  const rq = e.target.closest('[data-rq]'); if (rq) { const r = rqList()[+rq.dataset.rq]; if (r) showInvoice(r); return; }
  const tx = e.target.closest('[data-tx]'); if (tx) return openTx(txIndex[+tx.dataset.tx]);
  if (e.target.closest('#act-more')) return moreActivity();
  const cp = e.target.closest('[data-copy]'); if (cp) return copyText(cp.dataset.copy, 'Copied');
  const sw = e.target.closest('[data-sw]'); if (sw) return switchTo(sw.dataset.sw);
  const rc = e.target.closest('[data-to]'); if (rc) { $('x-to').value = rc.dataset.to; $('x-to').dispatchEvent(new Event('input')); $('x-recent').classList.add('hidden'); $('x-amt').focus(); return; }
  const uc = e.target.closest('[data-uncontact]'); if (uc) { saveContact(uc.dataset.uncontact, ''); return renderContactsSettings(); }
  const lk = e.target.closest('#st-lock button'); if (lk) return setLockSeg(+lk.dataset.l);
  if (e.target.id === 'sheet' || e.target.id === 'addsheet') return closeSheets();
  const m = e.target.closest('[data-m]');
  if (m) {
    $('menu').classList.add('hidden');
    if (m.dataset.m === 'full') { if (hasChrome) chrome.tabs.create({ url: chrome.runtime.getURL('wallet.html') }); else location.href = IS_WEB ? '/wallet-full' : 'wallet.html'; return; }
    if (m.dataset.m === 'settings') return show('settings');
    if (m.dataset.m === 'privacy') return show('privacy');
    if (m.dataset.m === 'lock') return lock();
  }
  if (!e.target.closest('#menu') && !e.target.closest('#h-menu')) $('menu').classList.add('hidden');
  if (!e.target.closest('#netmenu') && !e.target.closest('#h-net')) $('netmenu').classList.add('hidden');
});
$('h-menu').onclick = () => $('menu').classList.toggle('hidden');
$('h-acct').onclick = openSheet;
$('sh-x').onclick = closeSheets; $('ad-x').onclick = closeSheets;
$('sh-manage').onclick = () => { closeSheets(); show('accounts'); };
$('sh-add').onclick = () => { $('sheet').classList.add('hidden'); $('addsheet').classList.remove('hidden'); };
$('ad-create').onclick = () => { closeSheets(); show('create'); };
$('ad-import').onclick = () => { closeSheets(); show('import'); };
$('u-cancel').onclick = () => { if (S) { hist.length = 0; show('home', false); } };
$('nft-more').onclick = () => loadNfts(false);
$('tx-copy').onclick = () => txPick && copyText(txPick.tx_hash, 'Hash copied');
$('tx-exp').onclick = () => txPick && openUrl(explorer() + '/tx/' + txPick.tx_hash);
$('d-exp').onclick = () => trackHash && openUrl(explorer() + '/tx/' + trackHash);
$('d-again').onclick = sendAgain;
$('x-to').addEventListener('input', () => $('x-recent').classList.toggle('hidden', !!$('x-to').value.trim()));
$('h-addr').onclick = copyAddr; $('q-copy').onclick = copyAddr;
function openUrl(u) { if (hasChrome) chrome.tabs.create({ url: u }); else window.open(u, '_blank', 'noopener'); }
$('h-exp').onclick = () => openUrl(explorer() + '/address/' + (S ? S.address : ''));
$('c-go').onclick = doCreate; $('i-go').onclick = doImport; $('u-go').onclick = doUnlock;
$('u-switch').onclick = () => show('accounts');
$('seedOk').onchange = () => { $('seedDone').disabled = !$('seedOk').checked; };
$('seedDone').onclick = seedDone;
$('x-next').onclick = reviewSend; $('r-go').onclick = confirmSend; $('n-go').onclick = sendNftNow; $('st-save').onclick = saveSettings;
$('h-net').onclick = () => { document.querySelectorAll('#netmenu [data-net]').forEach(b => b.textContent = (b.dataset.net === currentNetwork() ? '✓ ' : '') + (b.dataset.net === 'mainnet' ? 'Mainnet' : 'Testnet')); $('netmenu').classList.toggle('hidden'); };
$('wm-rename').onclick = renameWallet; $('wm-hide').onclick = toggleHide; $('wm-remove').onclick = removeWallet;
$('wm-ok').onchange = () => { $('wm-remove').disabled = !$('wm-ok').checked; };
$('pv-go').onclick = revealSecret; $('pv-copy').onclick = () => { if (pvSecret) { navigator.clipboard.writeText(pvSecret); toastMsg('Copied: paste it only where you mean to'); } };
$('h-unit').onclick = () => { localStorage.setItem('aw_unit', localStorage.getItem('aw_unit') === 'usd' ? 'art' : 'usd'); renderAssets(); };
$('rq-go').onclick = createRequest;
$('iv-uri').onclick = () => ivReq && copyText(ArtPay.build(ivReq), 'artcoin: URI copied');
$('iv-link').onclick = () => ivReq && copyText(ArtPay.link(explorer(), ivReq), 'Payment link copied');
watchTo('x-to', 'x-toh'); watchTo('tk-to', 'tk-toh'); watchTo('n-to', 'n-toh');
$('k-claim').onclick = doClaim; $('sa-go').onclick = doStake; $('tk-go').onclick = sendToken;
$('sa-max').onclick = () => { $('sa-amt').value = artoshiToArtStr(maxStake()); };
$('tk-max').onclick = () => { if (tokenPick) $('tk-amt').value = fmtUnits(tokenPick.balance, tokenPick.decimals); };
$('v-q').oninput = () => renderPick(false);
$('x-max').onclick = () => { if (!info || $('x-amt').disabled) return; const m = spendable() - feeArtoshi(); $('x-amt').value = m > 0n ? artoshiToArtStr(m) : '0'; };
const ENTER = { 'rq-msg': createRequest, 'pv-pass': revealSecret, 'wm-pass': removeWallet, 'u-pass': doUnlock, 'c-p2': doCreate, 'i-p2': doImport, 'x-amt': reviewSend, 'n-to': sendNftNow, 'sa-amt': doStake, 'tk-amt': sendToken };
document.addEventListener('keydown', e => { if (e.key === 'Enter' && ENTER[e.target.id]) { e.preventDefault(); ENTER[e.target.id](); } });
if (new URLSearchParams(location.search).has('tab')) document.body.classList.add('tab');
if (window.ART_APP) {   // the Android app (apps/android): the whole screen, no bar
  document.documentElement.classList.add('web'); document.body.classList.add('web', 'app');
} else if (IS_WEB) {   // the same app as the explorer's /wallet page: a slim bar above it
  document.documentElement.classList.add('web'); document.body.classList.add('web');
  const top = document.createElement('div'); top.className = 'webtop';
  top.innerHTML = '<a href="/"><img src="/logo.svg" alt="">ArtCoin Explorer</a><a class="lnk" href="/wallet-full" title="Backups, validator tools, private notes, marketplace">Full wallet</a>';
  document.body.insertBefore(top, $('app'));
}
document.addEventListener('visibilitychange', () => { if (!document.hidden && S && $('s-home').classList.contains('on')) poll(); });
start();
