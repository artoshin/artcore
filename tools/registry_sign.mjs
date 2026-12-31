#!/usr/bin/env node
// Makes a verified-registry entry for a token or NFT collection you created. Run it on your own computer:
//
//   node tools/registry_sign.mjs --kind token --id <token id> --website https://example.org \
//        [--description "One line about it"] [--node https://testnet-explorer.artcoin.network]
//
// It asks for the creator wallet's recovery phrase or private key (typed, not shown, never saved or sent anywhere),
// signs a fixed message, and prints the entry to add to registry/<network>.json in a pull request, plus the file to
// publish on your website at /.well-known/artcoin.json. Set ARTCOIN_SECRET instead of typing, for scripts.
import readline from 'node:readline';
import { Wallet } from '../apps/sdk/dist/artcoin-sdk.js';
import { KINDS, registryMessage, websiteOrigin, checkEntry } from './registry_lib.mjs';

const args = {};
for (let i = 2; i < process.argv.length; i += 2) args[process.argv[i].replace(/^--/, '')] = process.argv[i + 1];
const die = (m) => { console.error('error: ' + m); process.exit(1); };
const kind = args.kind || 'token';
if (!KINDS[kind]) die('--kind must be token or collection');
if (!/^[0-9a-f]{1,64}$/.test(args.id || '')) die('--id must be the token or collection id (hex)');
const website = websiteOrigin(args.website || '');
if (!website) die('--website must be an https address with no path, such as https://example.org');
const node = (args.node || 'https://testnet-explorer.artcoin.network').replace(/\/+$/, '');

function askHidden(q) {
  return new Promise((resolve) => {
    const rl = readline.createInterface({ input: process.stdin, output: process.stdout, terminal: true });
    rl._writeToOutput = (s) => { if (s.includes(q)) rl.output.write(q); };
    rl.question(q, (a) => { rl.close(); process.stdout.write('\n'); resolve(a); });
  });
}

const r = await fetch(`${node}/${kind}/${args.id}`, { headers: { accept: 'application/json' } }).catch(() => null);
if (!r || !r.ok) die(`${kind} ${args.id} was not found on ${node}`);
const asset = await r.json();

const secret = (process.env.ARTCOIN_SECRET || await askHidden('Recovery phrase or private key of the creator wallet: ')).trim();
let w;
try {
  w = /^[0-9a-fA-F]{64}([0-9a-fA-F]{64})?$/.test(secret) ? Wallet.fromPrivateKey(secret) : Wallet.fromMnemonic(secret);
} catch (e) { die('that is not a valid recovery phrase or private key'); }
if (w.address !== asset.creator) die(`this wallet (${w.address}) did not create the ${kind}; its creator is ${asset.creator}`);

const s = w.signMessage(registryMessage(kind, args.id, website));
const entry = { id: args.id, symbol: asset.symbol, name: asset.name, website };
if (args.description) entry.description = args.description;
Object.assign(entry, { public_key: s.public_key, signature: s.signature });
const { bad } = checkEntry(kind, entry);
if (bad.length) die(bad.join('; '));

console.log(`\n1. Add this to "${KINDS[kind]}" in registry/<network>.json and open a pull request:\n`);
console.log(JSON.stringify(entry, null, 2));
console.log(`\n2. Publish this at ${website}/.well-known/artcoin.json (list every id you want verified):\n`);
console.log(JSON.stringify({ [KINDS[kind]]: [args.id] }, null, 2));
