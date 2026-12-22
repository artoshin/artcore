/* Loaded before the wallet in the Android app: which nodes it uses, and the few things a WebView does through the system
   (clipboard, links, the back button, no screenshots of a recovery phrase). `ArtApp` is MainActivity's bridge. */
'use strict';
window.ART_APP = { nodes: { testnet: 'https://seed1.artcoin.network', mainnet: 'https://node1.artcoin.network' }, testnetOnly: true };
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
    scanButtons();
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

  /* An artcoin: request opened from another app waits until a wallet is unlocked and no other step is open, then fills "Send". */
  setInterval(() => {
    if (document.hidden || !S || !info || stopScan || !window.ArtApp.link || ['', 's-unlock', 's-seed', 's-create', 's-import', 's-review'].includes(on())) return;
    const got = ArtPay.read(window.ArtApp.link());
    if (got) { show('send'); setTimeout(() => fill('x-to')(got.value), 60); }
  }, 400);

  /* The system back button: close a menu, go back one screen, or (false) let the app go to the background. */
  window.artBack = () => {
    if (stopScan) { stopScan(); return true; }
    const m = document.querySelector('.menu:not(.hidden)');
    if (m) { m.classList.add('hidden'); return true; }
    const s = on();
    if (['s-home', 's-welcome', 's-unlock', ''].includes(s)) return false;
    if (s === 's-seed') return true;                       // the phrase must be confirmed first
    back(); return true;
  };
})();
