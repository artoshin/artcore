"""The main explorer page (artcoin/explorer/templates/index.html), run in a real DOM (jsdom) against a live node:
the Tokens / Collections / Market / Exchange tabs, the dashboard row, search and address pages must render the data,
and every user-chosen string (token and collection names, URIs) must be escaped, never executed.

Needs node and the `jsdom` npm package (JSDOM=/path/to/node_modules/jsdom, or ./node_modules, or /tmp/jsd/node_modules).
"""
import json
import os
import shutil
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.core.units import ARTOSHI
from artcoin.explorer.server import create_explorer
from test_assets import Env, P2

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(HERE, "artcoin", "explorer", "templates", "index.html")


def find_jsdom():
    for p in (os.environ.get("JSDOM"), os.path.join(HERE, "node_modules", "jsdom"), "/tmp/jsd/node_modules/jsdom"):
        if p and os.path.isdir(p):
            return p
    return None


pytestmark = pytest.mark.skipif(shutil.which("node") is None or find_jsdom() is None, reason="needs node + jsdom")

RUNNER = r"""
const fs = require('fs');
const { JSDOM, VirtualConsole } = require(process.env.JSDOM);
const base = process.env.BASE;
const errors = [];
const vc = new VirtualConsole();
vc.on('jsdomError', e => errors.push(String(e.message || e)));
const dom = new JSDOM(fs.readFileSync(process.env.HTML, 'utf8'), { url: base + '/', runScripts: 'dangerously', pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) { w.fetch = (u, o) => fetch(new URL(u, base), o); w.scrollTo = () => {}; w.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {} }); w.addEventListener('error', e => errors.push(String(e.message))); } });
const w = dom.window, d = w.document, sleep = ms => new Promise(r => setTimeout(r, ms));
const q = s => d.querySelector(s), qa = s => Array.from(d.querySelectorAll(s));
const out = { errors, steps: {} };
(async () => {
  const scripts0 = qa('script').length;
  await sleep(1500);
  out.steps.dash = { tok: q('#a-tok').textContent, col: q('#a-col').textContent, lst: q('#a-lst').textContent, pool: q('#a-pool').textContent,
                     note: q('#a-note').textContent, dtok: qa('#dtok tr').length, anote: q('#anote').textContent };
  const visit = async (hash, ms = 1200) => { w.location.hash = hash; await sleep(ms); };
  await visit('#/tokens');
  out.steps.tokens = { rows: qa('#tk tr').length, text: q('#tk').textContent, imgs: qa('#tk img').length, onerror: qa('[onerror]').length, active: q('#v-tokens').classList.contains('on'), link: q('#links a.on').textContent };
  await visit('#/collections');
  out.steps.collections = { rows: qa('#cl tr').length, text: q('#cl').textContent, scripts: qa('script').length - scripts0 };
  await visit('#/market');
  out.steps.market = { lst: qa('#lst tr').length, auc: qa('#auc tr').length, lsttext: q('#lst').textContent, auctext: q('#auc').textContent };
  await visit('#/exchange');
  out.steps.exchange = { options: qa('#obsel option').length, book: q('#ob').textContent, depth: qa('#ob .dp.ask').length + qa('#ob .dp.bid').length, pools: qa('#pools tr').length, pooltext: q('#pools').textContent };
  // search by symbol, by address, deep link
  q('#q').value = process.env.SYMBOL; await w.eval('doSearch()'); await sleep(900);
  out.steps.search_symbol = { shown: q('#res').classList.contains('show'), tag: q('#rtag').textContent, body: q('#rbody').textContent };
  q('#q').value = process.env.ADDR; await w.eval('doSearch()'); await sleep(1500);
  out.steps.search_addr = { tag: q('#rtag').textContent, body: q('#rbody').textContent, onmouse: qa('[onmouseover]').length };
  await visit('#/collections/' + process.env.COL, 1500);
  out.steps.collection_detail = { tag: q('#rtag').textContent, body: q('#rbody').textContent, onmouse: qa('[onmouseover]').length, scripts: qa('script').length - scripts0, links: qa('#rbody a[href]').map(a => a.getAttribute('href')) };
  q('#q').value = 'no-such-thing-at-all'; await w.eval('doSearch()'); await sleep(900);
  out.steps.search_missing = { body: q('#rbody').textContent };
  console.log(JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""


@pytest.fixture
def page(tmp_path):
    e = Env()
    a, b, c = e.alice, e.bob, e.carol
    gld = e.new_token(a, name="<img src=x onerror=alert(1)>", symbol="XSS", decimals=2, supply=100_000)
    e.step([a.token_transfer_tx(e.bc, gld, b.address, 20_000)])
    e.step([a.token_transfer_tx(e.bc, gld, c.address, 20_000)])
    col = e.new_collection(b, name='"><script>alert(1)</script>', symbol="EVIL", royalty_bps=500)
    evil_uri = 'https://a.b/"onmouseover="alert(1)'
    e.step([b.item_mint_tx(e.bc, col, b.address, evil_uri)])
    e.step([b.listing_create_tx(e.bc, 5 * ARTOSHI, collection=col, token=1)])
    e.step([b.item_mint_tx(e.bc, col, b.address, evil_uri)])
    e.step([b.auction_create_tx(e.bc, col, 2, 2 * ARTOSHI, 30)])
    e.step([a.order_place_tx(e.bc, gld, "sell", P2, 5_000)])
    e.step([c.order_place_tx(e.bc, gld, "buy", P2 // 2, 4_000)])
    e.step([a.pool_create_tx(e.bc, gld, 10_000, 20 * ARTOSHI)])
    app = create_explorer([e.bc])
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield e, f"http://127.0.0.1:{server.server_port}", gld, col, tmp_path
    server.shutdown()


def run_page(env, base, gld, col, tmp_path):
    e = env
    runner = tmp_path / "runner.js"
    runner.write_text(RUNNER)
    r = subprocess.run(["node", str(runner)], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, JSDOM=find_jsdom(), BASE=base, HTML=HTML, SYMBOL="XSS", ADDR=e.alice.address, COL=col))
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_asset_tabs_render_real_data_and_escape_everything(page):
    e, base, gld, col, tmp = page
    out = run_page(e, base, gld, col, tmp)
    s = out["steps"]
    assert out["errors"] == [], out["errors"]

    assert (s["dash"]["tok"], s["dash"]["col"], s["dash"]["pool"]) == ("1", "1", "1") and s["dash"]["lst"] == "2"
    assert s["dash"]["note"] == "live" and s["dash"]["anote"] == "" and s["dash"]["dtok"] == 1

    t = s["tokens"]
    assert t["rows"] == 1 and t["active"] and t["link"] == "Tokens"
    assert "<img src=x onerror=alert(1)>" in t["text"]                       # shown as TEXT
    assert t["imgs"] == 0 and t["onerror"] == 0                               # never as markup
    assert "1,000" in t["text"] and "XSS" in t["text"]

    c = s["collections"]
    assert c["rows"] == 1 and '"><script>alert(1)</script>' in c["text"] and c["scripts"] == 0 and "5%" in c["text"]

    m = s["market"]
    assert m["lst"] == 1 and m["auc"] == 1 and "5 ART" in m["lsttext"] and "2 ART" in m["auctext"]

    x = s["exchange"]
    assert x["options"] == 1 and "Spread" in x["book"] and x["depth"] >= 2 and x["pools"] == 1
    assert "20 ART" in x["pooltext"] and "0.3%" in x["pooltext"]

    assert s["search_symbol"]["shown"] and s["search_symbol"]["tag"] == "Token" and "Max supply" in s["search_symbol"]["body"]
    assert "<img src=x onerror=alert(1)>" in s["search_symbol"]["body"]
    sa = s["search_addr"]
    assert sa["tag"] == "Address" and "Tokens" in sa["body"] and "XSS" in sa["body"] and sa["onmouse"] == 0

    cd = s["collection_detail"]
    assert cd["tag"] == "NFT collection" and "Items" in cd["body"] and cd["onmouse"] == 0 and cd["scripts"] == 0
    assert all(h.startswith("https://") for h in cd["links"])                 # only whitelisted URI schemes become links
    assert "Not found" in s["search_missing"]["body"] or "found" in s["search_missing"]["body"].lower()


def test_banner_explains_when_assets_are_not_active_yet(page, monkeypatch):
    from artcoin.core import constants as C
    e, base, gld, col, tmp = page
    monkeypatch.setattr(C, "ASSETS_ACTIVATION_HEIGHT", e.bc.height + 500)
    out = run_page(e, base, gld, col, tmp)
    assert "not active yet" in out["steps"]["dash"]["anote"] and "from block" in out["steps"]["dash"]["note"]
