"""The separate download packages (tools/build_packages.py): each one must work on its own, without the rest of the repository."""
import os
import subprocess
import sys
import zipfile

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build_packages as B  # noqa: E402


@pytest.fixture(scope="module")
def pk(tmp_path_factory):
    out = tmp_path_factory.mktemp("dist")
    B.build(str(out))
    ver = B.version()
    dirs = {}
    for kind in ("miner", "validator", "node", "wallet"):
        z = out / f"artcoin-{kind}-{ver}.zip"
        assert z.exists(), kind
        zipfile.ZipFile(z).extractall(out / "x")
        dirs[kind] = out / "x" / f"artcoin-{kind}-{ver}"
    dirs["out"] = out
    return dirs


def run(args, cwd):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run([sys.executable] + args, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60)


def names(d):
    return sorted(os.path.relpath(os.path.join(r, f), d) for r, _, fs in os.walk(d) for f in fs)


def test_miner_is_one_file_and_runs_alone(pk):
    assert names(pk["miner"]) == ["LICENSE", "README.md", "miner.py", "requirements.txt"]
    r = run(["miner.py", "--help"], pk["miner"])
    assert r.returncode == 0 and "Standalone Miner" in r.stdout, r.stderr


def test_validator_tool_is_one_file_and_runs_alone(pk):
    assert names(pk["validator"]) == ["LICENSE", "README.md", "requirements.txt", "validator.py"]
    r = run(["validator.py", "validators", "--node", "http://127.0.0.1:1"], pk["validator"])    # banner works without the project
    assert "ArtCoin Attest" in r.stdout and "No module named" not in r.stderr + r.stdout


def test_node_package_has_the_node_and_the_attester_but_nothing_else(pk):
    n = names(pk["node"])
    assert "cli.py" in n and "artcoin/network/node.py" in n and "tools/token_deploy.py" in n and "wallet/artcoin-wallet.html" in n
    assert not [f for f in n if f.startswith(("docs/", "artcoin-rs/")) or f.startswith("test_") or (f.endswith(".md") and not f.endswith("README.md"))]
    assert "README.md" in n and "LICENSE" in n
    r = run(["cli.py", "--help"], pk["node"])
    assert r.returncode == 0 and "--attest-wallet" in r.stdout, r.stderr
    r = run(["tools/token_deploy.py", "--help"], pk["node"])
    assert r.returncode == 0 and "create" in r.stdout, r.stderr


def test_wallet_is_a_static_file(pk):
    assert names(pk["wallet"]) == ["LICENSE", "README.md", "wallet.html"]
    assert not list(pk["out"].glob("artcoin-explorer-*.zip"))


def test_checksums_cover_every_zip(pk):
    sums = open(os.path.join(pk["out"], "SHA256SUMS")).read().split("\n")
    assert len([x for x in sums if x]) == 6     # 5 packages + the full source


def test_extension_and_full_source_are_built(pk):
    ver = B.version()
    ext = pk["out"] / f"artcoin-wallet-extension-{ver}.zip"
    assert ext.exists()
    n = zipfile.ZipFile(ext).namelist()
    for f in ("manifest.json", "popup.html", "popup.js", "core.js", "wallet.html", "js/handlers.js", "README.md",
              "background.js", "content.js", "inpage.js", "approve.html", "approve.js"):
        assert f"artcoin-wallet-extension-{ver}/{f}" in n, f
    src = pk["out"] / f"artcore-{ver}.zip"
    assert src.exists() and f"artcore-{ver}/README.md" in zipfile.ZipFile(src).namelist()
    sums = (pk["out"] / "SHA256SUMS").read_text()
    assert f"artcoin-wallet-extension-{ver}.zip" in sums and f"artcore-{ver}.zip" in sums
