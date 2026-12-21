# Security policy

## Reporting a vulnerability

**Please do not open a public issue, discussion or pull request for a security problem.** A public report can be used
against the network before it is fixed.

Report it privately through GitHub:

1. Open https://github.com/artoshin/artcore/security/advisories/new
   (or: the repository's **Security** tab → **Report a vulnerability**).
2. Describe the problem, the affected component and version, and how to reproduce it. A proof of concept against a
   local regtest or testnet node is welcome. Never test against other people's funds or nodes.

Only the maintainers and you can see the report. We will:

* acknowledge it within **3 days**;
* tell you within **10 days** whether we can reproduce it and how serious we think it is;
* agree a disclosure date with you, normally after a fixed release is out and nodes have had time to upgrade
  (at most **90 days** after the report, sooner for problems already being exploited);
* credit you in the release notes and the advisory, unless you prefer not to be named.

There is no paid bug bounty at this time.

## Scope

In scope: everything in this repository: the node, consensus rules, P2P and REST layers, wallets (CLI, browser
extension, web wallet), SDK, miner, mining pool, validator tools, Rust node, and the deploy scripts.

Out of scope: third-party services and forks; denial of service by sheer traffic volume against the public nodes;
social engineering; reports from automated scanners with no demonstrated impact.

## Supported versions

Only the latest release receives security fixes. Node operators: keep up with releases, and verify downloads against
`SHA256SUMS` and the release signature (docs/32-release-signing.md).

## Safe harbor

Research done in good faith, within this policy, on your own nodes, testnet or regtest, will not be treated as a
violation by the maintainers. This cannot bind third parties or authorities.
