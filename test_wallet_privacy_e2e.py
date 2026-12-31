"""END-TO-END: the real wallet page (artcoin-wallet.html, served by a real node) runs in jsdom and drives the Privacy tab against a live
REST node whose blocks are mined by a background thread. Needs node >= 18 and `npm install jsdom` (set JSDOM_PATH to its node_modules
folder when it is not installed next to the tests); skipped otherwise.

  * a deposit is first "waiting for the deposit to be mined", then, when the pool holds fewer than 16 deposits, an honest
    "in pool, exit only: anonymity set n/16" (it used to say "pending" for ever); at 16 it becomes "ready" by itself (no button);
  * unshield by AMOUNT works with whole denominations; a deposit of 12 ART becomes 10 + 1 + 1;
  * an amount the ready notes cannot make is refused with an explanation, and nothing is sent;
  * tampered note files are refused."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from werkzeug.serving import make_server

from artcoin.core import constants as C
from artcoin.core.regtest import mine_instant
from artcoin.network.node import create_node
from artcoin.wallet.wallet import Wallet
import test_shield as ts

HERE = os.path.dirname(os.path.abspath(__file__))
ART = 10 ** 8


def _jsdom_path():
    for cand in (os.environ.get("JSDOM_PATH"), os.path.join(HERE, "node_modules")):
        if cand and os.path.isdir(os.path.join(cand, "jsdom")):
            return cand
    return None


pytestmark = pytest.mark.skipif(shutil.which("node") is None or _jsdom_path() is None, reason="node or jsdom not installed")

HARNESS = r"""
const { JSDOM } = require('jsdom');
const nodeCrypto = require('node:crypto');
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  const base = process.env.NODE_URL, cfg = JSON.parse(process.env.WALLET);
  const dom = await JSDOM.fromURL(base + '/wallet', { runScripts: 'dangerously', pretendToBeVisual: true,
    beforeParse(w) {
      w.localStorage.setItem('aw_network', 'custom'); w.localStorage.setItem('aw_custom_chain_id', process.env.CHAIN_ID);
      w.localStorage.setItem('aw_node_url', base);
      Object.defineProperty(w, 'crypto', { value: nodeCrypto.webcrypto, configurable: true });
      Object.defineProperty(w, 'fetch', { value: (u, o) => fetch(new URL(u, base), o), configurable: true });
      w.TextEncoder = TextEncoder; w.TextDecoder = TextDecoder;
      w.URL.createObjectURL = () => 'blob:x'; w.URL.revokeObjectURL = () => {};
      w.confirm = () => true; w.prompt = () => 'pw'; w.alert = () => {};
    } });
  const w = dom.window; await sleep(500);
  const ev = code => w.eval(code);
  ev("session = " + JSON.stringify(cfg));
  const out = {};
  const states = () => ev("PV.notes.map(q => q.denom + ':' + q.state)");
  const msg = () => (ev("document.getElementById('privMsg').textContent") || '');
  const set = (id, v) => ev("document.getElementById('" + id + "').value = " + JSON.stringify(String(v)));
  ev("document.getElementById('pvEncrypt').checked = false");
  ev("document.getElementById('pvQAck').checked = true");          // the quantum-risk acknowledgement (a deposit is refused without it)
  %BODY%
  console.log('RESULT ' + JSON.stringify(out));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
"""


@pytest.fixture
def live(tmp_path):
    env = ts.Env()
    out = create_node([env.bc], set(), env.miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop = threading.Event()

    def miner():                                   # a block about every second, like a network that keeps mining
        while not stop.is_set():
            time.sleep(0.8)
            with env.bc._lock:
                env.bc.submit_block(mine_instant(env.bc, env.miner.address))
    threading.Thread(target=miner, daemon=True).start()
    yield env, f"http://127.0.0.1:{server.server_port}", tmp_path
    stop.set(); server.shutdown()


def drive(live, wallet, body, timeout=150):
    env, url, tmp = live
    path = tmp / "harness.js"
    path.write_text(HARNESS.replace("%BODY%", body), encoding="utf-8")
    cfg = {"address": wallet.address, "label": "t", "privHex": wallet.private_key_hex, "pubHex": wallet.public_key_hex}
    r = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=timeout,
                       env=dict(os.environ, NODE_PATH=_jsdom_path(), NODE_URL=url, WALLET=json.dumps(cfg), CHAIN_ID=env.bc.chain_id))
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads([l for l in r.stdout.splitlines() if l.startswith("RESULT ")][-1][7:])


def others_deposit(env, n):
    """Deposits of other people (the relay wallet), made under the chain lock so they do not race the mining thread."""
    with env.bc._lock:
        env.deposit(env.relay, ts.D1, n)


def _pool_count(env, denom):
    return env.bc.assets.t["shield"].get(f"c:{denom}", 0)


def test_deposit_state_becomes_ready_by_itself_and_unshield_by_amount_works(live):
    env = live[0]
    others_deposit(env, C.SHIELD_RING_SIZE - 2)                              # 14 deposits of 1 ART from someone else
    me, payee = env.alice, Wallet("payee")
    out = drive(live, me, f"""
      set('pvAmount', 1); await ev("pvShieldDeposit()");
      out.afterDeposit = states();
      // (L1) wait for the background miner instead of assuming it already mined the deposit (the old flaky timing)
      for (let i = 0; i < 60; i++) {{
        await ev("pvRefreshNotes()"); out.afterRefresh = states();
        if (!String(out.afterRefresh[0]).endsWith("waiting for the deposit to be mined")) break;
        await new Promise(r => setTimeout(r, 500));
      }}
      out.poolTable = ev("document.getElementById('pvPoolTable').textContent");
      out.tooEarly = null;
      set('pvUnAmount', 1); set('pvTo', '{payee.address}'); await ev("pvUnshield()"); out.earlyMsg = msg();
    """)
    assert out["afterDeposit"][0].endswith("waiting for the deposit to be mined")
    assert out["afterRefresh"][0] == f"{ART}:in pool, exit only: anonymity set 15/16"
    assert "15 in the pool" in out["poolTable"] and "needs 1 more" in out["poolTable"]
    assert "cannot make exactly 1 ART" in out["earlyMsg"] and "ready" in out["earlyMsg"].lower()
    assert env.bc.utxo.get_spendable(payee.address, env.bc.height + 50) == 0          # nothing was sent

    others_deposit(env, 1)                                                            # someone else makes it 16
    # a new page session: the periodic refresh finds the new state by itself, then unshield by amount
    note_state = drive(live, me, f"""
      set('pvAmount', 2); await ev("pvShieldDeposit()");                              // two own notes: the pool now holds 18
      await sleep(1500); await ev("pvRefreshNotes()"); out.states = states();
      set('pvUnAmount', 2); set('pvTo', '{payee.address}'); set('pvRfee', 0); await ev("pvUnshield()");
      out.unMsg = msg(); await sleep(2500); await ev("pvRefreshNotes()"); out.after = states();
    """)
    assert all(s.endswith(":ready") for s in note_state["states"]), note_state["states"]
    assert "2 withdrawal(s) sent" in note_state["unMsg"]
    assert all("spent" in s for s in note_state["after"])
    time.sleep(2)
    assert env.bc.utxo.get_spendable(payee.address, env.bc.height + 50) == 2 * ART      # 2 x 1 ART arrived at the other address


def test_an_amount_is_split_into_denominations(live):
    env = live[0]
    before = {d: _pool_count(env, d) for d in (ART, 10 * ART)}
    out = drive(live, env.alice, """
      set('pvAmount', 12); ev("pvPlanPreview()"); out.plan = ev("document.getElementById('pvPlan').textContent");
      await ev("pvShieldDeposit()"); out.denoms = ev("PV.notes.map(q => q.denom)");
    """)
    assert "1 × 10 ART + 2 × 1 ART" in out["plan"] and "3 notes" in out["plan"]
    assert sorted(out["denoms"]) == [ART, ART, 10 * ART]
    time.sleep(1.5)
    assert _pool_count(env, ART) == before[ART] + 2 and _pool_count(env, 10 * ART) == before[10 * ART] + 1


def test_fractional_and_empty_amounts_are_refused_without_touching_the_chain(live):
    env = live[0]
    n = sum(_pool_count(env, d) for d in C.SHIELD_DENOMS)
    out = drive(live, env.alice, """
      set('pvAmount', 1.5); await ev("pvShieldDeposit()"); out.m1 = msg();
      set('pvAmount', 0); await ev("pvShieldDeposit()"); out.m2 = msg();
      set('pvAmount', 99999); await ev("pvShieldDeposit()"); out.m3 = msg();
    """)
    assert "whole number" in out["m1"] and "whole number" in out["m2"] and "At most 40" in out["m3"]
    time.sleep(1.2)
    assert sum(_pool_count(env, d) for d in C.SHIELD_DENOMS) == n


def test_a_tampered_or_foreign_note_file_is_refused(live):
    env = live[0]
    note = ts.shield.new_note(ts.D1)
    def file_with(**over):
        q = dict(kind="shield", validator=None, denom=note["denom"], secret=note["secret"], pk=note["pk"]); q.update(over)
        return json.dumps({"format": "artcoin-notes-v1", "chain_id": env.bc.chain_id, "notes": [q]})
    cases = {"good": file_with(), "bad_pk": file_with(pk="02" + "11" * 32), "bad_secret": file_with(secret="00" * 32),
             "other_chain": json.dumps({"format": "artcoin-notes-v1", "chain_id": "othernetwork", "notes": []}), "zero_denom": file_with(denom=0)}
    out = drive(live, env.alice, f"""
      const files = {json.dumps(cases)};
      for (const k of Object.keys(files)) {{
        ev("PV.notes = []");
        w.__f = {{ files: [{{ text: async () => files[k] }}], value: 'x' }};
        await ev("pvImport(window.__f)"); out[k] = [ev("PV.notes.length"), msg()];
      }}
    """)
    assert out["good"][0] == 1
    assert out["bad_pk"][0] == 0 and "public key does not match" in out["bad_pk"][1]
    assert out["bad_secret"][0] == 0 and out["zero_denom"][0] == 0
    assert out["other_chain"][0] == 0 and "another network" in out["other_chain"][1]


def test_a_private_stake_waits_joins_and_can_be_taken_out(live):
    """Rules v16 through the page: the wallet sends a budget, shows when the deposit joins, gets the rest back, and takes the stake out."""
    from artcoin.validator.registry import ValidatorInfo
    env, payee, v = live[0], Wallet("payee2"), Wallet("validator-x").address
    with env.bc._lock:
        C.EPOCH_BLOCKS = 6
        env.bc.registry.validators[v] = ValidatorInfo(address=v, stake=1024.0, nft_ids=[], nft_boost=0, registered_at=0, ema_bond=1024.0)
        env.bc.assets.put("spool", "pools", v, {})
    out = drive(live, env.alice, f"""
      await ev("pvLoadPools()"); set('pvPool', '{v}'); ev("pvPoolPrice()"); out.price = ev("document.getElementById('pvPrice').textContent");
      set('pvShares', '100'); await ev("pvSpoolDeposit()"); out.dep = msg();
      out.seen = [];
      for (let i = 0; i < 60; i++) {{
        await ev("pvRefreshNotes()"); const s = String(states()[0]); if (!out.seen.includes(s)) out.seen.push(s);
        if (s.includes('in pool')) break;
        await sleep(400);
      }}
      set('pvUnstakeNote', '0'); set('pvToS', '{payee.address}'); set('pvRfeeS', 0);
      await ev("pvSpoolWithdraw()"); out.refused = msg();
      set('pvUnstakeNote', '0'); ev("document.getElementById('pvExitNowS').checked = true"); await ev("pvSpoolWithdraw()"); out.done = msg();
      await sleep(2500); await ev("pvRefreshNotes()"); out.after = states();
    """)
    assert "joins the pool in block" in out["price"] and "joins the pool in block" in out["dep"]
    assert any("waiting: joins the pool in block" in s for s in out["seen"]) and "anonymity set 1/16" in out["seen"][-1], out["seen"]
    assert "holds only 1 of 16" in out["refused"] and "Withdrawal sent" in out["done"], out
    assert "spent" in out["after"][0]
    time.sleep(1.5)
    assert env.bc.utxo.get_balance(payee.address) == 100 * C.SPOOL_INITIAL_PRICE      # 100 shares at 0.01 ART: the rest came back to alice
