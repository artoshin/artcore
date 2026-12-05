#!/usr/bin/env bash
# (M5) sign the release files so nodes can verify them before installing (deploy/update.sh refuses unsigned zips).
#
#   one-time:  minisign -G -p release.pub -s ~/.minisign/artcoin.key     (keep the SECRET key OFFLINE, back it up twice;
#              publish release.pub on the website + GitHub and ship it as deploy/release.pub)
#   per release:
#              python3 tools/build_packages.py --out dist
#              tools/sign_release.sh dist ~/.minisign/artcoin.key
#
# Writes <file>.minisig next to every zip and SHA256SUMS.minisig. Users verify with:
#   minisign -Vm artcoin-node-<ver>.zip -p release.pub
set -euo pipefail
DIR="${1:?usage: sign_release.sh <dist dir> <secret key file>}"
KEY="${2:?usage: sign_release.sh <dist dir> <secret key file>}"
command -v minisign >/dev/null || { echo "minisign is required" >&2; exit 1; }
cd "$DIR"
[ -f SHA256SUMS ] || { echo "no SHA256SUMS in $DIR (run tools/build_packages.py first)" >&2; exit 1; }
sha256sum -c SHA256SUMS
for f in *.zip SHA256SUMS; do
    minisign -Sm "$f" -s "$KEY" -t "ArtCoin release $(cat ../VERSION 2>/dev/null || echo '?') $f"
    echo "signed $f"
done
