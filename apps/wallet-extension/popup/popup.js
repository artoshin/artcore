/* ArtCoin Wallet popup. Keys, addresses, signing and the encrypted store come from core.js, which is cut out of the
   web wallet unchanged, so both share one storage format and wallets made in either appear in the other. */
'use strict';
const EXPLORER = 'https://artcoinexplorer.vercel.app';
const LOCK_MS = 15 * 60 * 1000;                       // auto-lock after 15 minutes without use
const hasChrome = typeof chrome !== 'undefined' && chrome.storage && chrome.storage.session;
if (!localStorage.getItem('aw_network')) localStorage.setItem('aw_network', 'testnet');   // testnet phase

let S = null;            // unlocked session {address, label, privHex, pubHex}
let info = null;         // last /address reply
let feeTiers = null, feePick = 'med', pending = null, nftPick = null, unlockAddr = null;
const hist = [];

/* ---------- screens ---------- */
function show(id, push = true) {
  const cur = document.querySelector('.scr.on');
  if (push && cur && cur.id !== 's-' + id) hist.push(cur.id.slice(2));
  document.querySelectorAll('.scr').forEach(e => e.classList.toggle('on', e.id === 's-' + id));
  $('menu').classList.add('hidden');
  const f = document.querySelector('#s-' + id + ' input:not([type=checkbox])'); if (f) setTimeout(() => f.focus(), 30);
  ({ home: renderHome, send: openSend, receive: openReceive, accounts: renderAccounts, settings: openSettings })[id]?.();
}
function back() { const p = hist.pop(); if (p) show(p, false); else home(); }
function home() { hist.length = 0; if (S) show('home', false); else start(); }
function toastMsg(t) { const e = $('toast'); e.textContent = t; e.classList.add('show'); clearTimeout(toastMsg.t); toastMsg.t = setTimeout(() => e.classList.remove('show'), 1800); }
const short = a => a ? a.slice(0, 8) + '…' + a.slice(-6) : '';
const err = (id, m) => { $(id).textContent = m || ''; };
function busy(btn, on, label) { btn.disabled = on; if (on) { btn.dataset.l = btn.textContent; btn.textContent = label || '…'; } else if (btn.dataset.l) btn.textContent = btn.dataset.l; }

/* ---------- session (kept in memory-only chrome.storage.session, so closing the popup does not lock) ---------- */
async function saveSession() { if (hasChrome) { await chrome.storage.session.set({ s: { ...S, until: Date.now() + LOCK_MS } }); await syncDappState(S.address); } }
/* what connected websites may read (background.js / content.js): the selected address and the network, never a key */
async function syncDappState(address) {
  if (!hasChrome || !chrome.storage.local) return;
  const want = expectedChain(), next = { address: address || null, network: want.network, chainId: want.chainId || null, node: getNodeUrl() };
  const cur = (await chrome.storage.local.get('aw_state')).aw_state || {};
  if (JSON.stringify(cur) !== JSON.stringify(next)) await chrome.storage.local.set({ aw_state: next });
}
async function loadSession() {
  if (!hasChrome) return null;
  const r = (await chrome.storage.session.get('s')).s;
  if (!r || r.until < Date.now() || !getWalletRec(r.address)) { await chrome.storage.session.remove('s'); return null; }
  return r;
}
async function lock() { S = null; info = null; if (hasChrome) await chrome.storage.session.remove('s'); start(); }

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
  $('u-pass').value = ''; err('u-err'); hist.length = 0; show('unlock', false);
}
async function doUnlock() {
  const b = $('u-go'); busy(b, true, 'Unlocking…');
  try {
    const rec = getWalletRec(unlockAddr);
    if (!/^[0-9a-f]{192}$/.test(rec.publicKeyHex || '') || !isValidAddress(unlockAddr)) {
      busy(b, false); return err('u-err', 'This wallet uses an earlier ArtCoin address format: import it again from its seed phrase');
    }
    const sec = parseSecret(await decryptSecret($('u-pass').value, rec));
    if ((rec.iter || KDF_ITER_LEGACY) < KDF_ITER) { try { saveWalletRec({ ...rec, ...(await encryptSecret($('u-pass').value, packSecret(sec.priv, sec.seed))) }); } catch (_) {} }
    S = { address: unlockAddr, label: rec.label, privHex: sec.priv, pubHex: rec.publicKeyHex };
    localStorage.setItem('aw_popup_last', unlockAddr);
    await saveSession(); hist.length = 0; show('home', false);
  } catch (e) { err('u-err', 'Wrong password'); }
  busy(b, false);
}

/* ---------- create / import ---------- */
function checkPw(p1, p2, id) {
  if (p1.length < 8) { err(id, 'The password needs at least 8 characters'); return false; }
  if (p1 !== p2) { err(id, 'The passwords do not match'); return false; }
  return true;
}
let newWallet = null;
async function doCreate() {
  const p1 = $('c-p1').value, p2 = $('c-p2').value; err('c-err');
  if (!checkPw(p1, p2, 'c-err')) return;
  const b = $('c-go'); busy(b, true, 'Creating…');
  const ent = randomHex(16), seed = entropyToMnemonic(ent), priv = privFromEntropy(ent), pub = pubKeyFromPriv(priv) + rescueCommitment(ent, 0), address = deriveAddress(pub);
  const label = $('c-name').value.trim() || 'Account ' + (getIndex().length + 1);
  saveWalletRec({ address, label, publicKeyHex: pub, backedUp: false, ...(await encryptSecret(p1, packSecret(priv, seed))) });
  newWallet = { address, label, privHex: priv, pubHex: pub };
  $('seedWords').innerHTML = seed.split(' ').map(w => `<li>${esc(w)}</li>`).join('');
  $('seedOk').checked = false; $('seedDone').disabled = true;
  ['c-name', 'c-p1', 'c-p2'].forEach(i => $(i).value = '');
  busy(b, false); show('seed');
}
async function seedDone() {
  const rec = getWalletRec(newWallet.address); if (rec) { rec.backedUp = true; saveWalletRec(rec); }
  $('seedWords').innerHTML = '';
  S = newWallet; newWallet = null; localStorage.setItem('aw_popup_last', S.address);
  await saveSession(); hist.length = 0; show('home', false);
}
async function doImport() {
  const raw = $('i-secret').value.trim().toLowerCase().replace(/\s+/g, ' '), p1 = $('i-p1').value, p2 = $('i-p2').value; err('i-err');
  let priv, seed = '', rescue = NO_RESCUE_HEX;
  try {
    // the 128-character key from the web wallet's "Show private key" = private key + rescue commitment and restores the same address;
    // 64 characters alone give the no-rescue address, a different one for any wallet made from a seed phrase (docs/29-address-v1.md)
    const pk = raw.replace(/ /g, '').match(/^([0-9a-f]{64})([0-9a-f]{64})?$/);
    if (pk) {
      priv = pk[1]; if (pk[2]) rescue = pk[2];
      else if (window.__pkNoRescueOk !== raw) { window.__pkNoRescueOk = raw; return err('i-err', 'A 64-character key restores a different address than a seed wallet. Use the 12/24 words or the 128-character key. Press Import again only if this key never had a seed phrase.'); }
    }
    else { seed = raw; const ent = mnemonicToEntropy(seed); priv = privFromEntropy(ent); rescue = rescueCommitment(ent, 0); }
  } catch (e) { return err('i-err', e.message); }
  if (!checkPw(p1, p2, 'i-err')) return;
  const b = $('i-go'); busy(b, true, 'Importing…');
  const pub = pubKeyFromPriv(priv) + rescue, address = deriveAddress(pub);
  const label = $('i-name').value.trim() || (getWalletRec(address) || {}).label || 'Account ' + (getIndex().length + 1);
  saveWalletRec({ address, label, publicKeyHex: pub, backedUp: true, ...(await encryptSecret(p1, packSecret(priv, seed))) });
  ['i-secret', 'i-name', 'i-p1', 'i-p2'].forEach(i => $(i).value = '');
  S = { address, label, privHex: priv, pubHex: pub }; localStorage.setItem('aw_popup_last', address);
  busy(b, false); await saveSession(); hist.length = 0; show('home', false);
}

/* ---------- home ---------- */
function avatar(addr) { const h = parseInt(sha256Utf8(addr).slice(0, 6), 16); return `linear-gradient(135deg,hsl(${h % 360} 70% 55%),hsl(${(h >> 8) % 360} 70% 45%))`; }
function renderHome() {
  if (!S) return start();
  $('h-name').textContent = S.label || 'Account';
  $('h-ava').style.background = avatar(S.address);
  $('h-addr').textContent = short(S.address);
  $('h-net').querySelector('span').textContent = currentNetwork() === 'mainnet' ? 'Mainnet' : 'Testnet';
  if (!info || info.address !== S.address) { $('h-bal').innerHTML = '—'; $('t-act').innerHTML = '<div class="empty">Loading…</div>'; $('t-nft').innerHTML = ''; }
  refresh();
}
async function refresh() {
  if (!S) return;
  const addr = S.address;
  try {
    const r = await fetch(`${getNodeUrl()}/address/${addr}`);
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const d = await r.json(); if (!S || S.address !== addr) return;
    info = { ...d, address: addr };
    $('h-net').className = 'net ok';
    $('h-bal').innerHTML = '₳' + esc(fmtArt(d.balance)) + '<span>ART</span>';
    const mat = d.breakdown && d.breakdown.immature ? BigInt(d.breakdown.immature) : 0n;
    const stk = d.breakdown && d.breakdown.staked_to_validators ? BigInt(d.breakdown.staked_to_validators) : 0n;
    $('h-sub').textContent = [mat > 0n ? '+₳' + fmtArt(mat) + ' maturing' : '', stk > 0n ? '₳' + fmtArt(stk) + ' staked' : ''].filter(Boolean).join(' · ');
    renderActivity(d.txs || []); renderNfts(d.nfts || []);
  } catch (e) {
    $('h-net').className = 'net bad';
    if (!info) { $('h-bal').innerHTML = '—'; $('t-act').innerHTML = `<div class="empty">Cannot reach the node<br><span class="small">${esc(getNodeUrl())}</span></div>`; }
  }
}
const TL = { transfer: 'Transfer', coinbase: 'Mining reward', nft_transfer: 'NFT transfer', validator_reg: 'Validator registration', stake: 'Stake', unstake: 'Unstake', unstake_release: 'Unstake returned', staker_reward: 'Staking reward', validator_reward: 'Validator reward', claim: 'Claim rewards' };
function renderActivity(txs) {
  const l = txs.slice().reverse().slice(0, 50);
  if (!l.length) { $('t-act').innerHTML = '<div class="empty">No transactions yet</div>'; return; }
  $('t-act').innerHTML = l.map(t => {
    const out = t.sender === S.address && t.recipient !== S.address;
    const peer = out ? t.recipient : t.sender, sys = /reward|coinbase|release/.test(t.tx_type);
    const amt = t.tx_type === 'nft_transfer' ? 'NFT' : (out ? '−' : '+') + '₳' + fmtArt(t.amount);
    const when = t.timestamp ? new Date(t.timestamp * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '';
    const sub = [sys ? '' : (out ? 'To ' : 'From ') + short(peer), when].filter(Boolean).join(' · ');
    return `<div class="row"><div class="ic">${out ? '↑' : '↓'}</div><div class="mid"><div>${esc(TL[t.tx_type] || t.tx_type)}</div><div>${esc(sub)}</div></div><div class="val${out ? '' : ' in'}">${esc(amt)}</div></div>`;
  }).join('');
}
function renderNfts(nfts) {
  $('h-nftn').textContent = nfts.length ? nfts.length : '';
  if (!nfts.length) { $('t-nft').innerHTML = '<div class="empty" style="grid-column:1/-1">No NFTs yet</div>'; return; }
  const box = $('t-nft'); box.innerHTML = '';
  nfts.slice(0, 120).forEach(n => {
    const t = document.createElement('div'); t.className = 't';
    const c = document.createElement('canvas'); drawGrid(c, hashToGrid(n.art_hash || n.nft_id), n.rarity);
    t.appendChild(c); t.appendChild(document.createTextNode(n.rarity || ''));
    t.onclick = () => { nftPick = n; show('nft'); openNft(); };
    box.appendChild(t);
  });
}

/* ---------- send ART ---------- */
async function openSend() {
  err('x-err');
  $('x-avail').textContent = info ? 'Available: ₳' + fmtArt(info.balance) : '';
  feeTiers = null; showFee();
  try { const r = await fetch(`${getNodeUrl()}/fee?size=${200 + 64 + 96}`); if (r.ok) { feeTiers = await r.json(); showFee(); } } catch (e) {}
}
function feeArtoshi() {
  const k = { low: 'low_priority', med: 'medium_priority', high: 'high_priority' }[feePick];
  const t = feeTiers && feeTiers[k]; return BigInt(t && t.total_fee ? t.total_fee : calcMinFee(''));
}
function showFee() {
  document.querySelectorAll('#x-fee button').forEach(b => b.classList.toggle('on', b.dataset.f === feePick));
  $('x-feev').textContent = '₳' + fmtArt(feeArtoshi());
}
function reviewSend() {
  err('x-err');
  const to = $('x-to').value.trim(), amtS = $('x-amt').value.trim().replace(',', '.');
  if (!isValidAddress(to)) return err('x-err', 'This is not a valid ArtCoin address');
  if (to === S.address) return err('x-err', 'This is your own address');
  if (!/^\d+(\.\d{1,8})?$/.test(amtS) || artToArtoshi(amtS) <= 0n) return err('x-err', 'Enter an amount');
  const amt = artToArtoshi(amtS), fee = feeArtoshi();
  if (info && amt + fee > BigInt(info.balance)) return err('x-err', 'Not enough ART (amount + fee is ₳' + fmtArt(amt + fee) + ')');
  pending = { to, amt, fee };
  $('r-amt').textContent = '₳' + fmtArt(amt) + ' ART';
  $('r-to').textContent = to; $('r-fee').textContent = '₳' + fmtArt(fee); $('r-tot').textContent = '₳' + fmtArt(amt + fee);
  err('r-err'); show('review');
}
async function signAndSend(txType, recipient, amount, fee, memo) {
  const r = await fetch(`${getNodeUrl()}/address/${S.address}`);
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
  return out;
}
async function confirmSend() {
  const b = $('r-go'); busy(b, true, 'Sending…'); err('r-err');
  try {
    await signAndSend('transfer', pending.to, pending.amt, pending.fee, '');
    $('d-title').textContent = 'Sent ₳' + fmtArt(pending.amt);
    $('d-text').textContent = 'It is confirmed when the next block is mined.';
    $('x-to').value = ''; $('x-amt').value = ''; pending = null; info = null;
    hist.length = 0; show('done', false); setTimeout(refresh, 4000);
  } catch (e) { err('r-err', e.message); }
  busy(b, false); await saveSession();
}

/* ---------- send NFT ---------- */
function openNft() {
  if (!nftPick) return;
  drawGrid($('n-cv'), hashToGrid(nftPick.art_hash || nftPick.nft_id), nftPick.rarity);
  $('n-rar').textContent = nftPick.rarity + ' ArtNFT'; $('n-id').textContent = short(nftPick.nft_id); $('n-to').value = ''; err('n-err');
}
async function sendNftNow() {
  const to = $('n-to').value.trim(); err('n-err');
  if (!isValidAddress(to)) return err('n-err', 'This is not a valid ArtCoin address');
  const b = $('n-go'); busy(b, true, 'Sending…');
  try {
    const memo = nftPick.nft_id;
    await signAndSend('nft_transfer', to, 0n, BigInt(calcMinFee(memo + 'x'.repeat(16))), memo);
    $('d-title').textContent = 'NFT sent'; $('d-text').textContent = 'It moves when the next block is mined.';
    info = null; hist.length = 0; show('done', false); setTimeout(refresh, 4000);
  } catch (e) { err('n-err', e.message); }
  busy(b, false);
}

/* ---------- receive ---------- */
function openReceive() {
  const q = qrcode(0, 'M'); q.addData(S.address); q.make();
  $('q-qr').innerHTML = q.createSvgTag({ cellSize: 5, margin: 0, scalable: true });
  $('q-addr').textContent = S.address;
}
function copyAddr() { navigator.clipboard.writeText(S.address); toastMsg('Address copied'); }

/* ---------- accounts ---------- */
function renderAccounts() {
  $('a-list').innerHTML = '';
  getIndex().forEach(a => {
    const rec = getWalletRec(a); if (!rec) return;
    const d = document.createElement('div'); d.className = 'row click';
    d.innerHTML = `<span class="dot-id" style="background:${avatar(a)}"></span><div class="mid"><div>${esc(rec.label || 'Account')}</div><div class="mono">${esc(short(a))}</div></div>${S && S.address === a ? '<span class="sel">✓</span>' : ''}`;
    d.onclick = async () => { if (S && S.address === a) return home(); S = null; info = null; if (hasChrome) await chrome.storage.session.remove('s'); askUnlock(a); };
    $('a-list').appendChild(d);
  });
}

/* ---------- settings ---------- */
function openSettings() { $('st-net').value = currentNetwork() === 'mainnet' ? 'mainnet' : 'testnet'; $('st-node').value = getNodeUrl(); err('st-err'); renderSites(); }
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
  localStorage.setItem('aw_node_url', u); localStorage.setItem('aw_network', $('st-net').value);
  info = null; syncDappState(S ? S.address : localStorage.getItem('aw_popup_last')); toastMsg('Saved'); home();
}

/* ---------- wiring ---------- */
document.addEventListener('click', e => {
  const g = e.target.closest('[data-go]'); if (g) return show(g.dataset.go);
  if (e.target.closest('[data-back]')) return back();
  if (e.target.closest('[data-home]')) return home();
  const t = e.target.closest('.tabs button');
  if (t) { document.querySelectorAll('.tabs button').forEach(x => x.classList.toggle('on', x === t)); $('t-act').classList.toggle('hidden', t.dataset.tab !== 'act'); $('t-nft').classList.toggle('hidden', t.dataset.tab !== 'nft'); return; }
  const f = e.target.closest('#x-fee button'); if (f) { feePick = f.dataset.f; return showFee(); }
  const m = e.target.closest('[data-m]');
  if (m) {
    $('menu').classList.add('hidden');
    if (m.dataset.m === 'full') { if (hasChrome) chrome.tabs.create({ url: chrome.runtime.getURL('wallet.html') }); else location.href = 'wallet.html'; return; }
    if (m.dataset.m === 'settings') return show('settings');
    if (m.dataset.m === 'lock') return lock();
  }
  if (!e.target.closest('#menu') && !e.target.closest('#h-menu')) $('menu').classList.add('hidden');
});
$('h-menu').onclick = () => $('menu').classList.toggle('hidden');
$('h-acct').onclick = () => show('accounts');
$('h-addr').onclick = copyAddr; $('q-copy').onclick = copyAddr;
$('h-exp').onclick = () => { const u = EXPLORER + '/'; if (hasChrome) chrome.tabs.create({ url: u }); else window.open(u); };
$('c-go').onclick = doCreate; $('i-go').onclick = doImport; $('u-go').onclick = doUnlock;
$('u-switch').onclick = () => show('accounts');
$('seedOk').onchange = () => { $('seedDone').disabled = !$('seedOk').checked; };
$('seedDone').onclick = seedDone;
$('x-next').onclick = reviewSend; $('r-go').onclick = confirmSend; $('n-go').onclick = sendNftNow; $('st-save').onclick = saveSettings;
$('x-max').onclick = () => { if (!info) return; const m = BigInt(info.balance) - feeArtoshi(); $('x-amt').value = m > 0n ? artoshiToArtStr(m) : '0'; };
const ENTER = { 'u-pass': doUnlock, 'c-p2': doCreate, 'i-p2': doImport, 'x-amt': reviewSend, 'n-to': sendNftNow };
document.addEventListener('keydown', e => { if (e.key === 'Enter' && ENTER[e.target.id]) { e.preventDefault(); ENTER[e.target.id](); } });
if (new URLSearchParams(location.search).has('tab')) document.body.classList.add('tab');
setInterval(() => { if (S && $('s-home').classList.contains('on')) refresh(); }, 15000);
start();
