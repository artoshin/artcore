"""Every script of the wallet pages must parse: one syntax error stops the whole page (the web wallet once shipped with
`timestamp` declared twice in its send function, so the page did nothing at all). Checked with `node --check`."""
import os
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _check(code, tmp_path, name):
    f = tmp_path / name
    f.write_text(code, encoding="utf-8")
    r = subprocess.run([NODE, "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, f"{name}: {r.stderr[:800]}"


def test_every_inline_script_of_the_web_wallet_parses(tmp_path):
    html = open(os.path.join(HERE, "wallet", "artcoin-wallet.html"), encoding="utf-8").read()
    scripts = [b for a, b in re.findall(r"<script([^>]*)>(.*?)</script>", html, flags=re.S) if "src=" not in a]
    assert scripts
    for i, code in enumerate(scripts):
        _check(code, tmp_path, f"wallet_{i}.js")


@pytest.mark.parametrize("path", ["apps/wallet-extension/popup/popup.js", "apps/wallet-extension/popup/payuri.js",
                                  "apps/wallet-extension/static/approve.js", "apps/wallet-extension/static/background.js",
                                  "apps/wallet-extension/static/content.js", "apps/wallet-extension/static/inpage.js"])
def test_extension_scripts_parse(path, tmp_path):
    _check(open(os.path.join(HERE, path), encoding="utf-8").read(), tmp_path, os.path.basename(path))
