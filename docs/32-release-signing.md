# 32 — Release signing (minisign)

`deploy/update.sh` and `deploy/vps_setup.sh` install only a release zip that carries a valid minisign signature
(`<zip>.minisig`) made with the project's release key. `SHA256SUMS` alone proves that files were not damaged, not who
made them: anyone who can replace the zips can replace the sums next to them. The signature closes that gap.

## Once: create the key

On the maintainer's own computer, never on a server:

```
brew install minisign            # macOS; Debian/Ubuntu: apt install minisign
mkdir -p ~/.minisign
minisign -G -p release.pub -s ~/.minisign/artcoin.key
```

* `~/.minisign/artcoin.key` is the SECRET key, encrypted with the password asked for above. Keep two offline copies
  (e.g. two USB sticks in different places). Whoever has it and its password can sign releases.
* `release.pub` is public. Publish it in three places, so that one hacked place is noticed:
  1. the repository: `deploy/release.pub` (commit it);
  2. the website (e.g. `https://artcoin.network/release.pub`);
  3. the text of the first GitHub release.

## Every release

```
python3 tools/build_packages.py --out dist
tools/sign_release.sh dist ~/.minisign/artcoin.key
```

This writes `<file>.minisig` next to every zip and `SHA256SUMS.minisig`. Upload the `.minisig` files to the GitHub
release together with the zips.

## Installing

* A new server: download `release.pub` from the website AND from GitHub, check that both are byte-for-byte the same
  (`cmp`), then
  `sudo ARTCOIN_RELEASE_PUBKEY=/root/release.pub NETWORK=mainnet bash vps_setup.sh artcore-<ver>.zip <domain>`
  (the `.minisig` file must be next to the zip). The key is copied to `/opt/artcoin/deploy/release.pub`.
* Updates: `sudo /opt/artcoin/deploy/update.sh artcore-<ver>.zip` checks against that installed key.
* Anyone can check a download: `minisign -Vm artcoin-node-<ver>.zip -p release.pub`.

`ARTCOIN_ALLOW_UNSIGNED=1` skips the check: testnet and development only.

## If the secret key is lost or stolen

Create a new key and publish the new `release.pub` in all three places, with a statement signed by the OLD key while it
still exists. Node operators replace `/opt/artcoin/deploy/release.pub` by hand after comparing the new key in two places.
