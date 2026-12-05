#!/bin/sh
# Rebuilds the two libraries inlined in wallet/artcoin-wallet.html (no CDN is used).
# elliptic 6.6.1 and crypto-js 4.2.0 are exact-pinned; the bundles are produced with esbuild.
set -e
mkdir -p /tmp/wbuild && cd /tmp/wbuild && npm init -y >/dev/null
npm i --no-audit --no-fund elliptic@6.6.1 crypto-js@4.2.0 esbuild@0.24.0
echo "window.elliptic = require('elliptic');" > e1.js
cat > e2.js <<'ENDOFJS'
window.CryptoJS = { SHA256: require('crypto-js/sha256'), RIPEMD160: require('crypto-js/ripemd160'),
  enc: { Hex: require('crypto-js/enc-hex'), Utf8: require('crypto-js/enc-utf8') } };
ENDOFJS
npx esbuild e1.js --bundle --minify --platform=browser --format=iife --target=es2019 --outfile=elliptic.bundle.js
npx esbuild e2.js --bundle --minify --platform=browser --format=iife --target=es2019 --outfile=cryptojs.bundle.js
sha256sum elliptic.bundle.js cryptojs.bundle.js
