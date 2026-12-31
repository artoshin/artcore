// Hashing, keys and addresses. Byte-for-byte the same rules as the node (artcoin/core/security.py,
// artcoin/core/rescue.py, artcoin/wallet/wallet.py) and the wallets.
import { secp256k1 } from '@noble/curves/secp256k1';
import { sha256 } from '@noble/hashes/sha256';
import { sha512 } from '@noble/hashes/sha512';
import { hmac } from '@noble/hashes/hmac';
import { pbkdf2 } from '@noble/hashes/pbkdf2';
import { bytesToHex, hexToBytes, utf8ToBytes, concatBytes, randomBytes } from '@noble/hashes/utils';
import { WORDS } from './wordlist.js';

export { bytesToHex, hexToBytes, utf8ToBytes };

const HEX = /^[0-9a-f]*$/;
export const sha256Hex = (hex) => bytesToHex(sha256(hexToBytes(hex)));
export const sha256Utf8 = (str) => bytesToHex(sha256(utf8ToBytes(str)));
const utf8Hex = (s) => bytesToHex(utf8ToBytes(s));
const u32Hex = (n) => (n >>> 0).toString(16).padStart(8, '0');

function needHex(v, len, what) {
  if (typeof v !== 'string') throw new TypeError(`${what} must be a hex string`);
  v = v.toLowerCase().replace(/^0x/, '');
  if (!HEX.test(v) || (len && v.length !== len)) throw new Error(`${what} must be ${len / 2} bytes of hex`);
  return v;
}

/** 32 zero bytes: the rescue commitment of a key that was imported without its seed phrase. */
export const NO_RESCUE = '0'.repeat(64);

/** SHA-256 of the LM-OTS (RFC 8554, SHA256_N32_W4) public key of the seed's rescue key (core.rescue.commitment). */
export function rescueCommitment(entropyHex, account = 0) {
  entropyHex = needEntropy(entropyHex);
  const m = sha256Hex(entropyHex + utf8Hex('ARTCOIN-V2-RESCUE') + u32Hex(account));
  const I = sha256Hex(m + utf8Hex('I')).slice(0, 32), q = u32Hex(0), sd = sha256Hex(m + utf8Hex('SEED'));
  let ys = '';
  for (let i = 0; i < 67; i++) {
    const iu = i.toString(16).padStart(4, '0');
    let t = sha256Hex(I + q + iu + 'ff' + sd);
    for (let j = 0; j < 15; j++) t = sha256Hex(I + q + iu + j.toString(16).padStart(2, '0') + t);
    ys += t;
  }
  return sha256Hex(u32Hex(3) + I + q + sha256Hex(I + q + '8080' + ys));
}

/** "ART1" + SHA-256("artcoin-addr-v1" || spend key) + first 4 bytes of double SHA-256 of that hash. */
export function deriveAddress(spendKeyHex) {
  spendKeyHex = needHex(spendKeyHex, 192, 'spend key');
  const h = sha256Hex(utf8Hex('artcoin-addr-v1') + spendKeyHex);
  return 'ART1' + h + sha256Hex(sha256Hex(h)).slice(0, 8);
}

/** True only for ART1 + 64 hex + the right 8-hex checksum (the node's own rule: a typo would burn coins). */
export function isValidAddress(a) {
  if (typeof a !== 'string' || !/^ART1[0-9a-f]{72}$/.test(a)) return false;
  return sha256Hex(sha256Hex(a.slice(4, 68))).slice(0, 8) === a.slice(68);
}

/** Uncompressed public key without the 04 prefix (64 bytes, X||Y). */
export function publicKeyFromPrivate(privHex) {
  privHex = needHex(privHex, 64, 'private key');
  return bytesToHex(secp256k1.getPublicKey(privHex, false)).slice(2);
}

/** Low-S ECDSA over sha256(utf8(text)), returned as r||s (128 hex). The node signs transaction hashes this way. */
export function signText(privHex, text) {
  privHex = needHex(privHex, 64, 'private key');
  return secp256k1.sign(sha256(utf8ToBytes(text)), privHex, { lowS: true }).toCompactHex();
}

/** Verify a r||s signature made by signText against a 64-byte public key (or a 96-byte spend key). */
export function verifyText(publicKeyHex, text, signatureHex) {
  try {
    const pub = needHex(publicKeyHex, 0, 'public key').slice(0, 128);
    const sig = secp256k1.Signature.fromCompact(needHex(signatureHex, 128, 'signature'));
    if (sig.hasHighS()) return false;
    return secp256k1.verify(sig, sha256(utf8ToBytes(text)), '04' + pub);
  } catch (e) {
    return false;
  }
}

/**
 * The node's signature rule for transactions (artcoin/core/security.py verify_signature): a signature whose first byte
 * is 0x30 is read as DER, anything else as raw r||s (64 bytes, low S). So a DER signature is accepted, and a raw one
 * that happens to start with 0x30 is refused (signTransaction never makes one). docs/TX_HASH_SPEC.md.
 */
export function verifyNodeSignature(publicKeyHex, text, signatureHex) {
  try {
    const sigHex = needHex(signatureHex, 0, 'signature');
    if (!sigHex.startsWith('30')) return verifyText(publicKeyHex, text, sigHex);
    const pub = needHex(publicKeyHex, 0, 'public key').slice(0, 128);
    if (pub.length !== 128) return false;
    const sig = secp256k1.Signature.fromDER(sigHex);
    if (sig.hasHighS()) return false;                       // libsecp256k1 (the node) refuses high S too
    return secp256k1.verify(sig, sha256(utf8ToBytes(text)), '04' + pub);
  } catch (e) {
    return false;
  }
}

// ---- BIP39 seed phrases ----
/** Seed entropy is 16 bytes (12 words) or 32 bytes (24 words), as in artcoin/core/rescue.py: anything else (an empty
 * string, a typo) would give a key anyone can work out. */
function needEntropy(v) {
  v = needHex(v, 0, 'entropy');
  if (v.length !== 32 && v.length !== 64) throw new Error('Seed entropy must be 16 bytes (12 words) or 32 bytes (24 words)');
  return v;
}

export function entropyToMnemonic(entropyHex) {
  entropyHex = needEntropy(entropyHex);
  const ent = hexToBytes(entropyHex);
  const csBits = ent.length / 4;
  const cs = parseInt(sha256Hex(entropyHex).slice(0, csBits / 4), 16);
  const bits = Array.from(ent).map((b) => b.toString(2).padStart(8, '0')).join('') + cs.toString(2).padStart(csBits, '0');
  const out = [];
  for (let i = 0; i < bits.length; i += 11) out.push(WORDS[parseInt(bits.slice(i, i + 11), 2)]);
  return out.join(' ');
}

export function mnemonicToEntropy(phrase) {
  const w = String(phrase).trim().toLowerCase().split(/\s+/);
  if (w.length !== 12 && w.length !== 24) throw new Error('The seed phrase must have exactly 12 or 24 words');
  const entBits = w.length === 12 ? 128 : 256, csBits = entBits / 32;
  let bits = '';
  for (const x of w) {
    const i = WORDS.indexOf(x);
    if (i < 0) throw new Error('Unknown word: ' + x);
    bits += i.toString(2).padStart(11, '0');
  }
  const entHex = bytesToHex(Uint8Array.from(bits.slice(0, entBits).match(/.{8}/g).map((b) => parseInt(b, 2))));
  if (parseInt(bits.slice(entBits), 2) !== parseInt(sha256Hex(entHex).slice(0, csBits / 4), 16)) {
    throw new Error('Seed phrase checksum is wrong (a word is mistyped or out of order)');
  }
  return entHex;
}

export function generateMnemonic(words = 12) {
  if (words !== 12 && words !== 24) throw new Error('words must be 12 or 24');
  return entropyToMnemonic(bytesToHex(randomBytes(words === 12 ? 16 : 32)));
}

// ---- keys from a phrase: BIP39 -> BIP32 -> BIP44 (same rules as artcoin/wallet/hd.py, docs/33-seed-derivation.md) ----
export const COIN_TYPE = 4280916;                   // 0x415254, "ART" in ASCII
const HARDENED = 0x80000000, RESCUE_PURPOSE = 8554, N = secp256k1.CURVE.n;

function hdStep(i, parent) {
  const il = BigInt('0x' + bytesToHex(i.slice(0, 32))), k = (il + parent) % N;
  if (il >= N || k === 0n) throw new Error('This seed phrase gives an invalid key at this path: use another one');
  return [hexToBytes(k.toString(16).padStart(64, '0')), i.slice(32)];
}

/** The BIP32 private key (hex) at `path`, an array of child numbers (add 0x80000000 for hardened ones). */
export function deriveKey(seed, path) {
  let [key, chain] = hdStep(hmac(sha512, utf8ToBytes('Bitcoin seed'), seed), 0n);
  for (const n of path) {
    const head = n >= HARDENED ? concatBytes(Uint8Array.of(0), key) : secp256k1.getPublicKey(key, true);
    [key, chain] = hdStep(hmac(sha512, chain, concatBytes(head, hexToBytes(u32Hex(n)))), BigInt('0x' + bytesToHex(key)));
  }
  return bytesToHex(key);
}

/** { privateKey, rescue } of an account: m/44'/4280916'/account'/0/0 and m/8554'/4280916'/account'. */
export function keysFromMnemonic(phrase, account = 0) {
  if (!Number.isInteger(account) || account < 0 || account >= HARDENED) throw new Error('account must be 0..2^31-1');
  mnemonicToEntropy(phrase);                         // refuses a mistyped phrase
  const words = String(phrase).trim().toLowerCase().split(/\s+/).join(' ');
  const seed = pbkdf2(sha512, utf8ToBytes(words), utf8ToBytes('mnemonic'), { c: 2048, dkLen: 64 });
  return {
    privateKey: deriveKey(seed, [44 + HARDENED, COIN_TYPE + HARDENED, account + HARDENED, 0, 0]),
    rescue: rescueCommitment(deriveKey(seed, [RESCUE_PURPOSE + HARDENED, COIN_TYPE + HARDENED, account + HARDENED]), account),
  };
}

/** The derivation of phrases made before BIP44 ("v2"). Account 0: sha256(entropy || "ARTCOIN-V2-SEED"). Account i >= 1: sha256(entropy || "ARTCOIN-V2-ACCT" || u32be(i)). */
export function privateKeyFromEntropy(entropyHex, account = 0) {
  entropyHex = needEntropy(entropyHex);
  if (!Number.isInteger(account) || account < 0 || account > 0xffffffff) throw new Error('account must be 0..2^32-1');
  return account === 0 ? sha256Hex(entropyHex + utf8Hex('ARTCOIN-V2-SEED'))
                       : sha256Hex(entropyHex + utf8Hex('ARTCOIN-V2-ACCT') + u32Hex(account));
}

export { concatBytes, randomBytes };
