# ArtCoin web wallet

`artcoin-wallet.html` is the whole wallet in one file. Open it in a browser, or let a node serve it at `/wallet`.

- Keys are created in the browser and encrypted with your password (AES-GCM, PBKDF2 600,000 rounds).
- Transactions are signed locally; only signed transactions are sent to the node.
- Send and receive ART and ArtNFTs, stake with validators, claim rewards, governance votes, native assets, shield pool
  and private staking, backups, 12/24-word recovery phrases, several accounts.

Settings → Node URL chooses the node. Served over HTTPS it uses its own origin; opened as a file it uses
`http://localhost:5001`. The browser extension in `apps/wallet-extension/` is built from this file.
