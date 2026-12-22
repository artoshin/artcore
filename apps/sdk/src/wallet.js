// A key pair and its address. Holds the private key in memory: in a browser dApp, prefer the wallet
// extension (connect.js) so the dApp never sees a key.
import {
  NO_RESCUE, rescueCommitment, deriveAddress, publicKeyFromPrivate, mnemonicToEntropy, privateKeyFromEntropy,
  keysFromMnemonic,
  generateMnemonic, signText, verifyText, sha256Utf8, isValidAddress,
} from './crypto.js';
import { signTransaction } from './tx.js';

const MESSAGE_PREFIX = '\x19ArtCoin Signed Message:\n';

/** The text actually signed for a message: a prefix that no transaction hash can ever start with, then the length. */
export const messageText = (message) =>
  MESSAGE_PREFIX + new TextEncoder().encode(String(message)).length + '\n' + String(message);

export class Wallet {
  constructor(privateKey, rescue = NO_RESCUE) {
    const pub = publicKeyFromPrivate(privateKey);
    Object.defineProperty(this, 'privateKey', { value: privateKey.toLowerCase(), enumerable: false });
    this.publicKey = pub;
    this.spendKey = pub + rescue;
    this.address = deriveAddress(this.spendKey);
  }

  /**
   * The same address the web wallet, the extension and the Python wallet give for this phrase. `account` > 0 gives
   * the further accounts of the same seed (Python: Wallet.derive_account / cli.py rotate). A phrase made by wallet
   * 0.7 / release 73 or earlier needs { scheme: 'v2' }: the same words give a different address there.
   */
  static fromMnemonic(phrase, account = 0, { scheme = 'bip44' } = {}) {
    if (scheme === 'bip44') {
      const k = keysFromMnemonic(phrase, account);
      return new Wallet(k.privateKey, k.rescue);
    }
    if (scheme !== 'v2') throw new Error("scheme must be 'bip44' or 'v2'");
    const ent = mnemonicToEntropy(phrase);
    return new Wallet(privateKeyFromEntropy(ent, account), rescueCommitment(ent, account));
  }

  /**
   * From a raw private key (64 hex), or the 128-hex export of the wallets' "Show private key" (key + rescue
   * commitment, which restores the same address). A bare key has no rescue key, so its address differs.
   */
  static fromPrivateKey(hex) {
    hex = String(hex).trim().toLowerCase();
    if (/^[0-9a-f]{128}$/.test(hex)) return new Wallet(hex.slice(0, 64), hex.slice(64));
    if (/^[0-9a-f]{64}$/.test(hex)) return new Wallet(hex);
    throw new Error('A private key has 64 hex characters (128 with its rescue commitment)');
  }

  static generate(words = 12) {
    const mnemonic = generateMnemonic(words);
    return { mnemonic, wallet: Wallet.fromMnemonic(mnemonic) };
  }

  signTransaction(tx) { return signTransaction(this, tx); }

  /** Sign a text message (for logins and proofs of ownership). It can never be replayed as a transaction. */
  signMessage(message) {
    return { address: this.address, public_key: this.spendKey, message: String(message),
             signature: signText(this.privateKey, messageText(message)) };
  }

  toJSON() { return { address: this.address, spendKey: this.spendKey }; }
}

/** Verify signMessage output (from the SDK or from the wallet extension). */
export function verifyMessage({ address, public_key, message, signature }) {
  try {
    return isValidAddress(address) && deriveAddress(public_key) === address &&
      verifyText(public_key, messageText(message), signature);
  } catch (e) {
    return false;
  }
}

export const messageHash = (message) => sha256Utf8(messageText(message));
