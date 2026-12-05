"""Cross-check the web wallet's JavaScript against the Python reference (needs node)."""
import json, os, shutil, subprocess, sys, tempfile
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "tools", "wallet")
sys.path.insert(0, TOOLS)
sys.path.insert(0, HERE)

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@needs_node
def test_wallet_js_matches_python_reference():
    from extract_core import extract
    from artcoin.core.security import verify_signature
    with tempfile.TemporaryDirectory() as tmp:
        core, cases = os.path.join(tmp, "core.js"), os.path.join(tmp, "cases.json")
        extract(os.path.join(HERE, "wallet", "artcoin-wallet.html"), core)
        subprocess.run([sys.executable, os.path.join(TOOLS, "gen_cases.py"), cases], check=True,
                       capture_output=True)
        env = dict(os.environ, WALLET_CORE=core, WALLET_CASES=cases)
        r = subprocess.run(["node", os.path.join(TOOLS, "run.js")], env=env, capture_output=True,
                           text=True, check=True, timeout=120)
        out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["fail"] == [], out["fail"]
    assert out["ok"]["txHash"] == 150 and out["ok"]["wallets"] == 60
    assert out["ok"]["legacy_v4_wallet_opens"] is True
    assert out["ok"]["nft_grids"] >= 120          # NFT pictures: JS grid == core/poaw.hash_to_grid
    assert all(verify_signature(s["pub"], s["msg"], s["sig"]) for s in out["sigs"])   # JS sigs verify in Python


def test_wallet_page_has_no_external_script_and_has_csp():
    html = open(os.path.join(HERE, "wallet", "artcoin-wallet.html"), encoding="utf-8").read()
    assert "<script src=" not in html and "cdnjs" not in html
    assert "Content-Security-Policy" in html and "script-src 'unsafe-inline'" in html
    assert "KDF_ITER = 600000" in html and "isValidAddress" in html and "next_nonce" in html
