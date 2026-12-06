#!/bin/sh
# Assemble the deployable explorer site into public/ from the repo: explorer, live explorer, wallet, network dashboard.
set -e
cd "$(dirname "$0")"
rm -rf public && mkdir -p public/api
cp ../../explorer_static/index.html ../../explorer_static/favicon.ico ../../explorer_static/logo.png ../../explorer_static/logo.svg public/
cp ../../explorer_static/artcoin-explorer-live.html public/live.html
cp ../../wallet/artcoin-wallet.html public/wallet.html
cp api/proxy.js public/api/ && cp vercel.json public/
python3 - <<'PY'
s = open("network.src.html", encoding="utf-8").read()
s = s.replace("__MASK__", open("landmask.json").read()).replace("__CENT__", open("centroids.json").read())
s = s.replace("x.active || x.status === 'active'", "x.is_active")
open("public/network.html", "w", encoding="utf-8").write(s)
PY
echo "built: $(pwd)/public  (deploy this folder to Vercel; set ARTCOIN_NODE to change the node)"
