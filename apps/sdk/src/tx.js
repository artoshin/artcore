// Transactions: hashing, fees and signing. Same as artcoin/core/models.py Transaction (docs/TX_HASH_SPEC.md).
import { sha256Utf8, signText, verifyNodeSignature, deriveAddress } from './crypto.js';
import { toInt } from './units.js';

export const ZERO_ADDRESS = '0'.repeat(64);
export const FEE_PER_BYTE = 10;          // artoshi per byte
export const MIN_TX_FEE = 1000;          // artoshi
const SIGNATURE_BYTES = 64, SPEND_KEY_BYTES = 96;

/** Compact JSON with sorted keys at every level (Python: json.dumps(o, separators=(",", ":"), sort_keys=True)). */
export function canonicalJson(o) {
  if (o === null || typeof o !== 'object') {
    if (typeof o === 'bigint') return o.toString();
    if (typeof o === 'number' && !Number.isFinite(o)) throw new Error('JSON cannot hold ' + o);
    if (o === undefined) throw new Error('JSON cannot hold undefined');
    return JSON.stringify(o);
  }
  if (Array.isArray(o)) return '[' + o.map(canonicalJson).join(',') + ']';
  const keys = Object.keys(o).filter((k) => o[k] !== undefined).sort();
  return '{' + keys.map((k) => JSON.stringify(k) + ':' + canonicalJson(o[k])).join(',') + '}';
}

const utf8Len = (s) => new TextEncoder().encode(s || '').length;

/** Size the node charges for (Transaction.size_bytes) and the minimum fee for a memo. */
export const txSize = (memo) => 200 + utf8Len(memo) + SIGNATURE_BYTES + SPEND_KEY_BYTES;
export const minFee = (memo) => Math.max(txSize(memo) * FEE_PER_BYTE, MIN_TX_FEE);

/** sha256(utf8(JSON.stringify(["artcoin-tx-v2", sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id]))) */
export function txHash(t) {
  return sha256Utf8(JSON.stringify([
    'artcoin-tx-v2', t.sender, t.recipient,
    toInt(t.amount), toInt(t.fee, 'fee'), toInt(t.nonce, 'nonce'), toInt(t.timestamp, 'timestamp'),
    t.tx_type, t.memo || '', t.chain_id || '',
  ]));
}

/**
 * Sign a transaction. `key` is a Wallet (or {address, privateKey, spendKey}). Fills in the fee (the minimum unless
 * given) and the timestamp (now unless given). Returns the exact JSON body POST /tx/receive expects, plus `hash`.
 */
export function signTransaction(key, t) {
  if (!t.chain_id) throw new Error('chain_id is required (read it from the node and check it with the network pin)');
  if (t.nonce === undefined || t.nonce === null) throw new Error('nonce is required');
  const memo = t.memo || '';
  const body = {
    sender: key.address,
    recipient: t.recipient || ZERO_ADDRESS,
    amount: toInt(t.amount ?? 0),
    fee: toInt(t.fee ?? minFee(memo), 'fee'),
    nonce: toInt(t.nonce, 'nonce'),
    timestamp: toInt(t.timestamp ?? Math.floor(Date.now() / 1000), 'timestamp'),
    tx_type: t.tx_type || 'transfer',
    memo,
    chain_id: t.chain_id,
  };
  if (body.amount < 0) throw new Error('amount cannot be negative');
  if (body.fee < minFee(memo)) throw new Error(`fee below the minimum of ${minFee(memo)} artoshi`);
  // Nodes read a signature whose first byte is 0x30 as DER (core/security.py, artcoin-rs sig.rs), so a raw r||s
  // signature that happens to start with 0x30 (1 in 256) would be refused: sign again one second later.
  for (let i = 0; i < 64; i++, body.timestamp++) {
    const hash = txHash(body), signature = signText(key.privateKey, hash);
    if (!signature.startsWith('30')) return { ...body, signature, public_key: key.spendKey, hash };
  }
  throw new Error('Could not produce a signature the node accepts');
}

/** Check a signed transaction body the same way the node does: hash, signature, and that the key owns the sender. */
export function verifyTransaction(tx) {
  try {
    return deriveAddress(tx.public_key) === tx.sender && verifyNodeSignature(tx.public_key, txHash(tx), tx.signature);
  } catch (e) {
    return false;
  }
}

/** Ids of things an action creates (a token, a collection, a listing, a vault...) are the first 16 hex of its tx hash. */
export const createdId = (hash) => hash.slice(0, 16);
