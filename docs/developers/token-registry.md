# Getting a ✓ in the explorer (verified assets)

Anyone can create a token or NFT collection with any name and symbol, so two tokens can both be called `GOLD`. The
explorer therefore shows a ✓ only for assets listed in [`registry/`](../../registry), and it warns when an unlisted
token uses the symbol of a listed one.

A listing proves three things, all checked automatically:

1. **The creator asked for it.** The entry is signed by the wallet that created the asset.
2. **The website is yours.** The signature names the website, and the website lists the asset id.
3. **The details match the chain.** The name and symbol in the entry are the ones on chain.

It does not say the project is good or the token is worth anything. One symbol can be verified only once per network.

## Steps

**1. Sign the entry** on your own computer, with the creator wallet (a clone of artcore and Node.js 18 or later):

```bash
node tools/registry_sign.mjs --kind token --id <token id> --website https://yourproject.org \
     --description "One line about the project"
```

Use `--kind collection` for an NFT collection. It asks for the creator wallet's recovery phrase or private key; the
key is used on your computer only, to sign this fixed text:

```
ArtCoin registry v1
kind: token
id: <token id>
website: https://yourproject.org
```

It prints two things.

**2. Publish the website file** it shows at `https://yourproject.org/.well-known/artcoin.json`:

```json
{ "tokens": ["<token id>"], "collections": [] }
```

**3. Open a pull request** that adds the entry to `"tokens"` (or `"collections"`) in `registry/testnet.json` or
`registry/mainnet.json`. The `registry` check runs `tools/registry_check.mjs`, which verifies the signature, the chain
and the website. A maintainer merges it when the check passes; the explorer picks it up within a few minutes.

## Entry fields

| Field | Rule |
|---|---|
| `id` | the asset id (hex) |
| `symbol`, `name` | exactly as on chain |
| `website` | `https://` and a domain, no path |
| `description` | optional, at most 200 characters |
| `public_key`, `signature` | from `registry_sign.mjs` |

## Removal

An entry is removed if the website stops listing the id, the project asks, or it is used to mislead (for example a
copy of another project's name). The check on every pull request re-reads all websites, so a broken listing shows up.
