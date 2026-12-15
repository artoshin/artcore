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
let extra = null;        // last assets / staking / prices for the current address
let stakeTo = null, unstakeFrom = null, tokenPick = null;
const hist = [];

/* ---------- screens ---------- */
function show(id, push = true) {
  const cur = document.querySelector('.scr.on');
  if (push && cur && cur.id !== 's-' + id) hist.push(cur.id.slice(2));
  document.querySelectorAll('.scr').forEach(e => e.classList.toggle('on', e.id === 's-' + id));
  $('menu').classList.add('hidden');
  const f = document.querySelector('#s-' + id + ' input:not([type=checkbox])'); if (f) setTimeout(() => f.focus(), 30);
  ({ home: renderHome, send: openSend, receive: openReceive, accounts: renderAccounts, settings: openSettings,
     stake: openStake, vpick: openPick, stakeamt: openStakeAmt, token: openToken, wmanage: openManage, privacy: openPrivacy, request: openRequest })[id]?.();
  if (id !== 'privacy') hideSecret();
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
  if (!info || info.address !== S.address) { $('h-bal').innerHTML = '—'; $('h-sub').textContent = ''; $('t-ast').innerHTML = '<div class="empty">Loading…</div>'; $('t-act').innerHTML = ''; $('t-nft').innerHTML = ''; extra = null; }
  refresh();
}
async function refresh() {
  if (!S) return;
  const addr = S.address;
  try {
    const r = await fetch(`${getNodeUrl()}/address/${addr}?nft_limit=120`);   // nft_count still counts all
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const d = await r.json(); if (!S || S.address !== addr) return;
    info = { ...d, address: addr };
    $('h-net').className = 'net ok';
    renderActivity(d.txs || []); renderNfts(d.nfts || [], d.nft_count);
    if (extra && extra.address === addr) renderAssets();
    loadExtra(addr);
  } catch (e) {
    $('h-net').className = 'net bad';
    if (!info) { $('h-bal').innerHTML = '—'; $('t-act').innerHTML = `<div class="empty">Cannot reach the node<br><span class="small">${esc(getNodeUrl())}</span></div>`; }
  }
}
const TL = { token_transfer: 'Token transfer', token_multisend: 'Token transfer', art_multisend: 'Multi-send', transfer: 'Transfer', coinbase: 'Mining reward', nft_transfer: 'NFT transfer', validator_reg: 'Validator registration', stake: 'Stake', unstake: 'Unstake', unstake_release: 'Unstake returned', staker_reward: 'Staking reward', validator_reward: 'Validator reward', claim: 'Claim rewards' };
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
function renderNfts(nfts, count) {
  const total = count !== undefined ? count : nfts.length;
  $('h-nftn').textContent = total ? total : '';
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

/* ---------- assets: ART first, then the native tokens this address holds ---------- */
const big = (v) => { try { return BigInt(v || 0); } catch (e) { return 0n; } };
const artFloat = (sat) => Number(sat) / 1e8;
async function getJson(path) { const r = await fetch(getNodeUrl() + path); if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }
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
  extra = { address: addr, tokens: (assets && assets.tokens) || [], lp: (assets && assets.lp_shares) || [], spot, staker, vals: (vals && vals.validators) || [], price };
  renderAssets();
  if ($('s-stake').classList.contains('on')) renderStake();
}
async function usdPrice() {
  const u = (localStorage.getItem('aw_price_url') || '').trim();
  if (!u) return null;
  try {
    const d = await (await fetch(u)).json();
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
function renderAssets() {
  if (!info || !S) return;
  const b = info.breakdown || {};
  const utxo = big(b.utxo ?? info.balance), locked = big(b.locked), claim = big(b.unclaimed_staker_rewards) + big(b.unclaimed_validator_earnings), mat = big(b.immature);
  const toks = (extra && extra.address === S.address) ? extra.tokens : [];
  let tokArt = 0n;
  for (const t of toks) { const v = tokenValue(t); if (v) tokArt += v; }
  const total = utxo + claim + tokArt;
  const usd = localStorage.getItem('aw_unit') === 'usd';
  $('h-unit').textContent = usd ? 'USD ⇄ ART' : 'ART ⇄ USD';
  $('h-bal').innerHTML = esc(money(total)) + (usd ? '' : '<span>ART</span>');
  const want = expectedChain();
  if (info.chain_id && want.chainId && info.chain_id !== want.chainId) {
    $('h-net').className = 'net bad'; $('h-sub').innerHTML = `<span class="netwarn">${want.network === 'mainnet' ? 'This node is not on mainnet (mainnet is not live yet).' : 'This node is on another network.'} Nothing can be signed.</span>`;
    return renderAssetsList(utxo, claim, locked, toks, usd);
  }
  $('h-sub').textContent = usd && !(extra && extra.price) ? 'No USD price yet (Settings)' :
    ['Available ₳' + fmtArt(info.balance), locked > 0n ? 'staked ₳' + fmtArt(locked) : '', mat > 0n ? 'maturing ₳' + fmtArt(mat) : ''].filter(Boolean).join(' · ');
  renderAssetsList(utxo, claim, locked, toks, usd);
}
function renderAssetsList(utxo, claim, locked, toks, usd) {
  const art = `<div class="row art click" data-go="stake"><div class="tic">₳</div><div class="mid"><div>ArtCoin</div><div>${esc(['₳' + fmtArt(info.balance) + ' available', locked > 0n ? '₳' + fmtArt(locked) + ' staked' : '', claim > 0n ? '₳' + fmtArt(claim) + ' to claim' : ''].filter(Boolean).join(' · '))}</div></div>
    <div class="val"><div>${esc(fmtArt(utxo + claim))} ART</div><div>${esc(usd ? money(utxo + claim) : '')}</div></div></div>`;
  const rows = toks.map((t, i) => {
    const v = tokenValue(t), h = parseInt(sha256Utf8(t.asset).slice(0, 4), 16) % 360;
    return `<div class="row click" data-tok="${i}"><div class="tic" style="background:hsl(${h} 55% 45%)">${esc(t.symbol.slice(0, 3))}</div><div class="mid"><div>${esc(t.name)}</div><div>${esc(t.symbol)} · ${esc(short(t.asset))}</div></div>
      <div class="val"><div>${esc(fmtUnits(t.balance, t.decimals))} ${esc(t.symbol)}</div><div>${v === null ? 'no market' : esc(money(v))}</div></div></div>`;
  }).join('');
  $('t-ast').innerHTML = art + (toks.length ? `<div class="secthead">Tokens · ${toks.length}</div>` + rows : (extra ? '<div class="empty small">No other tokens yet</div>' : ''));
}

/* ---------- staking ---------- */
const vname = (a) => { const v = extra && extra.vals.find(x => x.address === a); return v && v.name ? v.name : short(a); };
function openStake() { err('k-err'); renderStake(); if (S) loadExtra(S.address); }
function renderStake() {
  const st = extra && extra.staker, b = (info && info.breakdown) || {};
  const stakes = (st && st.stakes) || [];
  let staked = 0n, ownExtra = 0n;
  // a validator's stake on itself is its own stake, not a delegation: the registration stake is
  // registered_validator_stake and every later `stake` to itself is listed among its stakes
  stakes.filter(x => x.validator === S.address).forEach(x => { ownExtra += artToArtoshi(String(x.amount)); });
  const list = stakes.filter(x => x.validator !== S.address)
    .map(x => { const a = artToArtoshi(String(x.amount)); staked += a; return { v: x.validator, a }; });
  const own = big(b.registered_validator_stake) + ownExtra;
  const unb = b.unbonding !== undefined ? big(b.unbonding) : big(b.locked) - staked - own;
  const rew = big(b.unclaimed_staker_rewards) + big(b.unclaimed_validator_earnings);
  $('k-staked').textContent = '₳' + fmtArt(staked) + (own > 0n ? ' (+₳' + fmtArt(own) + ' own validator stake)' : '');
  $('k-unb').textContent = '₳' + fmtArt(unb > 0n ? unb : 0n);
  $('k-rew').textContent = '₳' + fmtArt(rew);
  $('k-claim').classList.toggle('hidden', rew <= 0n);
  $('k-list').innerHTML = list.length ? list.map((x, i) => `<div class="mystk"><span class="dot-id" style="background:${avatar(x.v)}"></span><div class="mid"><div>${esc(vname(x.v))}</div><div class="mono">${esc(short(x.v))}</div></div>
      <b>₳${esc(fmtArt(x.a))}</b> <button class="link small" data-unstake="${i}">Unstake</button> <button class="link small" data-addto="${i}">Add</button></div>`).join('')
    : '<p class="muted small">You are not staking yet.</p>';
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
  $('sa-avail').textContent = mode === 'stake' ? 'Available: ₳' + fmtArt(info ? info.balance : 0) : 'Staked here: ₳' + fmtArt(unstakeFrom.a);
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
  let m = big(info && info.balance) - stakeFee();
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
    await signAndSend(unstakeFrom ? 'unstake' : 'stake', '0'.repeat(64), 0n, BigInt(calcMinFee(memo)), memo);
    $('d-title').textContent = (unstakeFrom ? 'Unstaking ₳' : 'Staked ₳') + fmtArt(amt);
    $('d-text').textContent = unstakeFrom ? 'It becomes spendable 10 blocks after the next block.' : 'It counts from the next block; rewards are paid every epoch.';
    $('sa-amt').value = ''; info = null; extra = null; hist.length = 0; show('done', false); setTimeout(refresh, 4000);
  } catch (e) { err('sa-err', e.message); }
  busy(b, false); await saveSession();
}
async function doClaim() {
  const b = $('k-claim'); busy(b, true, '…'); err('k-err');
  try {
    const rew = $('k-rew').textContent;
    await signAndSend('claim', '0'.repeat(64), 0n, BigInt(calcMinFee('')), '');
    $('d-title').textContent = 'Claimed ' + rew; $('d-text').textContent = 'Rewards are added to your balance with the next block (spendable after they mature).';
    info = null; extra = null; hist.length = 0; show('done', false); setTimeout(refresh, 4000);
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
  const fee = BigInt(calcMinFee(memo));
  if (big(info && info.balance) < fee) return err('tk-err', 'Not enough ART for the network fee (₳' + fmtArt(fee) + ')');
  const b = $('tk-go'); busy(b, true, 'Sending…');
  try {
    await signAndSend('token_transfer', '0'.repeat(64), 0n, fee, memo);
    $('d-title').textContent = 'Sent ' + fmtUnits(u, t.decimals) + ' ' + t.symbol; $('d-text').textContent = 'It moves when the next block is mined.';
    info = null; extra = null; hist.length = 0; show('done', false); setTimeout(refresh, 4000);
  } catch (e) { err('tk-err', e.message); }
  busy(b, false); await saveSession();
}

/* ---------- recipients: an address, or an ArtName (name.art) resolved on the wallet's own node ---------- */
const bareName = (s) => { const n = String(s || '').trim().toLowerCase(); return ArtPay.NAME.test(n) ? n.slice(0, -4) : null; };
async function resolveTo(input) {
  const s = String(input || '').trim();
  if (isValidAddress(s)) return { address: s, name: '' };
  const n = bareName(s);
  if (!n) throw new Error('Enter an ART1 address or a name ending in .art');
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
  if (to === S.address) return err('x-err', 'This is your own address');
  if (!/^\d+(\.\d{1,8})?$/.test(amtS) || artToArtoshi(amtS) <= 0n) return err('x-err', 'Enter an amount');
  const amt = artToArtoshi(amtS), memo = req ? ArtPay.memo(req) : '';
  const fee = feeArtoshi() + BigInt(calcMinFee(memo) - calcMinFee(''));     // the memo adds bytes, so the same fee rate costs a little more
  if (info && amt + fee > BigInt(info.balance)) return err('x-err', 'Not enough ART (amount + fee is ₳' + fmtArt(amt + fee) + ')');
  pending = { to, name, amt, fee, memo, req };
  $('r-amt').textContent = '₳' + fmtArt(amt) + ' ART';
  $('r-to').textContent = to; $('r-fee').textContent = '₳' + fmtArt(fee); $('r-tot').textContent = '₳' + fmtArt(amt + fee);
  const rowIf = (id, v) => { $(id + 'row').classList.toggle('hidden', !v); $(id).textContent = v || ''; };
  rowIf('r-name', name); rowIf('r-for', req ? [req.label, req.message].filter(Boolean).join(' · ') : '');
  rowIf('r-inv', memo); rowIf('r-exp', req && req.exp ? new Date(req.exp * 1000).toLocaleString() : '');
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
  return out;
}
async function confirmSend() {
  const b = $('r-go'); busy(b, true, 'Sending…'); err('r-err');
  try {
    if (pending.req && ArtPay.expired(pending.req)) throw new Error('This payment request has expired');
    if (pending.name) { const r = await resolveTo(pending.name); if (r.address !== pending.to) throw new Error(pending.name + ' changed owner. Nothing was sent.'); }
    await signAndSend('transfer', pending.to, pending.amt, pending.fee, pending.memo || '');
    $('d-title').textContent = 'Sent ₳' + fmtArt(pending.amt);
    $('d-text').textContent = 'It is confirmed when the next block is mined.';
    $('x-to').value = ''; $('x-amt').value = ''; $('x-amt').disabled = false; $('x-req').classList.add('hidden'); $('x-toh').textContent = ''; payReq = null; pending = null; info = null;
    hist.length = 0; show('done', false); setTimeout(refresh, 4000);
  } catch (e) { err('r-err', e.message); }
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
      S = null; info = null; if (hasChrome) await chrome.storage.session.remove('s'); askUnlock(a);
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
  if (S && S.address === a) { S = null; info = null; extra = null; if (hasChrome) await chrome.storage.session.remove('s'); await syncDappState(null); return start(); }
  back();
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
  if ($('pv-out')) { $('pv-out').classList.add('hidden'); $('pv-words').innerHTML = ''; $('pv-key').textContent = ''; $('pv-go').classList.remove('hidden'); }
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
    pvSecret = sec.seed;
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
const NET_NODES = { mainnet: 'https://artcoinexplorer.vercel.app', testnet: 'https://artcoinexplorer.vercel.app' };   // defaults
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
function openSettings() { setNetSeg(currentNetwork() === 'mainnet' ? 'mainnet' : 'testnet'); $('st-node').value = getNodeUrl(); $('st-price').value = localStorage.getItem('aw_price_url') || ''; err('st-err'); renderSites(); }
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
  info = null; syncDappState(S ? S.address : localStorage.getItem('aw_popup_last')); toastMsg('Saved'); home();
}

/* ---------- wiring ---------- */
document.addEventListener('click', e => {
  const g = e.target.closest('[data-go]'); if (g) return show(g.dataset.go);
  if (e.target.closest('[data-back]')) return back();
  if (e.target.closest('[data-home]')) return home();
  const t = e.target.closest('.tabs button');
  if (t) { document.querySelectorAll('.tabs button').forEach(x => x.classList.toggle('on', x === t)); ['ast', 'act', 'nft'].forEach(k => $('t-' + k).classList.toggle('hidden', t.dataset.tab !== k)); return; }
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
  const m = e.target.closest('[data-m]');
  if (m) {
    $('menu').classList.add('hidden');
    if (m.dataset.m === 'full') { if (hasChrome) chrome.tabs.create({ url: chrome.runtime.getURL('wallet.html') }); else location.href = 'wallet.html'; return; }
    if (m.dataset.m === 'settings') return show('settings');
    if (m.dataset.m === 'privacy') return show('privacy');
    if (m.dataset.m === 'lock') return lock();
  }
  if (!e.target.closest('#menu') && !e.target.closest('#h-menu')) $('menu').classList.add('hidden');
  if (!e.target.closest('#netmenu') && !e.target.closest('#h-net')) $('netmenu').classList.add('hidden');
});
$('h-menu').onclick = () => $('menu').classList.toggle('hidden');
$('h-acct').onclick = () => show('accounts');
$('h-addr').onclick = copyAddr; $('q-copy').onclick = copyAddr;
$('h-exp').onclick = () => { const u = EXPLORER + '/address/' + (S ? S.address : ''); if (hasChrome) chrome.tabs.create({ url: u }); else window.open(u); };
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
$('iv-link').onclick = () => ivReq && copyText(ArtPay.link(EXPLORER, ivReq), 'Payment link copied');
watchTo('x-to', 'x-toh'); watchTo('tk-to', 'tk-toh'); watchTo('n-to', 'n-toh');
$('k-claim').onclick = doClaim; $('sa-go').onclick = doStake; $('tk-go').onclick = sendToken;
$('sa-max').onclick = () => { $('sa-amt').value = artoshiToArtStr(maxStake()); };
$('tk-max').onclick = () => { if (tokenPick) $('tk-amt').value = fmtUnits(tokenPick.balance, tokenPick.decimals); };
$('v-q').oninput = () => renderPick(false);
$('x-max').onclick = () => { if (!info) return; const m = BigInt(info.balance) - feeArtoshi(); $('x-amt').value = m > 0n ? artoshiToArtStr(m) : '0'; };
const ENTER = { 'rq-msg': createRequest, 'pv-pass': revealSecret, 'wm-pass': removeWallet, 'u-pass': doUnlock, 'c-p2': doCreate, 'i-p2': doImport, 'x-amt': reviewSend, 'n-to': sendNftNow, 'sa-amt': doStake, 'tk-amt': sendToken };
document.addEventListener('keydown', e => { if (e.key === 'Enter' && ENTER[e.target.id]) { e.preventDefault(); ENTER[e.target.id](); } });
if (new URLSearchParams(location.search).has('tab')) document.body.classList.add('tab');
setInterval(() => { if (S && $('s-home').classList.contains('on')) refresh(); }, 15000);
start();
