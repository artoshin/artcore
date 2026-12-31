// ART <-> artoshi. 1 ART = 100,000,000 artoshi. Strings and BigInt only: no floating point.
export const ARTOSHI = 100000000n;

/** "1.5" | 1.5 | 2n(ART) -> 150000000n artoshi. Throws on more than 8 decimals. */
export function toArtoshi(art) {
  if (typeof art === 'bigint') return art * ARTOSHI;
  let s = String(art).trim();
  if (typeof art === 'number' && !Number.isFinite(art)) throw new Error('Not a finite number');
  if (/e/i.test(s)) s = expandExponent(s, art);   // 1e-9 -> "0.000000001", then refused below (was rounded to 0)
  const neg = s.startsWith('-');
  if (neg) s = s.slice(1);
  if (!/^\d*(\.\d*)?$/.test(s) || s === '' || s === '.') throw new Error(`Not an ART amount: ${art}`);
  const [whole, frac = ''] = s.split('.');
  if (frac.replace(/0+$/, '').length > 8) throw new Error('ART has 8 decimals at most');
  const v = BigInt(whole || '0') * ARTOSHI + BigInt((frac + '00000000').slice(0, 8));
  return neg ? -v : v;
}

/** "1.23e-7" -> "0.000000123" exactly (moves the decimal point in the text; no floating point). */
function expandExponent(s, orig) {
  const m = /^(-?)(\d*)(?:\.(\d*))?e([+-]?\d+)$/i.exec(s);
  if (!m || (!m[2] && !m[3])) throw new Error(`Not an ART amount: ${orig}`);
  const digits = (m[2] || '') + (m[3] || ''), exp = Number(m[4]);
  if (Math.abs(exp) > 400) throw new Error(`Not an ART amount: ${orig}`);
  const point = (m[2] || '').length + exp;
  const padded = point <= 0 ? '0'.repeat(1 - point) + digits : digits.padEnd(point, '0');
  const at = Math.max(point, 1);
  return m[1] + padded.slice(0, at) + (padded.length > at ? '.' + padded.slice(at) : '');
}

/** 150000000n -> "1.5" */
export function fromArtoshi(artoshi) {
  const v = BigInt(artoshi);
  const neg = v < 0n, a = neg ? -v : v;
  const frac = (a % ARTOSHI).toString().padStart(8, '0').replace(/0+$/, '');
  return (neg ? '-' : '') + (a / ARTOSHI).toString() + (frac ? '.' + frac : '');
}

/** An integer amount as a JSON-safe Number (every ART amount fits: the cap is 2.1e15 artoshi). */
export function toInt(v, what = 'amount') {
  const b = typeof v === 'bigint' ? v : typeof v === 'number' ? (Number.isInteger(v) ? BigInt(v) : NaN) : BigInt(String(v));
  if (typeof b !== 'bigint') throw new Error(`${what} must be an integer`);
  if (b > BigInt(Number.MAX_SAFE_INTEGER) || b < -BigInt(Number.MAX_SAFE_INTEGER)) throw new Error(`${what} is too large`);
  return Number(b);
}
