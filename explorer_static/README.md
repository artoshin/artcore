# ArtCoin block explorer

Static pages that read any node's REST API: `index.html` (explorer: blocks, transactions, addresses, NFTs, validators,
tokens, collections, market, exchange) and `artcoin-explorer-live.html` (a live view that can point at any node with
`?api=https://...`). A node serves them at `/`. To host them on their own, see `apps/explorer-web/`.
