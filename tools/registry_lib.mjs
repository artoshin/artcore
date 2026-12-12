// Shared rules of the verified-assets registry (registry/*.json). Used by registry_sign.mjs and registry_check.mjs.
import { deriveAddress, verifyMessage } from '../apps/sdk/dist/artcoin-sdk.js';

export const KINDS = { token: 'tokens', collection: 'collections' };
const HEX_ID = /^[0-9a-f]{1,64}$/;
const SYMBOL = /^[A-Za-z0-9]{1,12}$/;

/** The exact text the creator signs. It names the website, so a signature cannot be reused for another domain. */
export const registryMessage = (kind, id, website) =>
  `ArtCoin registry v1\nkind: ${kind}\nid: ${id}\nwebsite: ${website}`;

/** https://example.org (no path, no trailing slash, lower-case host) or null. */
export function websiteOrigin(s) {
  try {
    const u = new URL(String(s));
    if (u.protocol !== 'https:' || u.username || u.password || u.port) return null;
    if (u.pathname !== '/' || u.search || u.hash) return null;
    if (!/^[a-z0-9.-]+\.[a-z]{2,}$/.test(u.hostname)) return null;
    return u.origin;
  } catch (e) {
    return null;
  }
}

/** Checks one entry on its own. Returns a list of problems (empty = fine) and the signer's address. */
export function checkEntry(kind, e) {
  const bad = [];
  const req = ['id', 'symbol', 'name', 'website', 'public_key', 'signature'];
  for (const k of req) if (typeof e[k] !== 'string' || !e[k]) bad.push(`missing ${k}`);
  for (const k of Object.keys(e)) if (![...req, 'description'].includes(k)) bad.push(`unknown field ${k}`);
  if (bad.length) return { bad, address: null };
  if (!HEX_ID.test(e.id)) bad.push('id must be lower-case hex');
  if (!SYMBOL.test(e.symbol)) bad.push('symbol must be 1-12 letters or digits');
  if (e.name.length > 64) bad.push('name is longer than 64 characters');
  if (e.description !== undefined && (typeof e.description !== 'string' || e.description.length > 200))
    bad.push('description must be text of at most 200 characters');
  if (websiteOrigin(e.website) !== e.website) bad.push('website must be an https origin such as https://example.org');
  let address = null;
  try { address = deriveAddress(e.public_key); } catch (err) { bad.push('public_key is not valid'); }
  if (address && !verifyMessage({ address, public_key: e.public_key, message: registryMessage(kind, e.id, e.website),
    signature: e.signature })) bad.push('signature does not match the message for this id and website');
  return { bad, address };
}
