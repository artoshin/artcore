# 29 — Address v1: 256-bit ART1 addresses with a rescue key

Status: current, part of v1.01 (`ADDRESS_VERSION` = 1). Implemented in Python (`artcoin/core/security.py`,
`artcoin/core/rescue.py`), Rust (`artcoin-crypto::address`, `artcoin-crypto::rescue`), the web wallet and the browser
extension. The shared vectors are in `docs/consensus_vectors.json` (`address_cases`, `rescue_cases`).

## 1. Why

An address now commits to two public keys:

* the **ECDSA / secp256k1 key** that signs transactions today;
* the public key of a **rescue key**, a hash-based one-time signature (LM-OTS, RFC 8554) that uses SHA-256 only.

If ECDSA is ever broken, for example by a quantum computer running Shor's algorithm, a later fork can switch ECDSA spending
off and let the owner of each address move its whole balance once with the rescue key. A quantum computer gives no useful
attack on that signature. Because the commitment is inside every address from the first block, no one has to move coins to a
new address type before the fork, and coins in addresses whose owner is not paying attention stay rescuable.

The address hash is also widened from 128 to 256 bits (full SHA-256), so a second-preimage search against a given address
costs about 2^128 Grover iterations instead of about 2^64.

## 2. Format

```
spend_key  = ecdsa_pk (64 bytes, X || Y)  ||  rescue_commitment (32 bytes)          96 bytes
hash       = SHA-256("artcoin-addr-v1" || spend_key)                                 32 bytes
checksum   = SHA-256(SHA-256(hash))[:4]
address    = "ART1" || hex(hash) || hex(checksum)                                     76 characters, lowercase hex
```

* The transaction field `public_key` carries the whole 96-byte spend key (192 hex). Consensus checks that it hashes to
  `sender` and verifies the ECDSA signature with its first 64 bytes. The rescue commitment is not otherwise used yet.
* `is_valid_address` accepts exactly `ART1[0-9a-f]{72}` with a correct checksum. The earlier 48-character form is invalid.
* `ART2` stays reserved for a future signature scheme (docs/25-post-quantum.md §3.1).

## 3. The rescue key

Parameters are frozen:

| Item | Value |
|---|---|
| LM-OTS type | `LMOTS_SHA256_N32_W4` (typecode 3): n = 32, w = 4, p = 67, ls = 4 |
| master | SHA-256(entropy ‖ "ARTCOIN-V2-RESCUE" ‖ u32(account)); entropy = the rescue secret of [33-seed-derivation.md](33-seed-derivation.md), 32 bytes (phrases made before release 74: the BIP39 entropy of the phrase) |
| I | SHA-256(master ‖ "I")[:16] |
| SEED | SHA-256(master ‖ "SEED") |
| q | 0 |
| public key | u32(3) ‖ I ‖ u32(q) ‖ K, 56 bytes (RFC 8554 §4.3) |
| commitment | SHA-256(public key), 32 bytes |
| signature | 2180 bytes |
| randomizer C | SHA-256(master ‖ "C" ‖ message): the same message always gives the same signature (release77 review) |

* The rescue key comes from the seed phrase along its own branch. It cannot be computed from the ECDSA private key, so a
  stolen private key does not also give the rescue key. The seed phrase alone restores both.
* Each account of a seed (`cli.py rotate`, `Wallet.derive_account(n)`) has its own rescue key (`account` = n).
* It is a **one-time** key: signing two different messages with it reveals enough to forge. With a random C, signing the
  SAME message twice (a restored wallet, a retry after a timeout) revealed two different sets of chain values, which is just
  as bad; C is therefore derived from the key and the message, and every implementation that signs must derive it the same way. The fork that enables rescue
  spending must therefore allow exactly one rescue transaction per address, moving the full balance.
* The implementation was checked in both directions against an independent RFC 8554 implementation (pyhsslms).

## 4. Keys without a seed

A wallet restored from a bare private key, and every stealth one-time key, uses the commitment `NO_RESCUE` (32 zero bytes).
Such an address works normally today but can never be rescued. To keep a seed wallet's real address when importing only the
private key, give its rescue commitment too (the last 64 hex characters of `public_key_hex` in the wallet file):

* Python: `Wallet.from_private_key(label, priv, rescue_commitment_hex=...)`;
* web wallet and browser extension: the 128-character key shown by "Show private key" (private key followed by the rescue
  commitment), or, in the web wallet, the optional "Rescue commitment" field next to a 64-character key.
A 64-character key alone gets a warning first, because it restores a different address.

Importing from the seed phrase or the wallet file restores everything without this step.

## 5. What consensus checks today, and later

Today: only the binding `address == SHA-256("artcoin-addr-v1" || spend_key)` and the ECDSA signature. A rescue signature is
not a valid transaction. Enabling it needs a hard fork with a fixed activation height that defines the rescue transaction
(message format, one per address, ECDSA switched off for the address afterwards). `rescue.sign` / `rescue.verify` (Python)
and `artcoin-crypto::rescue::verify` (Rust) are the shared reference for that fork.

## 6. Compatibility

* Every address, wallet file and golden vector from before address v1 is invalid. Testnets made with the earlier format must
  be restarted. The mainnet genesis and both chain ids are unchanged (the genesis block pays no address).
* `ADDRESS_VERSION` is part of the consensus parameter hash, so a node on the earlier format is refused at the P2P handshake
  instead of forking, and the Rust node refuses a parameter file for another format.
* Wallets refuse to open a stored record whose public key is not 96 bytes, with the message "earlier ArtCoin address
  format": import it again from the seed phrase.
* A Bitcoin comparison: a Taproot (P2TR) output also holds 32 bytes, but that is the public key itself; ArtCoin holds a hash
  of two public keys, so the ECDSA key stays hidden until the first spend and the rescue key until it is used.

## The DEAD address

```
ART1dead00000000000000000000000000000000000000000000000000000000ad569634dead
```

A valid address that nobody can spend from. ART, NFTs and tokens can be sent to it like to any address; they are then
locked for ever, and the explorer shows them on its page. Unlike a burn (recipient `"0" * 64`), which removes ART from
the supply, what is sent to the DEAD address stays counted in the supply.

**How it was made (anyone can recompute it, `security.dead_address()`):** payload = `"dead"` + zeros + `hex(n)`, 64 hex
digits, for the smallest `n >= 1` whose checksum (double-SHA-256 of the payload, first 4 bytes) ends in `dead`; the
address is `"ART1" + payload + checksum`, and `n = 44374`. A real address's payload is
`SHA-256("artcoin-addr-v1" || spend key)`; a key for this hand-picked payload would be a SHA-256 preimage, so no key
exists that anyone, the project included, could hold.

The explorer labels it "DEAD address", the node answers `"dead_address": true` on `/address/<it>`, and the wallet warns
before anything is sent to it.
