# ArtCoin Wallet for Android

The browser wallet packed as an app: one WebView that shows the wallet's own files from inside the APK. No code is loaded from
the network. It asks for internet access (to talk to an ArtCoin node over HTTPS) and, when a QR code is scanned, the camera; the
pictures are read inside the page (`vendor/jsqr.js`, jsQR 1.4.0, Apache-2.0) and never stored or sent.

* **Keys** are created on the phone and kept encrypted with the wallet password (AES-256-GCM, PBKDF2 600,000 rounds) in the app's
  private storage. They are excluded from Android backups. **Uninstalling the app or clearing its data deletes the wallets in
  it:** write the recovery phrase down first.
* No screenshots or recent-apps preview while a recovery phrase or private key is on the screen.
* `artcoin:` payment requests tapped in another app open the wallet with the Send form filled; nothing is sent without the review.
* **Fingerprint unlock** (Android 9 or newer, off until it is turned on in Settings): the wallet password is kept encrypted with a
  Keystore key that works only after an accepted fingerprint. A newly added fingerprint cancels it; the password always works.
* A new recovery phrase is checked: the app asks for two of its words.
* Links open in the phone's browser; the app itself shows nothing but the wallet.
* Android 8.0 or newer.

`new_key.sh DIR` makes the signing key, once; keep it for ever, offline, and never in the repository. `build.sh` builds the APK (see its header). The default is "ArtCoin Wallet", with the mainnet and the testnet;
`PROFILE=testnet` gives "ArtCoin Testnet", a separate app that only knows the testnet. `test_android_app_e2e.py` runs the packed page with a phone-sized browser
against a local node; the native part is tested by hand on a phone.
