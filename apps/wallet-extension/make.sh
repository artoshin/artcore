#!/bin/sh
# Build the unpacked Chrome extension into dist/ from the web wallet (../../wallet/artcoin-wallet.html).
set -e
cd "$(dirname "$0")"
SRC="${1:-../../wallet/artcoin-wallet.html}"
rm -rf dist dist-web && python3 build.py "$SRC" dist && cp -r static/* dist/
python3 core_extract.py dist/js/s5.js dist/core.js
cp popup/popup.html popup/popup.css popup/popup.js popup/payuri.js dist/
echo "built: $(pwd)/dist  (chrome://extensions -> Developer mode -> Load unpacked)"
python3 build_web.py dist dist-web
