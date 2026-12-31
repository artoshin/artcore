# ArtCoin Wallet — Chrome extension

`./make.sh` builds the unpacked extension into `dist/` from the web wallet in `wallet/artcoin-wallet.html`:

- `popup/` — the wallet app: the toolbar popup, and the same app as a web page (`build_web.py`, below). Create / import,
  balance, tokens, activity (pending, Instant-locked and final transactions, a page at a time), NFTs, send (address book,
  recent recipients, a warning for look-alike addresses), receive, payment requests, staking.
- `build_web.py` — the web version of the app (`dist-web/`: `wallet.html` + `w/`), served by the explorer at `/wallet`;
  the full wallet is at `/wallet-full` there.
- `build.py` — converts the web wallet into an MV3 page (`wallet.html`, the "full wallet" opened from the menu): inline
  scripts become files and inline handlers become a generated handler table, because MV3 forbids both.
- `core_extract.py` — cuts the wallet's key, address, signing and encrypted-store code out unchanged into `core.js`,
  so the popup and the full wallet share one storage format.
- `static/` — manifest, icons, and wallet connect (docs/developers/wallet-connect.md):
  `inpage.js` (`window.artcoin`, page world), `content.js` (bridge, isolated world), `background.js` (service worker:
  connected sites, opens approvals), `approve.html` / `approve.js` (the approval window, the only place a dApp request
  is signed).

Load it: chrome://extensions → Developer mode → Load unpacked → `dist/`.

Unlocking: one password opens every wallet in the browser that uses it, so switching between them asks for nothing; a
wallet with another password asks for it once per session. A wallet added while one is open takes the open wallet's
password. The session is kept in `chrome.storage.session` (memory only) in the extension and in `sessionStorage` (this tab
only) on the web page, and locks after the time set in Settings (15 minutes by default).

Refreshing: the app asks the node's `/chainlock` (a few bytes) every 4 seconds and reloads the address only when a new
block arrives, while one of its transactions is pending, or once a minute; nothing is polled while the popup or tab is
hidden.
