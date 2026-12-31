#!/usr/bin/env node
// Checks a verified-assets registry file. Run by CI on every pull request that changes registry/.
//
//   node tools/registry_check.mjs registry/testnet.json [--node URL] [--domains]
//
// Always: the file's shape, every entry's fields, its signature, no duplicate ids, and no two verified entries of
// one kind with the same symbol. With --node: the asset exists, its creator signed the entry, and the name and
// symbol match the chain. With --domains: the website lists the id at /.well-known/artcoin.json.
import { readFileSync } from 'node:fs';
import { KINDS, checkEntry } from './registry_lib.mjs';

const argv = process.argv.slice(2);
const file = argv.find((a) => !a.startsWith('--') && argv[argv.indexOf(a) - 1] !== '--node');
const node = argv.includes('--node') ? argv[argv.indexOf('--node') + 1].replace(/\/+$/, '') : null;
const domains = argv.includes('--domains');
if (!file) { console.error('usage: registry_check.mjs <file> [--node URL] [--domains]'); process.exit(2); }

const errors = [];
let reg;
try { reg = JSON.parse(readFileSync(file, 'utf8')); } catch (e) { console.error(`${file}: not valid JSON`); process.exit(1); }
if (reg.version !== 1 || !['testnet', 'mainnet'].includes(reg.network)) errors.push('version must be 1 and network testnet or mainnet');
for (const k of Object.keys(reg)) if (!['version', 'network', 'tokens', 'collections'].includes(k)) errors.push(`unknown top-level field ${k}`);

const getJSON = async (url) => {
  const r = await fetch(url, { headers: { accept: 'application/json' }, signal: AbortSignal.timeout(15000) });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
};

let count = 0;
for (const [kind, key] of Object.entries(KINDS)) {
  const list = reg[key];
  if (!Array.isArray(list)) { errors.push(`${key} must be a list`); continue; }
  const ids = new Set(), symbols = new Map();
  for (const e of list) {
    count++;
    const where = `${key}[${e && e.id ? e.id.slice(0, 12) : '?'}]`;
    if (!e || typeof e !== 'object') { errors.push(`${where}: not an object`); continue; }
    const { bad, address } = checkEntry(kind, e);
    bad.forEach((b) => errors.push(`${where}: ${b}`));
    if (bad.length) continue;
    if (ids.has(e.id)) errors.push(`${where}: listed twice`);
    ids.add(e.id);
    const sym = e.symbol.toUpperCase();
    if (symbols.has(sym)) errors.push(`${where}: symbol ${e.symbol} is already verified for ${symbols.get(sym)}`);
    symbols.set(sym, e.id);
    if (node) {
      try {
        const a = await getJSON(`${node}/${kind}/${e.id}`);
        if (a.creator !== address) errors.push(`${where}: signed by ${address}, but the creator is ${a.creator}`);
        if (a.symbol !== e.symbol || a.name !== e.name) errors.push(`${where}: name or symbol differs from the chain (${a.name} / ${a.symbol})`);
      } catch (err) { errors.push(`${where}: not found on the node (${err.message})`); }
    }
    if (domains) {
      try {
        const w = await getJSON(`${e.website}/.well-known/artcoin.json`);
        if (!Array.isArray(w[key]) || !w[key].includes(e.id)) errors.push(`${where}: ${e.website}/.well-known/artcoin.json does not list this id under "${key}"`);
      } catch (err) { errors.push(`${where}: could not read ${e.website}/.well-known/artcoin.json (${err.message})`); }
    }
  }
}
if (errors.length) { errors.forEach((e) => console.error('✕ ' + e)); process.exit(1); }
console.log(`✓ ${file}: ${count} entr${count === 1 ? 'y' : 'ies'} OK${node ? ', matched the chain' : ''}${domains ? ', websites confirmed' : ''}`);
