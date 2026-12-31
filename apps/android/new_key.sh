#!/usr/bin/env bash
# Make the signing key of the Android app, once:   apps/android/new_key.sh DIR   -> DIR/artcoin-android.p12 and DIR/artcoin-android.pass
# Android installs an update only when it is signed with the same key. Copy both files to two offline places. If they are lost, no
# update can ever be installed over the app; if they leak, someone else can sign one.
set -euo pipefail
umask 077
D=${1:?usage: new_key.sh DIR}; K="$D/artcoin-android.p12"; P="$D/artcoin-android.pass"
mkdir -p "$D"; chmod 700 "$D"
if [ -e "$K" ] || [ -e "$P" ]; then echo "$D already holds a key: nothing changed" >&2; exit 1; fi
od -An -N24 -tx1 /dev/urandom | tr -d ' \n' > "$P"
keytool -genkeypair -keystore "$K" -storetype PKCS12 -storepass:file "$P" -alias artcoin -keyalg RSA -keysize 4096 -validity 36500 -dname "CN=ArtCoin Wallet" 2>&1 | grep -v "^Picked up" || true
[ -s "$K" ] || { rm -f "$P"; echo "keytool failed" >&2; exit 1; }
keytool -list -v -keystore "$K" -storepass:file "$P" 2>/dev/null | grep "SHA256:"
echo "Made $K and $P. Back both up now."
