"""The ArtStats explorer (templates/artstats.html, served at /artstats) runs in jsdom against a live node and every page renders from the
REAL API: ₳/α symbols, era-aware rewards, the genesis message and chain id, the Privacy page (shield pools, private staking), validators.
Needs node >= 18 and `npm install jsdom` (JSDOM_PATH = its node_modules); skipped otherwise."""
import json
import os
import shutil
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.network.node import create_node
import test_shield as ts
import test_spool as tp

HERE = os.path.dirname(os.path.abspath(__file__))


def _jsdom_path():
    for cand in (os.environ.get("JSDOM_PATH"), os.path.join(HERE, "node_modules")):
        if cand and os.path.isdir(os.path.join(cand, "jsdom")):
            return cand
    return None


pytestmark = pytest.mark.skipif(shutil.which("node") is None or _jsdom_path() is None, reason="node or jsdom not installed")

HARNESS = r"""
const { JSDOM, VirtualConsole } = require('jsdom');
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  const base = process.env.NODE_URL, errors = [];
  const vc = new VirtualConsole(); vc.on('jsdomError', e => errors.push(String(e.message || e).slice(0, 300)));
  const dom = await JSDOM.fromURL(base + '/artstats', { runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc,
    beforeParse(w) {
      Object.defineProperty(w, 'fetch', { value: (u, o) => fetch(new URL(u, base), o), configurable: true });
      w.HTMLCanvasElement.prototype.getContext = () => ({ fillRect() {}, set fillStyle(v) {} });
      w.scrollTo = () => {};
    } });
  const w = dom.window, $ = id => w.document.getElementById(id);
  const waitFor = async (fn, ms = 25000) => { const t = Date.now(); while (Date.now() - t < ms) { try { if (fn()) return true; } catch (e) {} await sleep(150); } return false; };
  const out = { errors };
  out.loaded = await waitFor(() => $('app') && $('app').querySelector('.cards'));
  const page = async (route, ready) => { w.location.hash = '#/' + route; await sleep(200); if (ready) await waitFor(ready); return $('app').textContent.replace(/\s+/g, ' '); };
  out.nav = $('nv').textContent; out.ticker = $('tk').textContent; out.logo = !!w.document.querySelector('.logo svg path'); out.title = w.document.title;
  out.home = $('app').textContent.replace(/\s+/g, ' ');
  out.pages = {};
  for (const r of ['blocks', 'txs', 'accounts', 'validators', 'nfts', 'tokenomics', 'chain', 'block/3'])
    out.pages[r] = await page(r);
  out.privacy = await page('privacy', () => $('pbox') && $('pbox').querySelector('table'));
  out.assets = await page('assets', () => $('as-custody') && $('as-custody').textContent !== '—');
  await sleep(300); out.errors = errors;
  console.log('RESULT ' + JSON.stringify(out)); process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""


def run_page(env, tmp_path):
    app = create_node([env.bc], set(), env.miner, None, {"active": False}, testnet=True, port=0)
    app = app[0] if isinstance(app, tuple) else app
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        p = tmp_path / "h.js"; p.write_text(HARNESS, encoding="utf-8")
        r = subprocess.run(["node", str(p)], capture_output=True, text=True, timeout=120,
                           env=dict(os.environ, NODE_PATH=_jsdom_path(), NODE_URL=f"http://127.0.0.1:{server.server_port}"))
        assert r.returncode == 0, r.stderr[-1500:]
        return json.loads([l for l in r.stdout.splitlines() if l.startswith("RESULT ")][-1][7:])
    finally:
        server.shutdown()


def _clean(out):
    for k, v in [("home", out["home"]), ("privacy", out["privacy"]), ("assets", out["assets"])] + list(out["pages"].items()):
        assert "undefined" not in v and "NaN" not in v and "[object" not in v, (k, v[:300])


def test_every_page_renders_from_the_real_v30_api(tmp_path):
    env = ts.Env()
    env.deposit(env.alice, ts.D1, 3)                                          # three 1 ART shield deposits
    out = run_page(env, tmp_path)
    assert out["loaded"] and out["errors"] == [], out["errors"]
    _clean(out)
    assert out["logo"] and "ArtStats" in out["title"] and "Privacy" in out["nav"]
    assert "₳" in out["home"] and " α" not in out["home"].replace("α artoshi", "")        # ART is ₳ now; α only names the small unit
    assert "Block reward" in out["home"] and "era 0" in out["home"] and "every block" in out["home"]
    cid = env.bc.chain_id
    ch = out["pages"]["chain"]
    assert cid in ch and cid.endswith("test") and "Genesis message" in ch and "ArtCoin testnet 2" in ch
    tk = out["pages"]["tokenomics"]
    assert "Unstake wait" in tk and "10 blocks" in tk and "Unshield delay" in tk and "Coinbase maturity" in tk and "α artoshi" in tk
    assert "Become a validator" in out["pages"]["validators"] and "time-weighted" in out["pages"]["validators"]
    pv = out["privacy"]
    for need in ("Shield pools", "3 / 16", "exit only", "anonymity set 3", "Private staking pools", "Recent privacy transactions"):
        assert need in pv, (need, pv[:1500])
    assert "Block #3" in out["pages"]["block/3"]


def test_private_staking_pools_are_listed(tmp_path):
    env = tp.Env()
    env.deposit(env.alice, 10, 3)                                             # 3 notes of 10 shares in the validator's staking pool
    out = run_page(env, tmp_path)
    assert out["loaded"] and out["errors"] == [], out["errors"]
    _clean(out)
    assert "30" in out["privacy"] and "10×3/3" in out["privacy"] and "open" in out["privacy"]
    assert "Become a validator" in out["pages"]["validators"]
