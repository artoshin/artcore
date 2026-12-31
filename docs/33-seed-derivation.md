# From the seed phrase to the keys

ArtCoin wallets use the same standards as Bitcoin and Ethereum wallets: BIP39 for the words, BIP32 for the key tree and
BIP44 for the path. Only wallets are concerned: no consensus rule, address format or transaction depends on this.

## The rule

| Step | Value |
|---|---|
| Words | BIP39 English, 12 (128 bits) or 24 (256 bits), with the BIP39 checksum |
| Seed | PBKDF2-HMAC-SHA512(words, "mnemonic", 2048 rounds), 64 bytes. No passphrase ("25th word") yet |
| Spend key of account *n* | BIP32, `m/44'/4280916'/n'/0/0` (secp256k1) |
| Rescue secret of account *n* | the BIP32 private key at `m/8554'/4280916'/n'` (32 bytes) |
| Rescue key | [29-address-v1.md](29-address-v1.md) section 3, with the rescue secret in the place of the entropy |

* `4280916` is `0x415254`, "ART" in ASCII. It was unused in the SLIP-0044 list when it was chosen (December 2026) and still
  has to be registered there. Mainnet and testnet use the same number: transactions carry the chain id, so one network's
  cannot be replayed on the other.
* `8554` stands for RFC 8554, the standard of the rescue key's signatures. The rescue secret has its own hardened branch,
  beside and not below the spend key's: neither a spend key nor an account's extended public key leads to it.
* Test vectors, computed with an independent library: [seed_derivation_vectors.json](seed_derivation_vectors.json).

Code: `artcoin/wallet/hd.py` (reference), `artcoin/miner/standalone.py`, `wallet/artcoin-wallet.html` (also the browser
extension) and `apps/sdk/src/crypto.js`. All four are tested against the vectors.

## Phrases made earlier ("v2")

Until release 73 (wallet 0.7) the spend key was `SHA-256(entropy || "ARTCOIN-V2-SEED")`, and
`SHA-256(entropy || "ARTCOIN-V2-ACCT" || u32(n))` for account *n* >= 1; the rescue key came from the entropy itself. **The same
words give a different address in each scheme.** Nothing is lost: both stay supported.

* Wallets already stored in a browser, and wallet files, keep working unchanged. New wallet files carry
  `"derivation": "bip44"`; a file without the field is "v2".
* **Importing a phrase in the wallet:** it asks the node which of the two addresses was ever used and opens that one; both, when
  both were. Without an answer it does not guess: choose the version under "Phrase made by".
* Command-line miner: `--restore --seed-type v2`.
* Python: `Wallet.from_seed_phrase(label, phrase, scheme="v2")`. SDK: `Wallet.fromMnemonic(phrase, 0, { scheme: 'v2' })`.
