/* ArtCoin Wallet: the approval window for a dApp request (connect, send a transaction, sign a message).
   Opened by background.js with ?id=<request id>; the request itself is in chrome.storage.session. The key is only
   used here, after the user presses Approve, with the same signing code as the popup (core.js). */
'use strict';
const LOCK_MS = 15 * 60 * 1000;
const ZERO = '0'.repeat(64);
const MAX_MEMO = 32768;
const MSG_PREFIX = '\x19ArtCoin Signed Message:\n';
// what a dApp may ask the wallet to sign (shield / staking-pool privacy actions need the wallet's own note keys)
const TX_TYPES = new Set(['transfer', 'art_multisend', 'nft_transfer', 'nft_merge', 'validator_register', 'validator_set_name',
  'validator_exit', 'validator_commission', 'stake', 'unstake', 'claim', 'gov_propose', 'gov_vote', 'name_register',
  'name_renew', 'name_transfer', 'name_set_primary', 'token_create', 'token_transfer', 'token_mint', 'token_burn',
  'token_multisend', 'collection_create', 'item_mint', 'item_mint_batch', 'item_transfer', 'item_transfer_batch',
  'item_burn', 'collection_sale', 'public_mint', 'listing_create', 'listing_cancel', 'listing_buy', 'auction_create',
  'auction_bid', 'auction_settle', 'auction_cancel', 'order_place', 'order_cancel', 'pool_create', 'pool_add',
  'pool_remove', 'pool_swap', 'msig_create', 'msig_deposit', 'msig_propose', 'msig_approve', 'msig_cancel',
  'lock_create', 'lock_claim', 'htlc_create', 'htlc_claim', 'htlc_refund',
  'token_fair_create', 'token_fair_mint', 'token_fair_close', 'token_fair_unlock']);
const TITLES = {
  transfer: 'Send ART', art_multisend: 'Send ART to several addresses', nft_transfer: 'Send an ArtNFT', nft_merge: 'Merge ArtNFTs',
  validator_register: 'Register as a validator', validator_set_name: 'Rename validator', validator_exit: 'Exit as a validator',
  validator_commission: 'Change validator commission', stake: 'Stake ART', unstake: 'Unstake ART', claim: 'Claim rewards',
  gov_propose: 'Create a governance proposal', gov_vote: 'Vote on a proposal', name_register: 'Register an ArtName',
  name_renew: 'Renew an ArtName', name_transfer: 'Transfer an ArtName', name_set_primary: 'Set your primary ArtName',
  token_create: 'Create a token', token_transfer: 'Send tokens', token_mint: 'Mint tokens', token_burn: 'Burn tokens',
  token_multisend: 'Send tokens to several addresses', collection_create: 'Create an NFT collection', item_mint: 'Mint an NFT',
  item_mint_batch: 'Mint NFTs', item_transfer: 'Send an NFT', item_transfer_batch: 'Send NFTs', item_burn: 'Burn an NFT',
  collection_sale: 'Change a collection sale', public_mint: 'Mint from a collection sale', listing_create: 'List for sale',
  listing_cancel: 'Cancel a listing', listing_buy: 'Buy a listing', auction_create: 'Start an auction', auction_bid: 'Bid in an auction',
  auction_settle: 'Settle an auction', auction_cancel: 'Cancel an auction', order_place: 'Place an order', order_cancel: 'Cancel an order',
  pool_create: 'Create a liquidity pool', pool_add: 'Add liquidity', pool_remove: 'Remove liquidity', pool_swap: 'Swap',
  msig_create: 'Create a multisig vault', msig_deposit: 'Deposit into a multisig', msig_propose: 'Propose a multisig payment',
  msig_approve: 'Approve a multisig payment', msig_cancel: 'Cancel a multisig proposal', lock_create: 'Create a vesting lock',
  lock_claim: 'Claim from a vesting lock', htlc_create: 'Create a hash-locked payment', htlc_claim: 'Claim a hash-locked payment',
  htlc_refund: 'Refund a hash-locked payment',
  token_fair_create: 'Launch a fair-mint token', token_fair_mint: 'Mint from a fair launch',
  token_fair_close: 'Close an ended fair mint', token_fair_unlock: 'Unlock your premine',
};

const id = new URLSearchParams(location.search).get('id');
let REQ = null, S = null, TX = null;

const short = (a) => (a && a.length > 20 ? a.slice(0, 10) + '…' + a.slice(-6) : String(a));
// a whole address in groups of 4: an approval shows every character, so a vanity look-alike matching the start and end
// (address poisoning: ~48 bits are enough to fake what short() shows) cannot pass unnoticed (review of release67)
const full = (a) => (typeof a === 'string' && a.startsWith('ART1') ? a.match(/.{1,4}/g).join(' ') : String(a));
const jget = (k, d) => { try { const v = JSON.parse(localStorage.getItem(k)); return v == null ? d : v; } catch (e) { return d; } };
const contacts = () => jget('aw_contacts', {});
const knownAddrs = () => [...new Set([...Object.keys(contacts()), ...jget('aw_recent', []).map((r) => r && r.address).filter(Boolean),
                                     ...getIndex()])];
// the popup's rule: same first 6 and last 4 characters after "ART1", but another address
const lookAlike = (a, b) => a !== b && a.slice(4, 10) === b.slice(4, 10) && a.slice(-4) === b.slice(-4);
// what to say about an address the site wants this wallet to pay / hand something to
const DEAD_ADDRESS = 'ART1dead00000000000000000000000000000000000000000000000000000000ad569634dead';
function addrNotes(a, what) {
  if (typeof a !== 'string' || !a.startsWith('ART1')) return [];
  if (a === DEAD_ADDRESS) return ['DANGER: ' + what + ' is the DEAD address. Nobody holds its key: what is sent there is locked for ever and can never be moved or returned.'];
  const known = knownAddrs(), c = contacts();
  if (c[a]) return [];
  if (known.includes(a)) return [];
  const look = known.find((k) => lookAlike(k, a));
  if (look) return ['DANGER: ' + what + ' starts and ends like ' + (c[look] ? c[look] + ' (' + short(look) + ')' : short(look)) +
                    ' but it is a DIFFERENT address. Scammers make look-alike addresses so that the wrong one is used. Compare every character.'];
  return [what + ' is an address this wallet has never paid before: compare it, character by character, with the one you expect.'];
}
const err = (m) => { $('q-err').textContent = m || ''; };
function row(k, v, big, cls) {
  const d = document.createElement('div');
  const s = document.createElement('span'); s.textContent = k;
  const b = document.createElement('b'); b.textContent = v; if (big) b.className = 'big'; if (cls) b.classList.add(cls);
  d.append(s, b); $('q-rows').append(d);
}

async function loadSession() {
  const r = (await chrome.storage.session.get('s')).s;
  if (!r || r.until < Date.now() || !getWalletRec(r.address)) return null;
  return r;
}
const LOCK_MIN = () => (Number(localStorage.getItem('aw_lock_min')) || 15) * 60 * 1000;   // the popup's setting
async function saveSession() { await chrome.storage.session.set({ s: { ...S, until: Date.now() + LOCK_MIN() } }); }
function selectedAddress() {
  const idx = getIndex(), last = localStorage.getItem('aw_popup_last');
  return idx.includes(last) ? last : idx[0] || null;
}
async function syncState(address) {
  const want = expectedChain();
  await chrome.storage.local.set({ aw_state: { address: address || null, network: want.network, chainId: want.chainId || null, node: getNodeUrl() } });
}

/* ---------- answering ---------- */
async function answer(res) {
  await chrome.storage.session.remove(['req_' + id]);
  const w = await chrome.windows.getCurrent();
  await chrome.storage.session.remove('win_' + w.id);
  if (REQ) await chrome.tabs.sendMessage(REQ.tabId, { type: 'art-res', rid: id, ...res }, { frameId: REQ.frameId }).catch(() => {});
  window.close();
}
const reject = (code = 4001, message = 'The user rejected the request') => answer({ error: { code, message } });

/* ---------- checking what the dApp asked for ---------- */
function isInt(v) { return Number.isSafeInteger(v) && v >= 0; }
// what a busy mempool asks right now: a multiple of the minimum fee (/fee: min_multiplier; 1 when it is not busy)
let BUSY = 1;
const MAX_BUSY = 10;
async function loadBusy() {
  // capped: the node's figure is advice; a hostile node (or a MITM on HTTP) could otherwise raise every default fee and the
  // "more than 10 times" warning with it (review of release67)
  try { const r = await fetch(`${getNodeUrl()}/fee?size=440`); if (r.ok) BUSY = Math.min(MAX_BUSY, Math.max(1, Math.floor(Number((await r.json()).min_multiplier)) || 1)); } catch (e) {}
}
function memoObject(memo) {
  try { const d = JSON.parse(memo); return d && typeof d === 'object' && !Array.isArray(d) ? d : null; } catch (e) { return null; }
}
// one line per receiver / item / owner of a batch
function entryText(e) {
  if (typeof e === 'string') return full(e);
  if (!e || typeof e !== 'object') return String(e);
  return Object.entries(e).map(([k, v]) => (k === 'to' ? '→ ' + full(v) : k + ' ' + (typeof v === 'object' ? JSON.stringify(v) : v))).join(' · ');
}
function checkTx(p) {
  if (!p || typeof p !== 'object') throw new Error('params must be an object');
  const t = p.tx_type || 'transfer';
  if (!TX_TYPES.has(t)) throw new Error('This wallet does not sign "' + t + '" for websites');
  const amount = Number(p.amount ?? 0), recipient = p.recipient || ZERO, memo = p.memo ?? '';
  if (!isInt(amount)) throw new Error('amount must be a whole number of artoshi');
  if (typeof memo !== 'string' || memo.length > MAX_MEMO) throw new Error('memo must be a string');
  if (t === 'transfer' || t === 'nft_transfer') { if (!isValidAddress(recipient)) throw new Error('Invalid recipient address'); }
  else if (recipient !== ZERO) throw new Error('Actions are sent to the zero recipient');
  if (t === 'transfer' && amount < 10000) throw new Error('A transfer moves at least 0.0001 ART');
  // an action's memo is what the node executes: it must be an object this window can show, field by field. (With a space in front of
  // it the node read the memo and the window did not: no recipient, no warning about a look-alike address.)
  if (t !== 'transfer' && t !== 'nft_transfer' && memo !== '' && !memoObject(memo)) throw new Error('The memo of "' + t + '" must be a JSON object');
  const min = calcMinFee(memo);
  const fee = p.fee === undefined || p.fee === null ? min * BUSY : Number(p.fee);   // a busy network asks for more (/fee)
  if (!isInt(fee) || fee < min) throw new Error('fee below the minimum of ' + min + ' artoshi');
  return { tx_type: t, recipient, amount, memo, fee };
}

// memo fields that hold artoshi (shown as ART) and friendlier labels, per transaction type
const ART_FIELDS = { stake: ['amount'], unstake: ['amount'], listing_create: ['price'], auction_create: ['reserve'], auction_bid: ['amount'],
  pool_create: ['art'], pool_add: ['art'], msig_deposit: ['amount'], msig_propose: ['amount'], lock_create: ['amount'], htlc_create: ['amount'] };
const FIELD_LABELS = { stake: { amount: 'Amount to stake', validator: 'Validator' }, unstake: { amount: 'Amount to unstake', validator: 'Validator' } };
const LEADS = {
  stake: 'This site asks your wallet to stake ART. It stays in your address, locked while staked, and earns a share of the validator rewards.',
  unstake: 'This site asks your wallet to unstake ART. It becomes spendable after the unbonding period.',
  claim: 'This site asks your wallet to claim your staking rewards into your balance.',
};
// the validator's public name, from the wallet's own node (shown next to the address)
async function validatorName(addr) {
  try {
    const v = await (await fetch(`${getNodeUrl()}/validator/${addr}`)).json();
    if (v && v.name) document.querySelectorAll('#q-rows b').forEach((b) => { if (b.textContent === full(addr)) b.textContent = v.name + ' · ' + full(addr); });
  } catch (e) { /* the address alone is shown */ }
}

// what a multisig approval pays, from the wallet's own node: the transaction itself only names the proposal
async function showProposal(pid) {
  const warn = (m) => { $('q-warn').textContent = (m + ' ' + $('q-warn').textContent).trim(); $('q-warn').classList.remove('hidden');
                        if (m.startsWith('DANGER')) $('q-warn').classList.add('danger'); };
  try {
    const v = await (await fetch(`${getNodeUrl()}/vault/${encodeURIComponent(pid)}`)).json();
    if (!v || v.kind !== 'proposal') throw new Error('unknown');
    row('Pays from the multisig', v.asset ? String(v.amount) + ' units of token ' + v.asset : '₳' + fmtArt(v.amount), true);
    row('To', full(v.to), false, 'addr');
    row('Proposed by', full(v.by), false, 'addr');
    addrNotes(v.to, 'The address it pays').forEach(warn);
  } catch (e) { warn('Your node could not show what this proposal pays. Approve only if you know it.'); }
}

function showTx(tx) {
  $('q-title').textContent = TITLES[tx.tx_type] || tx.tx_type;
  $('q-lead').textContent = LEADS[tx.tx_type] || 'This site asks your wallet to sign and send a transaction.';
  if (tx.recipient !== ZERO) row('To', full(tx.recipient), false, 'addr');
  if (tx.amount > 0) row('ART leaving your wallet', '₳' + fmtArt(tx.amount), true);
  const d = memoObject(tx.memo);
  if (d) {
    const artKeys = ART_FIELDS[tx.tx_type] || [];
    for (const [k, v] of Object.entries(d)) {
      if (k === 'app_fee' && v && typeof v === 'object') {          // rules v11: a payment to the app, in this transaction
        row('App fee', '₳' + fmtArt(v.amount) + ' → ' + full(v.to), false, 'addr');
        continue;
      }
      const label = (FIELD_LABELS[tx.tx_type] || {})[k] || k;
      if (artKeys.includes(k) && Number.isSafeInteger(v) && !(d.asset && k === 'amount')) row(label, '₳' + fmtArt(v), k === 'amount');
      else if (k === 'validator' && typeof v === 'string') { row(label, full(v), false, 'addr'); validatorName(v); }
      else if (Array.isArray(v)) {
        row(label, v.length + (v.length === 1 ? ' entry' : ' entries'));
        v.forEach((e, i) => row('  ' + (i + 1), tx.tx_type === 'art_multisend' && e && Number.isSafeInteger(e.amount)
          ? '₳' + fmtArt(e.amount) + ' → ' + full(e.to) : entryText(e), false, 'addr'));
      }
      else if (v && typeof v === 'object') row(label, JSON.stringify(v).slice(0, 60));
      else if (k === 'name' && tx.tx_type.startsWith('name_')) row('ArtName', v + '.art');
      else if (typeof v === 'string' && v.startsWith('ART1')) row(label, full(v), false, 'addr');
      else row(label, String(v));
    }
  } else if (tx.memo) row('Memo', tx.memo.length > 70 ? tx.memo.slice(0, 70) + '…' : tx.memo);
  row('Network fee', '₳' + fmtArt(tx.fee));
  row('Total paid', '₳' + fmtArt(tx.amount + tx.fee), true);
  row('Network', expectedChain().network);
  if (tx.memo) { $('q-raw').classList.remove('hidden'); $('q-raw-text').textContent = tx.memo; }
  const warns = [];
  if (tx.recipient !== ZERO) warns.push(...addrNotes(tx.recipient, 'The recipient'));
  if (d && d.app_fee && d.app_fee.to) warns.push(...addrNotes(d.app_fee.to, 'The app fee address'));
  if (d && typeof d.to === 'string') warns.push(...addrNotes(d.to, 'The receiving address'));
  // a batch: the dangerous addresses by number, and one line for the rest
  let strangers = 0;
  for (const [i, e] of (d ? Object.values(d).filter(Array.isArray).flat() : []).entries()) {
    const n = addrNotes(typeof e === 'string' ? e : e && e.to, 'Entry ' + (i + 1));
    if (n.length && n[0].startsWith('DANGER')) warns.unshift(n[0]); else strangers += n.length;
  }
  if (strangers) warns.push(strangers + ' of the addresses in the list were never paid by this wallet before: compare them with the ones you expect.');
  // the warning's threshold does not grow with the node's busy figure beyond 20x the minimum (a busy figure of 10 used to
  // move it to 100x: review of release68)
  { const min = calcMinFee(tx.memo);
    if (tx.fee > Math.min(10 * min * BUSY, 20 * min)) warns.push('The site set a fee much higher than what the network asks now.'); }
  if (d && d.app_fee && d.app_fee.amount > tx.amount / 2)
    warns.push('More than half of what you pay is an app fee to the site, not the action itself.');
  if (tx.tx_type === 'validator_exit') warns.push('Exiting starts the unbonding of your validator stake.');
  if (tx.tx_type === 'name_transfer' || tx.tx_type === 'nft_transfer' || tx.tx_type.endsWith('_transfer_batch'))
    warns.push('Check the recipient: transfers cannot be undone.');
  if (warns.length) {
    $('q-warn').textContent = warns.join(' ');
    $('q-warn').classList.remove('hidden');
    $('q-warn').classList.toggle('danger', warns.some((w) => w.startsWith('DANGER')));
  }
}

/* ---------- art_pay: a payment request (artcoin: URI, …/pay link, or its fields) ---------- */
let PAY = null;
async function checkPay(p) {
  const r = typeof p === 'string' ? ArtPay.parse(p) : p && typeof p.request === 'string' ? ArtPay.parse(p.request) : ArtPay.check(p || {});
  const want = expectedChain().network;
  if (r.net && r.net !== want) throw new Error('This request is for ' + r.net + '; the wallet is on ' + want);
  if (ArtPay.expired(r)) throw new Error('This payment request has expired');
  if (r.amount === null) throw new Error('A payment request from a website must name the amount');
  let to = r.to;
  if (r.name) {
    const d = await (await fetch(`${getNodeUrl()}/name/resolve/${encodeURIComponent(r.name.slice(0, -4))}`)).json().catch(() => ({}));
    if (!d || !d.address) throw new Error(r.name + ' is not registered');
    if (to && d.address !== to) throw new Error(r.name + ' does not point to the address in this request');
    to = d.address;
  }
  if (!isValidAddress(to)) throw new Error('Invalid recipient address');
  if (r.amount < 10000n) throw new Error('A transfer moves at least 0.0001 ART');
  const memo = ArtPay.memo(r);
  return { r, tx: { tx_type: 'transfer', recipient: to, amount: Number(r.amount), memo, fee: calcMinFee(memo) * BUSY } };
}
function showPay(p, host) {
  const r = p.r, tx = p.tx;
  $('q-title').textContent = 'Pay';
  $('q-lead').textContent = (r.label || host) + ' asks you to pay this request. Check the amount and who receives it.';
  if (r.label) row('Pay to', r.label);
  if (r.message) row('For', r.message);
  if (r.name) row('ArtName', r.name);
  row('Address', full(tx.recipient), false, 'addr');
  if (r.invoice) row('Invoice', r.invoice);
  row('Amount', '₳' + fmtArt(tx.amount), true);
  row('Network fee', '₳' + fmtArt(tx.fee));
  row('Total paid', '₳' + fmtArt(tx.amount + tx.fee), true);
  if (r.exp) row('Pay before', new Date(r.exp * 1000).toLocaleString());
  row('Network', expectedChain().network);
  const warns = addrNotes(tx.recipient, 'The address');
  if (warns.length) {
    $('q-warn').textContent = warns.join(' ');
    $('q-warn').classList.remove('hidden');
    $('q-warn').classList.toggle('danger', warns.some((w) => w.startsWith('DANGER')));
  }
}

/* ---------- actions ---------- */
async function signAndSend(tx) {
  const node = getNodeUrl();
  const d = await (await fetch(`${node}/address/${S.address}?nft_limit=1`)).json();   // only the nonce and chain id
  const nonce = d.next_nonce || ((d.nonce || 0) + 1), chainId = d.chain_id || '';
  if (!chainId) throw new Error('The node did not return a chain id');
  assertPinnedChain(chainId);
  const timestamp = Math.floor(Date.now() / 1000);
  const f = { sender: S.address, recipient: tx.recipient, amount: tx.amount, fee: tx.fee, nonce, timestamp, tx_type: tx.tx_type, memo: tx.memo, chain_id: chainId };
  const sg = signTx(S.privHex, f), hash = sg.hash;
  const body = { ...f, timestamp: sg.timestamp, signature: sg.signature, public_key: S.pubHex };
  const out = await (await fetch(`${node}/tx/receive`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
  if (!out.ok) throw new Error(out.error || out.msg || 'The node refused the transaction');
  return { hash, id: hash.slice(0, 16), nonce };
}

function messageText(m) { return MSG_PREFIX + new TextEncoder().encode(m).length + '\n' + m; }

async function unlockIfNeeded() {
  if (S) return true;
  const addr = selectedAddress(), rec = addr && getWalletRec(addr);
  if (!rec) throw new Error('No wallet');
  const sec = parseSecret(await decryptSecret($('q-pass').value, rec));
  const prev = (await chrome.storage.session.get('s')).s;                 // keep the other unlocked wallets (popup.js)
  S = { address: addr, label: rec.label, privHex: sec.priv, pubHex: rec.publicKeyHex, keys: { ...((prev && prev.keys) || {}), [addr]: sec.priv } };
  await saveSession();
  return true;
}

async function approve() {
  const b = $('q-yes'); b.disabled = true; err();
  try {
    if (REQ.method === 'art_requestAccounts') {
      const addr = S ? S.address : selectedAddress();
      const conn = (await chrome.storage.local.get('aw_connected')).aw_connected || {};
      conn[REQ.origin] = { at: Date.now() };
      await syncState(addr);
      await chrome.storage.local.set({ aw_connected: conn });
      return answer({ result: [addr] });
    }
    try { await unlockIfNeeded(); } catch (e) { b.disabled = false; return err('Wrong password'); }
    if (REQ.method === 'art_signMessage') {
      const m = REQ.params.message;
      return answer({ result: { address: S.address, public_key: S.pubHex, message: m, signature: signMessage(S.privHex, messageText(m)) } });
    }
    if (REQ.method === 'art_sendTransaction') {
      $('q-yes').textContent = 'Sending…';
      return answer({ result: await signAndSend(TX) });
    }
    if (REQ.method === 'art_pay') {
      $('q-yes').textContent = 'Paying…';
      const again = await checkPay(REQ.params);           // the expiry and the name once more, right before signing
      if (again.tx.recipient !== PAY.tx.recipient) throw new Error('The receiver changed while this window was open. Nothing was paid.');
      const res = await signAndSend(PAY.tx);
      return answer({ result: { ...res, to: PAY.tx.recipient, amount: PAY.tx.amount, invoice: PAY.r.invoice || null } });
    }
  } catch (e) {
    err(e.message || String(e)); b.disabled = false; $('q-yes').textContent = REQ.method === 'art_pay' ? 'Pay' : 'Approve';
  }
}

async function start() {
  REQ = id ? (await chrome.storage.session.get('req_' + id))['req_' + id] : null;
  if (!REQ) { document.body.textContent = 'This request is no longer waiting.'; return; }
  $('q-host').textContent = new URL(REQ.origin).host;
  $('q-page').textContent = REQ.title || REQ.origin;
  $('q-no').onclick = () => reject();
  $('q-yes').onclick = approve;
  $('q-pass').addEventListener('keydown', (e) => { if (e.key === 'Enter') approve(); });

  const addr = selectedAddress();
  if (!addr) {
    $('q-title').textContent = 'No wallet yet';
    $('q-lead').textContent = 'Create or import a wallet in the ArtCoin Wallet extension first, then try again on the site.';
    $('q-yes').classList.add('hidden');
    return;
  }
  S = await loadSession();
  if (S && S.address !== addr) S = null;
  await syncState(addr);
  const rec = getWalletRec(addr);
  const who = (rec && rec.label ? rec.label + ' · ' : '') + short(addr);

  try {
    if (REQ.method === 'art_requestAccounts') {
      $('q-title').textContent = 'Connect';
      $('q-lead').textContent = 'This site wants to see your address and ask you to approve transactions. It cannot move funds without your approval.';
      row('Account', who); row('Network', expectedChain().network);
      $('q-yes').textContent = 'Connect';
      return;
    }
    if (REQ.method === 'art_signMessage') {
      const m = REQ.params && REQ.params.message;
      if (typeof m !== 'string' || !m.length || m.length > 4096) throw new Error('message must be a text of 1..4096 characters');
      $('q-title').textContent = 'Sign a message';
      $('q-lead').textContent = 'Signing proves you own this address. It does not send a transaction or move funds.';
      row('Account', who);
      $('q-msg').textContent = m; $('q-msg').classList.remove('hidden');
      $('q-yes').textContent = 'Sign';
    } else if (REQ.method === 'art_pay') {
      await loadBusy();
      PAY = await checkPay(REQ.params);
      showPay(PAY, new URL(REQ.origin).host);
      row('From', who);
      $('q-yes').textContent = 'Pay';
    } else if (REQ.method === 'art_sendTransaction') {
      await loadBusy();
      TX = checkTx(REQ.params);
      showTx(TX);
      if (TX.tx_type === 'msig_approve') await showProposal(String((memoObject(TX.memo) || {}).proposal));
      row('From', who);
      $('q-yes').textContent = 'Approve and send';
    }
    if (!S) { $('q-who').textContent = who; $('q-lock').classList.remove('hidden'); setTimeout(() => $('q-pass').focus(), 30); }
  } catch (e) {
    return reject(-32602, e.message);
  }
}
start();
