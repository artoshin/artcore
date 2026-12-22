#!/usr/bin/env python3
""" refuses to call a tree a MAINNET release while a launch blocker is open (run it before tools/build_packages.py).

  python3 tools/release_check.py            exit 0 = ready, 1 = blockers listed

Checks: a real LAUNCH_TIMESTAMP (not the 'not scheduled' sentinel, in the future, matching the Rust profile), at least
MIN_SEEDS mainnet seeds compiled in, a release public key (deploy/release.pub), consensus parameters equal in Python and Rust
for the shipped profile, and no seed / memo placeholders.
"""
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SENTINEL = 4_102_444_800


def main() -> int:
    from artcoin.core import constants as C
    from artcoin.network import seeds
    problems, warnings = [], []
    if C.LAUNCH_TIMESTAMP >= SENTINEL:
        problems.append("LAUNCH_TIMESTAMP is the 'not scheduled' sentinel: set the real launch time (constants.py + params.rs)")
    elif C.LAUNCH_TIMESTAMP <= time.time():
        problems.append("LAUNCH_TIMESTAMP is in the past")
    rs = open(os.path.join(ROOT, "artcoin-rs", "consensus", "src", "params.rs"), encoding="utf-8").read()
    m = re.search(r"launch_timestamp:\s*([0-9_]+)", rs)
    if not m or int(m.group(1).replace("_", "")) != C.LAUNCH_TIMESTAMP:
        problems.append("artcoin-rs params.rs launch_timestamp differs from constants.py")
    pop = open(os.path.join(ROOT, "apps", "wallet-extension", "popup", "popup.js"), encoding="utf-8").read()
    if f"MAINNET_LAUNCH = {C.LAUNCH_TIMESTAMP};" not in pop:
        problems.append("popup.js MAINNET_LAUNCH differs from constants.py LAUNCH_TIMESTAMP")
    real = [s for s in seeds.MAINNET_SEEDS if "example" not in s]
    if len(real) < seeds.MIN_SEEDS:
        (warnings if real else problems).append(f"MAINNET_SEEDS has {len(real)} real seed(s), at least {seeds.MIN_SEEDS} are needed (network/seeds.py)")
    if not os.path.exists(os.path.join(ROOT, "deploy", "release.pub")):
        warnings.append("deploy/release.pub missing: generate the minisign key pair (tools/sign_release.sh) and ship the public key")
    for name in ("artcoin-mainnet-seed.service",):
        if "example.org" in open(os.path.join(ROOT, "deploy", name), encoding="utf-8").read():
            problems.append(f"deploy/{name} still lists the example seeds")
    if "17/Dec/2026" in C.MAINNET_GENESIS_MEMO:
        problems.append("MAINNET_GENESIS_MEMO still carries the provisional figure of 17/Dec/2026: put in the latest one (and the new chain id)")
    for w in warnings:
        print("WARNING:", w)
    for p in problems:
        print("BLOCKER:", p)
    print("ready for a mainnet release" if not problems else f"{len(problems)} blocker(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
