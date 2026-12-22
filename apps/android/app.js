/* Loaded before the wallet in the Android app: which nodes it uses, and the few things a WebView does through the system
   (clipboard, links, the back button, no screenshots of a recovery phrase). `ArtApp` is MainActivity's bridge. */
'use strict';
window.ART_APP = { nodes: { testnet: 'https://seed1.artcoin.network', mainnet: 'https://node1.artcoin.network' }, testnetOnly: true, version: 'VERSION' };
(() => {
  const n = window.ART_APP.nodes, sys = window.ArtApp;
  if (window.ART_APP.testnetOnly) localStorage.setItem('aw_network', 'testnet');
  else if (!localStorage.getItem('aw_network')) localStorage.setItem('aw_network', 'mainnet');
  if (!localStorage.getItem('aw_node_url')) localStorage.setItem('aw_node_url', n[localStorage.getItem('aw_network')] || n.mainnet);
  const SECRET = ['s-seed', 's-import', 's-create'];
  const on = () => (document.querySelector('.scr.on') || {}).id || '';
  const hidden = () => SECRET.includes(on()) || !!document.querySelector('#pv-out:not(.hidden)');
  if (sys) {
    const clip = { writeText: async (t) => { sys.copy(String(t), hidden()); }, readText: async () => { throw new Error('not available'); } };
    Object.defineProperty(navigator, 'clipboard', { value: clip, configurable: true });
    window.open = (u) => { sys.open(String(u)); return null; };
  }
  document.addEventListener('visibilitychange', () => { if (document.hidden && filming) stopScan(); });
  document.addEventListener('DOMContentLoaded', () => {
    scanButtons(); phone();
    document.querySelectorAll('#s-create .muted').forEach(e => { e.textContent = e.textContent.replace('on this browser only', 'in this app only'); });
    document.querySelectorAll('#menu [data-m=full]').forEach(e => e.remove());
    if (window.ART_APP.testnetOnly) document.querySelectorAll('#netmenu [data-net=mainnet], #st-netseg [data-n=mainnet]').forEach(e => e.remove());
    if (sys) {
      const upd = () => sys.secure(hidden());
      new MutationObserver(upd).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['class'] });
      upd();
    }
  });
  /* QR codes: an address, an ArtName or a payment request, read with the camera. The pictures never leave this page. */
  let stopScan = null, filming = false;
  async function scan(put) {
    if (stopScan) return;
    const box = document.createElement('div'); box.id = 'scan';
    box.innerHTML = '<video playsinline muted></video><div class="frame"></div><p>Point the camera at a QR code</p><button class="btn ghost">Cancel</button>';
    document.body.append(box);
    const video = box.querySelector('video'), msg = box.querySelector('p'), cv = document.createElement('canvas'), cx = cv.getContext('2d', { willReadFrequently: true });
    let stream = null, timer = null, done = false;
    stopScan = () => { done = true; clearTimeout(timer); if (stream) stream.getTracks().forEach(t => t.stop()); box.remove(); stopScan = null; filming = false; };
    box.querySelector('button').onclick = () => stopScan && stopScan();
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: false, video: { facingMode: 'environment', width: { ideal: 1280 }, height: { ideal: 720 } } }); }
    catch (e) { msg.textContent = 'The camera is not available. Allow "Camera" for this app in the phone\'s settings.'; return; }
    if (done) return stream.getTracks().forEach(t => t.stop());
    filming = true;                                        // (hidden before this: Android is asking for the permission)
    video.srcObject = stream; await video.play().catch(() => {});
    const look = () => {
      if (done) return;
      if (video.videoWidth) {
        const k = Math.min(1, 800 / Math.max(video.videoWidth, video.videoHeight));
        cv.width = Math.round(video.videoWidth * k); cv.height = Math.round(video.videoHeight * k);
        cx.drawImage(video, 0, 0, cv.width, cv.height);
        const px = cx.getImageData(0, 0, cv.width, cv.height), q = jsQR(px.data, cv.width, cv.height, { inversionAttempts: 'dontInvert' });
        const t = q && q.data ? q.data.trim() : '';
        const got = t && ArtPay.read(t);
        if (got) { stopScan(); return put(got.value); }
        if (t) msg.textContent = 'This is not an ArtCoin address or payment request';
      }
      timer = setTimeout(look, 120);
    };
    look();
  }
  const fill = (id) => (t) => { const e = document.getElementById(id); e.value = t; e.dispatchEvent(new Event('input')); };
  const QR = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4M7.5 12h9"/></svg>';
  function scanButtons() {
    const btn = (cls, go) => { const b = document.createElement('button'); b.className = cls; b.innerHTML = QR; b.title = 'Scan a QR code'; b.setAttribute('aria-label', b.title); b.onclick = go; return b; };
    for (const id of ['x-to', 'tk-to', 'n-to']) {
      const e = document.getElementById(id), w = document.createElement('div'); w.className = 'with-scan';
      e.replaceWith(w); w.append(e, btn('scan-in', () => scan(fill(id))));
    }
    document.getElementById('h-menu').before(btn('icon scan-top', () => scan((t) => { show('send'); setTimeout(() => fill('x-to')(t), 60); })));
  }

  /* What a phone has and a browser popup has not: sharing, the fingerprint, a check that the phrase was written down. */
  const el = (html) => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstChild; };
  const id = (x) => document.getElementById(x);
  function phone() {
    if (sys && sys.share) {
      const share = (after, text) => { const b = el('<button class="btn ghost">Share</button>'); b.onclick = () => { const t = text(); if (t) sys.share(t); }; id(after).after(b); };
      share('q-copy', () => S && S.address);
      id('iv-uri').textContent = 'Copy code'; id('iv-link').textContent = 'Copy link';
      share('iv-link', () => ivReq && ArtPay.link(explorer(), ivReq));
    }
    // the settings of a browser have no place here
    const sites = id('st-sites'); sites.previousElementSibling.remove(); sites.nextElementSibling.remove(); sites.classList.add('hidden');
    id('st-err').before(el('<div><label>About</label><p class="muted small">ArtCoin Wallet ' + window.ART_APP.version + '. Open-source software with no promise of value. The keys are only on this phone: uninstalling the app or clearing its data deletes them, and only the recovery phrase brings them back.</p>' +
      '<p class="small"><a href="https://artcoin.network" target="_blank">Website</a> &nbsp; <a href="https://github.com/artoshin/artcore" target="_blank">Source code</a> &nbsp; <a href="https://artcoin.network/disclaimer" target="_blank">Important notice</a> &nbsp; <a href="https://artcoin.network/privacy-policy" target="_blank">Privacy</a></p></div>'));
    const strip = el('<div class="tnet hidden">Testnet: coins here have no value</div>');
    document.querySelector('#s-home .top').after(strip);
    const net = () => strip.classList.toggle('hidden', currentNetwork() !== 'testnet');
    new MutationObserver(net).observe(id('h-net'), { subtree: true, childList: true, characterData: true, attributes: true }); net();
    phraseCheck(); fingerprint();
  }

  /* "I wrote it down" is not enough where uninstalling deletes the keys: two of the words are asked. */
  function phraseCheck() {
    let sure = false;
    id('seedDone').addEventListener('click', (e) => {
      if (sure) { sure = false; return; }
      e.stopImmediatePropagation(); e.preventDefault();
      const words = [...document.querySelectorAll('#seedWords li')].map(x => x.textContent.trim()), r = crypto.getRandomValues(new Uint32Array(2));
      const a = r[0] % words.length, b = (a + 1 + r[1] % (words.length - 1)) % words.length, ask = [a, b].sort((x, y) => x - y);
      const box = el('<div class="sheet" id="quiz"><div class="sheet-card"><div class="sheet-head"><b>Check your paper</b></div><div class="stack" style="padding:14px 16px 18px">' +
        ask.map(n => '<label>Word ' + (n + 1) + '</label><input autocapitalize="none" autocomplete="off" autocorrect="off" spellcheck="false">').join('') +
        '<div class="err"></div><button class="btn primary">Confirm</button><button class="btn ghost">Show the words again</button></div></div></div>');
      const [ok, again] = box.querySelectorAll('button'), inp = box.querySelectorAll('input');
      again.onclick = () => box.remove();
      ok.onclick = () => {
        if (ask.some((n, i) => inp[i].value.trim().toLowerCase() !== words[n])) { box.querySelector('.err').textContent = 'These are not the right words. Look at your paper.'; return; }
        box.remove(); sure = true; id('seedDone').click();
      };
      id('app').append(box); inp[0].focus();
    }, true);
  }

  function fingerprint() {
    if (!sys || !sys.bioState || sys.bioState() === 'none') return;
    let waiting = null, asked = false;
    window.artBio = (pw, error) => { const w = waiting; waiting = null; if (w) w(pw, error); };
    const useIt = el('<button class="btn ghost hidden" id="u-bio">Use fingerprint</button>'); id('u-go').after(useIt);
    const read = () => {
      if (waiting) return;
      waiting = async (pw, error) => {
        useIt.classList.toggle('hidden', sys.bioState() !== 'on');
        if (pw === null) return err('u-err', error);
        if (on() !== 's-unlock') return;
        id('u-pass').value = pw; await doUnlock();
        if (on() === 's-unlock') { id('u-pass').value = ''; err('u-err', 'This wallet has another password than the fingerprint opens. Enter it.'); }
      };
      sys.bio('');
    };
    useIt.onclick = read;
    const look = () => {
      if (on() !== 's-unlock') { asked = false; return; }
      const is = sys.bioState() === 'on'; if (useIt.classList.contains('hidden') === is) useIt.classList.toggle('hidden', !is);
      if (is && !asked && !document.hidden) { asked = true; setTimeout(() => { if (on() === 's-unlock') read(); }, 250); }
    };
    new MutationObserver(look).observe(id('s-unlock'), { attributes: true, attributeFilter: ['class'] });
    document.addEventListener('visibilitychange', look); setTimeout(look, 300);

    const row = el('<div><label>Fingerprint unlock</label><input id="bio-pw" type="password" placeholder="Your wallet password" autocomplete="off"><div class="err" id="bio-err"></div><button class="btn ghost" id="bio-go"></button></div>');
    id('st-lock').after(row);
    const draw = () => { const is = sys.bioState() === 'on'; id('bio-pw').classList.toggle('hidden', is); id('bio-pw').value = ''; id('bio-go').textContent = is ? 'Turn off' : 'Turn on'; };
    id('bio-go').onclick = async () => {
      err('bio-err');
      if (sys.bioState() === 'on') { sys.bioOff(); return draw(); }
      const pw = id('bio-pw').value;
      try { await decryptSecret(pw, getWalletRec(S.address)); } catch (e) { return err('bio-err', 'Wrong password'); }
      waiting = (done, error) => { draw(); if (done === null) err('bio-err', error); else toastMsg('Fingerprint unlock is on'); };
      sys.bio(pw);
    };
    draw();
  }

  /* An artcoin: request opened from another app waits until a wallet is unlocked and no other step is open, then fills "Send". */
  setInterval(() => {
    if (document.hidden || !S || !info || stopScan || !window.ArtApp.link || ['', 's-unlock', 's-seed', 's-create', 's-import', 's-review'].includes(on())) return;
    const got = ArtPay.read(window.ArtApp.link());
    if (got) { show('send'); setTimeout(() => fill('x-to')(got.value), 60); }
  }, 400);

  /* The system back button: close a menu, go back one screen, or (false) let the app go to the background. */
  window.artBack = () => {
    if (stopScan) { stopScan(); return true; }
    const quiz = id('quiz'); if (quiz) { quiz.remove(); return true; }
    const m = document.querySelector('.menu:not(.hidden)');
    if (m) { m.classList.add('hidden'); return true; }
    const s = on();
    if (['s-home', 's-welcome', 's-unlock', ''].includes(s)) return false;
    if (s === 's-seed') return true;                       // the phrase must be confirmed first
    back(); return true;
  };
})();
