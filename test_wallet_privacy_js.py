"""The web wallet's Privacy tab, cross-checked against the Python reference (needs node >= 18):

  * the ring signature code (key image, hash-to-point, LSAG sign/verify) and the withdraw messages are byte-identical to
    core/ringsig.py, core/shield.py and core/spool.py: a signature made in JS verifies in Python and vice versa;
  * a shield_withdraw / spool_withdraw payload BUILT BY THE WALLET'S JAVASCRIPT is accepted by the consensus rules and pays out;
  * note files are validated, the chain_id pin refuses a node that reports another chain.
"""
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C, ringsig, shield, spool
from artcoin.wallet.wallet import Wallet
import test_shield as ts
import test_spool as tp

HERE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(HERE, "wallet", "artcoin-wallet.html")
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
ART = 10 ** 8


def build_js(tmp_path) -> str:
    s = open(HTML, encoding="utf-8").read()
    blocks = re.findall(r"<script>(.*?)</script>", s, re.S)
    main = next(b for b in blocks if "PRIVACY-CORE-BEGIN" in b)
    helpers = "\n".join(re.search(rf"^{pat}.*$", main, re.M).group(0) for pat in
                        (r"const EC = ", r"function hexToBytes", r"function bytesToHex", r"function randomHex", r"function sha256Hex"))
    core = main[main.index("// PRIVACY-CORE-BEGIN"):main.index("// PRIVACY-CORE-END")]
    pin = main[main.index("// CHAIN-PIN-BEGIN"):main.index("// CHAIN-PIN-END")]
    store = "const __store = {}; globalThis.localStorage = { getItem: k => (k in __store ? __store[k] : null), setItem: (k, v) => { __store[k] = String(v); } };\n"
    path = str(tmp_path / "privacy_core.js")
    open(path, "w", encoding="utf-8").write("globalThis.window = globalThis;\n" + blocks[0] + "\n" + blocks[1] + "\n" + store + helpers + "\n" + core + "\n" + pin + "\n")
    return path


def run_js(core, body: str) -> str:
    runner = os.path.join(os.path.dirname(core), "runner.js")
    open(runner, "w", encoding="utf-8").write(open(core, encoding="utf-8").read() +
                                              f"\n(async () => {{ {body} }})().catch(e => {{ console.error(e); process.exit(1); }});\n")
    r = subprocess.run(["node", runner], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout


def _ring(n):
    secrets = [int.from_bytes(os.urandom(32), "big") % ringsig.N or 1 for _ in range(n)]
    return secrets, [ringsig.point_from_scalar(x).format() for x in secrets]


@needs_node
def test_primitives_match_python(tmp_path):
    core = build_js(tmp_path)
    secrets, ring = _ring(1)
    pk = ring[0]
    out = json.loads(run_js(core, f"console.log(JSON.stringify([RING.keyImage('{ringsig.scalar_bytes(secrets[0]).hex()}','{pk.hex()}'),"
                                  f"EC.g.mul(new BN('{secrets[0]:x}',16)).encodeCompressed('hex'),"
                                  f"RING.hashToPoint('{pk.hex()}').encodeCompressed('hex')]))".replace("new BN", "new (EC.n.constructor)")))
    assert out[0] == ringsig.key_image(secrets[0], pk).hex()
    assert out[1] == pk.hex()
    assert out[2] == ringsig.hash_to_point(pk).format().hex()
    cid = "e0f2397cb08cmain"
    out = json.loads(run_js(core, f"console.log(JSON.stringify([RING.shieldMessage('{cid}', 100000000, 'ART1abc', 5, 'ART1rel'),"
                                  f"RING.spoolMessage('{cid}', 'withdraw', 'ART1val', 10, 'ART1abc', 0, 'ART1rel')]))"))
    assert out[0] == shield.withdraw_message(cid, 100000000, "ART1abc", 5, "ART1rel").hex()
    assert out[1] == spool.message(cid, "withdraw", "ART1val", 10, "ART1abc", 0, "ART1rel").hex()


@needs_node
@pytest.mark.parametrize("n", [1, 2, 5, 16])
def test_signatures_verify_across_languages(tmp_path, n):
    core = build_js(tmp_path)
    secrets, ring = _ring(n)
    msg = os.urandom(32)
    idx = n // 2
    # Python signs, JS verifies (and rejects a wrong message / a tampered scalar)
    image, c0, s = ringsig.sign(ring, idx, secrets[idx], msg)
    args = json.dumps([[p.hex() for p in ring], msg.hex(), image.hex(), ringsig.scalar_bytes(c0).hex(), [ringsig.scalar_bytes(x).hex() for x in s]])
    assert run_js(core, f"const a = {args}; console.log(RING.verify(...a), RING.verify(a[0], '{os.urandom(32).hex()}', a[2], a[3], a[4]));").split() == ["true", "false"]
    # JS signs, Python verifies
    sig = json.loads(run_js(core, f"const r = {json.dumps([p.hex() for p in ring])}; console.log(JSON.stringify(RING.sign(r, {idx}, '{ringsig.scalar_bytes(secrets[idx]).hex()}', '{msg.hex()}')));"))
    assert sig["image"] == image.hex()                                    # the key image is deterministic
    assert ringsig.verify(ring, msg, bytes.fromhex(sig["image"]), int(sig["c0"], 16), [int(x, 16) for x in sig["s"]])


@needs_node
def test_a_payload_built_by_the_wallet_js_is_accepted_by_consensus_shield(tmp_path):
    core = build_js(tmp_path)
    env = ts.Env()
    notes = env.deposit(env.alice, ts.D1, C.SHIELD_RING_SIZE + 2)
    pool = [{"index": i, "pk": pk} for i, pk in env.pks(ts.D1).items()]
    fresh, rfee = Wallet("fresh"), ART // 50
    payload = json.loads(run_js(core, f"const q = {json.dumps(notes[7])}; const notes = {json.dumps(pool)};"
                                      f"console.log(JSON.stringify(RING.buildWithdraw('shield', q, notes, '{env.bc.chain_id}', '{fresh.address}', {rfee}, '{env.relay.address}', {{size: {C.SHIELD_RING_SIZE}}})));"))
    assert len(payload["ring"]) == C.SHIELD_RING_SIZE and 7 in payload["ring"]
    env.step([env.relay.shield_withdraw_tx(env.bc, payload)])
    assert env.bc.utxo.get_spendable(fresh.address, env.bc.height + 20) == ts.D1 - rfee     # (10-block lock, see test_unshield_delay)
    # a note that is not in the pool, or a pool that is too small, is refused by the wallet itself
    err = subprocess.run(["node", "-e", "1"], capture_output=True)  # (node is available)
    assert err.returncode == 0
    with pytest.raises(AssertionError, match="not in the pool"):
        run_js(core, f"RING.buildWithdraw('shield', {json.dumps(shield.new_note(ts.D1))}, {json.dumps(pool)}, 'c', 'ART1x', 0, 'ART1y', {{}});")


@needs_node
def test_a_small_shield_pool_is_left_only_with_allow_small_ring_and_consensus_accepts_it(tmp_path):
    """Consensus rule: the ring of a small pool is every note in it. The wallet refuses that unless told (exit now), and the payload it then
    builds is accepted."""
    core = build_js(tmp_path)
    env = ts.Env()
    notes = env.deposit(env.alice, ts.D1, 3)
    pool = [{"index": i, "pk": pk} for i, pk in env.pks(ts.D1).items()]
    fresh = Wallet("fresh")
    args = f"{json.dumps(notes[1])}, {json.dumps(pool)}, '{env.bc.chain_id}', '{fresh.address}', 0, '{env.relay.address}'"
    with pytest.raises(AssertionError, match="linked to your deposit with probability 1/3"):
        run_js(core, f"RING.buildWithdraw('shield', {args}, {{size: {C.SHIELD_RING_SIZE}}});")
    payload = json.loads(run_js(core, f"console.log(JSON.stringify(RING.buildWithdraw('shield', {args}, {{size: {C.SHIELD_RING_SIZE}, allowSmallRing: true}})));"))
    assert payload["ring"] == [0, 1, 2]
    env.step([env.relay.shield_withdraw_tx(env.bc, payload)])
    assert env.bc.utxo.get_spendable(fresh.address, env.bc.height + 20) == ts.D1


@needs_node
def test_a_payload_built_by_the_wallet_js_is_accepted_by_consensus_spool(tmp_path):
    core = build_js(tmp_path)
    env = tp.Env()
    notes = env.deposit(env.alice, 10, 3)                                    # fewer than a ring: the whole pool is the ring
    pool = [{"index": i, "pk": pk} for i, pk in env.pks(10).items()]
    fresh = Wallet("fresh")
    payload = json.loads(run_js(core, f"const q = {json.dumps(notes[1])}; const notes = {json.dumps(pool)};"
                                      f"console.log(JSON.stringify(RING.buildWithdraw('spool', q, notes, '{env.bc.chain_id}', '{fresh.address}', 0, '{env.relay.address}', {{validator: '{env.val.address}', size: {C.SHIELD_RING_SIZE}}})));"))
    assert payload["ring"] == [0, 1, 2] and payload["validator"] == env.val.address
    env.step([env.relay.spool_withdraw_tx(env.bc, payload)])
    assert env.bc.utxo.get_spendable(fresh.address, env.bc.height + 20) == 10 * ART


@needs_node
def test_note_files_are_validated(tmp_path):
    core = build_js(tmp_path)
    note = shield.new_note(ts.D1)
    good = json.dumps({"format": "artcoin-notes-v1", "chain_id": "c", "notes": [dict(note, kind="shield", validator=None)]})
    out = json.loads(run_js(core, f"console.log(JSON.stringify(RING.parseNoteFile({json.dumps(good)}).notes[0].pk));"))
    assert out == note["pk"]
    bad_pk = json.dumps({"format": "artcoin-notes-v1", "notes": [dict(note, kind="shield", pk="02" + "11" * 32)]})
    for text in ("not json", json.dumps({"format": "other", "notes": []}), bad_pk,
                 json.dumps({"format": "artcoin-notes-v1", "notes": [dict(note, kind="x")]}),
                 json.dumps({"format": "artcoin-notes-v1", "notes": [dict(note, kind="shield", secret="zz")]})):
        with pytest.raises(AssertionError):
            run_js(core, f"RING.parseNoteFile({json.dumps(text)});")
    # a file produced by noteFile() round-trips
    rt = run_js(core, f"const n = RING.newNote(100); const t = RING.noteFile('cid', [Object.assign({{kind:'shield'}}, n)]); const p = RING.parseNoteFile(t); console.log(p.notes[0].pk === n.pk, p.chainId);")
    assert rt.split() == ["true", "cid"]


@needs_node
def test_chain_pin_refuses_another_chain(tmp_path):
    core = build_js(tmp_path)
    main = "e0f2397cb08cmain"
    from artcoin import Blockchain
    assert Blockchain(testnet=False).chain_id == main                        # the pin in the wallet IS the real mainnet chain id
    assert Blockchain(testnet=True).chain_id == "0c0426626109test"           # ... and the real testnet one
    body = f"""
      const t = (id) => {{ try {{ assertPinnedChain(id); return 'ok'; }} catch (e) {{ return e.message.slice(0, 18); }} }};
      const out = [t('{main}'), t('0c0426626109test'), t('')];                        // default network = mainnet
      localStorage.setItem(LS_NETWORK, 'testnet'); out.push(t('0c0426626109test'), t('{main}'));
      localStorage.setItem(LS_NETWORK, 'custom'); out.push(t('anything'));            // custom without a chain id: refuses
      localStorage.setItem(LS_CUSTOM_CHAIN, 'regtest123'); out.push(t('regtest123'), t('regtest124'));
      console.log(JSON.stringify(out));"""
    assert json.loads(run_js(core, body)) == ["ok", "chain_id mismatch:", "chain_id mismatch:", "ok", "chain_id mismatch:",
                                              "Custom network sel", "ok", "chain_id mismatch:"]
