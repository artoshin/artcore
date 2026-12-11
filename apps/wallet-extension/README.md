# ArtCoin Wallet — Chrome extension

`./make.sh` builds the unpacked extension into `dist/` from the web wallet in `wallet/artcoin-wallet.html`:

- `popup/` — the toolbar popup (create / import, balance, activity, NFTs, send, receive).
- `build.py` — converts the web wallet into an MV3 page (`wallet.html`, the "full wallet" opened from the menu): inline
  scripts become files and inline handlers become a generated handler table, because MV3 forbids both.
- `core_extract.py` — cuts the wallet's key, address, signing and encrypted-store code out unchanged into `core.js`,
  so the popup and the full wallet share one storage format.
- `static/` — manifest, icons, and wallet connect (docs/developers/wallet-connect.md):
  `inpage.js` (`window.artcoin`, page world), `content.js` (bridge, isolated world), `background.js` (service worker:
  connected sites, opens approvals), `approve.html` / `approve.js` (the approval window, the only place a dApp request
  is signed).

Load it: chrome://extensions → Developer mode → Load unpacked → `dist/`.
