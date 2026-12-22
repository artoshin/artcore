#!/usr/bin/env bash
# Build the Android wallet:   KEYSTORE=key.p12 KEYPASS_FILE=pass.txt apps/android/build.sh OUT.apk
#   PROFILE=release (default)  "ArtCoin Wallet", package network.artcoin.wallet: mainnet and testnet
#   PROFILE=testnet            "ArtCoin Testnet", package network.artcoin.wallet.testnet: testnet only, installs beside it
# Needs a JDK, aapt, dx (dalvik-exchange) or d8, zipalign and apksigner. On Ubuntu:
#   apt install default-jdk-headless aapt apksigner zipalign dalvik-exchange libandroid-23-java
# Keep the signing key for ever and only on your own machine: Android installs an update only when it is signed with the same
# key, and without it every user has to uninstall the app, which deletes the wallets in it.
set -euo pipefail
OUT=$(realpath -m "${1:?usage: KEYSTORE=... KEYPASS_FILE=... build.sh OUT.apk}")
: "${KEYSTORE:?the signing key (PKCS12)}" "${KEYPASS_FILE:?the file with its password}"
KEYSTORE=$(realpath "$KEYSTORE"); KEYPASS_FILE=$(realpath "$KEYPASS_FILE")
PROFILE=${PROFILE:-release}
cd "$(dirname "$0")"
JAR=${ANDROID_JAR:-/usr/lib/android-sdk/platforms/android-23/android.jar}
VERSION=$(python3 -c 'import json;print(json.load(open("../wallet-extension/static/manifest.json"))["version"])')
CODE=$(python3 -c 'import sys;a,b,c=map(int,sys.argv[1].split("."));print(a*10000+b*100+c)' "$VERSION")
case "$PROFILE" in
  testnet) PKG=network.artcoin.wallet.testnet; NAME="ArtCoin Testnet"; NAMEV="$VERSION-testnet" ;;
  release) PKG=network.artcoin.wallet; NAME="ArtCoin Wallet"; NAMEV="$VERSION" ;;
  *) echo "PROFILE must be release or testnet" >&2; exit 1 ;;
esac
(cd ../wallet-extension && sh make.sh >/dev/null)
B=build; rm -rf $B; mkdir -p $B/assets/web $B/classes $B/res/values $B/res/mipmap-xxxhdpi $B/res/mipmap-anydpi-v26 $B/res/drawable-xxxhdpi
cp -r ../wallet-extension/dist-web/w $B/assets/web/w
cp vendor/jsqr.js $B/assets/web/w/jsqr.js
python3 pack_web.py ../wallet-extension/dist-web/wallet.html app.js "$PROFILE" $B/assets/web
python3 icons.py ../../artcoin/assets/logo.png $B/res
cat > $B/res/values/values.xml <<XML
<?xml version="1.0" encoding="utf-8"?>
<resources>
    <string name="app_name">$NAME</string>
    <color name="icon_bg">#FFB400</color>
    <style name="App" parent="android:Theme.Material.Light.NoActionBar"><item name="android:windowBackground">@android:color/white</item></style>
</resources>
XML
cat > $B/res/mipmap-anydpi-v26/ic_launcher.xml <<'XML'
<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
    <background android:drawable="@color/icon_bg" />
    <foreground android:drawable="@drawable/icon_fg" />
</adaptive-icon>
XML
aapt package -f -M AndroidManifest.xml -S $B/res -A $B/assets -I "$JAR" -F $B/unsigned.apk -0 arsc --rename-manifest-package "$PKG" \
  --min-sdk-version 26 --target-sdk-version 34 --version-code "$CODE" --version-name "$NAMEV"
mkdir -p $B/stubs
javac -nowarn -Xlint:-options -source 8 -target 8 -bootclasspath "$JAR" -d $B/stubs $(find stubs -name '*.java') 2>&1 | grep -v "^Note\|^Picked up" || true
javac -nowarn -Xlint:-options -source 8 -target 8 -bootclasspath "$JAR" -classpath $B/stubs -d $B/classes $(find src -name '*.java') 2>&1 | grep -v "^Note\|^Picked up" || true
[ -f $B/classes/network/artcoin/wallet/MainActivity.class ] && [ -f $B/classes/network/artcoin/wallet/Fingerprint.class ] || { echo "javac failed" >&2; exit 1; }
if command -v d8 >/dev/null; then d8 --min-api 26 --lib "$JAR" --output $B $(find $B/classes -name '*.class')
else dalvik-exchange --dex --min-sdk-version=26 --output=$B/classes.dex $B/classes; fi
(cd $B && aapt add unsigned.apk classes.dex >/dev/null)
zipalign -f -p 4 $B/unsigned.apk $B/aligned.apk
apksigner sign --ks "$KEYSTORE" --ks-type PKCS12 --ks-pass "file:$KEYPASS_FILE" --v1-signing-enabled false --v2-signing-enabled true \
  --v3-signing-enabled true --out "$OUT" $B/aligned.apk
apksigner verify --min-sdk-version 26 --print-certs "$OUT" | grep "SHA-256"
echo "$OUT  $PKG $NAMEV ($CODE)"
