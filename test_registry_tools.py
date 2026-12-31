"""The verified-assets registry tools (tools/registry_*.mjs): signing an entry and checking a registry file."""
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")


def js(code):
    return subprocess.run([NODE, "--input-type=module", "-e", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout


@pytest.fixture(scope="module")
def keys():
    out = js("import {Wallet} from './apps/sdk/dist/artcoin-sdk.js';"
             "const a=Wallet.generate(),b=Wallet.generate();"
             "console.log(JSON.stringify([a.mnemonic,a.wallet.address,b.mnemonic,b.wallet.address]))")
    return json.loads(out)


@pytest.fixture
def chain(keys):
    assets = {
        "/token/aa11": {"id": "aa11", "symbol": "GLD", "name": "Gold", "creator": keys[1]},
        "/token/bb22": {"id": "bb22", "symbol": "GLD", "name": "Gold copy", "creator": keys[3]},
        "/collection/cc33": {"id": "cc33", "symbol": "PIX", "name": "Pixels", "creator": keys[1]},
    }

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = assets.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body or {"error": "not found"}).encode())

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def sign(chain, secret, kind, aid, website="https://gold.example"):
    p = subprocess.run([NODE, "tools/registry_sign.mjs", "--kind", kind, "--id", aid, "--website", website, "--node", chain],
                       cwd=ROOT, capture_output=True, text=True, env=dict(os.environ, ARTCOIN_SECRET=secret))
    if p.returncode:
        return None, p.stderr
    text = p.stdout
    start = text.index("{")
    entry, end = json.JSONDecoder().raw_decode(text[start:])
    return entry, text


def check(tmp_path, chain, tokens=(), collections=(), network="testnet"):
    f = tmp_path / "reg.json"
    f.write_text(json.dumps({"version": 1, "network": network, "tokens": list(tokens), "collections": list(collections)}))
    p = subprocess.run([NODE, "tools/registry_check.mjs", str(f), "--node", chain], cwd=ROOT, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def test_sign_and_check(tmp_path, chain, keys):
    tok, text = sign(chain, keys[0], "token", "aa11")
    assert tok["symbol"] == "GLD" and tok["name"] == "Gold" and tok["website"] == "https://gold.example"
    assert '"tokens": [\n    "aa11"' in text                                       # the .well-known file to publish
    col, _ = sign(chain, keys[0], "collection", "cc33")
    code, out = check(tmp_path, chain, [tok], [col])
    assert code == 0 and "2 entries OK" in out

    # changing any signed field, or reusing the signature for another website, breaks it
    code, out = check(tmp_path, chain, [dict(tok, website="https://evil.example")])
    assert code == 1 and "signature does not match" in out
    code, out = check(tmp_path, chain, [dict(tok, id="bb22")])
    assert code == 1 and "signature does not match" in out
    # the chain disagrees with the entry
    code, out = check(tmp_path, chain, [dict(tok, name="Golden")])
    assert code == 1 and "differs from the chain" in out


def test_only_the_creator_can_sign(chain, keys):
    entry, err = sign(chain, keys[2], "token", "aa11")                            # wallet B did not create aa11
    assert entry is None and "did not create" in err
    entry, err = sign(chain, keys[0], "token", "aa11", website="http://gold.example")
    assert entry is None and "https" in err
    entry, err = sign(chain, keys[0], "token", "ffff")
    assert entry is None and "not found" in err


def test_one_verified_symbol_and_no_repeats(tmp_path, chain, keys):
    a, _ = sign(chain, keys[0], "token", "aa11")
    b, _ = sign(chain, keys[2], "token", "bb22", website="https://copy.example")
    code, out = check(tmp_path, chain, [a, b])
    assert code == 1 and "already verified" in out
    code, out = check(tmp_path, chain, [a, a])
    assert code == 1 and "listed twice" in out
    code, out = check(tmp_path, chain, [dict(a, logo="x")])
    assert code == 1 and "unknown field logo" in out


def test_shipped_registries_are_valid():
    for net in ("testnet", "mainnet"):
        p = subprocess.run([NODE, "tools/registry_check.mjs", f"registry/{net}.json"], cwd=ROOT, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
