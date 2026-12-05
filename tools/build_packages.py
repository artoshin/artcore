#!/usr/bin/env python3
"""Builds the separate download packages from this one repository (nothing is copied by hand, nothing else is shipped).

  python3 tools/build_packages.py [--out dist]

Each package is self-contained: someone who only mines downloads the miner and never needs the chain code.

  artcoin-miner-<ver>.zip      one file (miner.py): mines against any node over its REST API.   pip: requests ecdsa mnemonic
  artcoin-validator-<ver>.zip  one file (validator.py): register / stake / unstake / claim / rewards over REST.
  artcoin-node-<ver>.zip       the full node: validates and stores the chain, P2P, REST API, explorer, and the attester
                               (run it with --attest-wallet to attest blocks as a validator node). Also token_deploy.
  artcoin-wallet-<ver>.zip     wallet.html: the browser wallet (signs locally, talks to a node).
  artcoin-explorer-<ver>.zip   the static explorer pages (point them at any node).
  artcoin-wallet-extension-<ver>.zip  the Chrome extension (built from the web wallet; load unpacked).
  artcore-<ver>.zip            the complete source tree (git archive of HEAD).
  SHA256SUMS                   checksums of the files above.
"""
import argparse
import hashlib
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".hypothesis", "dist", "run", ".git"}
SKIP_EXT = (".pyc", ".pyo")

NODE_TOOLS = ["token_deploy.py", "seed_check.py", "testnet_check.py", "audit_db.sh", "restart_testnet.sh"]
NODE_FILES = ["cli.py", "wsgi.py", "genesis_setup.py", "requirements.txt", "requirements.lock", "Dockerfile", "docker-compose.yml", "VERSION"]

MINER_REQ = "requests>=2.32,<3\necdsa==0.19.2\nmnemonic==0.21\n"
VALIDATOR_REQ = "requests>=2.32,<3\necdsa==0.19.2\n"


def version():
    return open(os.path.join(ROOT, "VERSION"), encoding="utf-8").read().strip()


def tree(rel):
    """Every file under ROOT/rel (relative paths), without caches."""
    base = os.path.join(ROOT, rel)
    for d, dirs, files in os.walk(base):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for f in sorted(files):
            if not f.endswith(SKIP_EXT):
                yield os.path.relpath(os.path.join(d, f), ROOT)


def make_zip(path, top, files, texts=()):
    """files: [(source relative to ROOT, name inside the zip)]; texts: [(name, content)]. Everything sits under `top/`."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for src, name in files:
            info = zipfile.ZipInfo(f"{top}/{name}", date_time=(2026, 1, 1, 0, 0, 0))   # fixed time: reproducible zips
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if name.endswith((".py", ".sh")) else 0o644) << 16
            with open(os.path.join(ROOT, src), "rb") as f:
                z.writestr(info, f.read())
        for name, content in texts:
            info = zipfile.ZipInfo(f"{top}/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            z.writestr(info, content)


def build(out):
    ver = version()
    os.makedirs(out, exist_ok=True)
    built = []

    def add(kind, files, texts=()):
        top = f"artcoin-{kind}-{ver}"
        path = os.path.join(out, top + ".zip")
        make_zip(path, top, files, texts)
        built.append(path)

    lic = [("LICENSE", "LICENSE")] if os.path.exists(os.path.join(ROOT, "LICENSE")) else []
    add("miner", [("artcoin/miner/standalone.py", "miner.py"), ("artcoin/miner/README.md", "README.md")] + lic,
        [("requirements.txt", MINER_REQ)])
    add("validator", [("artcoin/validator/standalone.py", "validator.py"), ("artcoin/validator/README.md", "README.md")] + lic,
        [("requirements.txt", VALIDATOR_REQ)])

    node = [(p, p) for p in tree("artcoin")]
    node += [(f, f) for f in NODE_FILES if os.path.exists(os.path.join(ROOT, f))]
    node += [(p, p) for p in tree("deploy")]
    node += [(f"tools/{t}", f"tools/{t}") for t in NODE_TOOLS if os.path.exists(os.path.join(ROOT, "tools", t))]
    node += [(p, p) for p in tree("wallet")]          # the node serves the wallet at /wallet
    node += [("artcoin/README.md", "README.md")] + lic
    add("node", node)

    add("wallet", [("wallet/artcoin-wallet.html", "wallet.html"), ("wallet/README.md", "README.md")] + lic)
    add("explorer", [(p, os.path.relpath(p, "explorer_static")) for p in tree("explorer_static")] + lic)

    # the browser extension, built from the web wallet by apps/wallet-extension/make.sh
    import subprocess, shutil
    ext = os.path.join(ROOT, "apps", "wallet-extension")
    if os.path.exists(os.path.join(ext, "make.sh")):
        subprocess.run(["sh", "make.sh"], cwd=ext, check=True, stdout=subprocess.DEVNULL)
        files = [(os.path.relpath(p, ROOT), os.path.relpath(p, os.path.join("apps", "wallet-extension", "dist")))
                 for p in tree(os.path.join("apps", "wallet-extension", "dist"))]
        add("wallet-extension", files + [("apps/wallet-extension/README.md", "README.md")] + lic)
        shutil.rmtree(os.path.join(ext, "dist"), ignore_errors=True)

    # the complete source tree, exactly as committed
    src = os.path.join(out, f"artcore-{ver}.zip")
    subprocess.run(["git", "archive", "--format=zip", f"--prefix=artcore-{ver}/", "-o", src, "HEAD"], cwd=ROOT, check=True)
    built.append(src)

    sums = []
    for p in built:
        sums.append(f"{hashlib.sha256(open(p, 'rb').read()).hexdigest()}  {os.path.basename(p)}")
    with open(os.path.join(out, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write("\n".join(sums) + "\n")
    return built


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the separate ArtCoin download packages")
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    a = ap.parse_args(argv)
    for p in build(a.out):
        print(f"  {os.path.getsize(p) / 1024:9.0f} KB  {os.path.relpath(p, ROOT)}")


if __name__ == "__main__":
    sys.exit(main())
