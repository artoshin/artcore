#!/usr/bin/env python3
"""Check a RUNNING network from the outside (docs/19-testnet-restart.md, step 5).

  python3 tools/testnet_check.py --p2p seed1:6001 --p2p 203.0.113.7:6001 --rest http://127.0.0.1:5000 [--expect-chain-id ID] [--mainnet]

* --p2p HOST:PORT  speaks the peer-to-peer handshake (works for Python AND Rust nodes): sends `version` with the expected chain id and reports
                   the answer: the node's height and chain id, or `reject wrong chain` when it is on another network.
* --rest URL       a Python node's REST API (local only): chain id, height, tip and state hash.
Exit code 0 only if every node answered, every chain id is the expected one, and the nodes that report the SAME height agree on tip and
state hash. Heights may differ (nodes are at different points of the same chain); `--max-lag N` (default 20) bounds the spread.
"""
import argparse, json, os, socket, sys, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
from artcoin.network.p2p import encode_msg, decode_msg, MAGIC          # noqa: E402


def expected_chain_id(testnet: bool) -> str:
    from artcoin.core.blockchain import Blockchain
    return Blockchain(testnet=testnet).chain_id


def probe_p2p(hostport: str, chain_id: str, testnet: bool, timeout: float = 6.0, params_hash: str = None) -> dict:
    """Handshake as a throw-away peer; returns {"ok", "height", "chain_id", "error"}. A node refuses peers whose consensus-parameter hash
    differs from its own, so the probe sends the hash of THIS process's constants (the network's profile is applied by main()) unless
    `params_hash` is given."""
    if params_hash is None:
        from artcoin.core.consensus_params import params_hash as _ph
        params_hash = _ph()
    host, _, port = hostport.rpartition(":")
    try:
        s = socket.create_connection((host, int(port)), timeout=timeout)
    except OSError as e:
        return {"ok": False, "error": f"cannot connect: {e}"}
    try:
        s.settimeout(timeout)
        from artcoin.network import auth
        me, nonce = auth.NodeIdentity(), os.urandom(auth.NONCE_BYTES).hex()          # a throw-away identity (protocol v3)
        s.sendall(encode_msg("version", {"version": 3, "height": 0, "chain_id": chain_id, "params_hash": params_hash, "addr": "", "testnet": testnet,
                                         "services": [], "node_id": me.node_id, "nonce": nonce, "pubkey": me.pubkey}))
        buf, end = b"", time.time() + timeout
        while time.time() < end:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            buf += chunk
            while len(buf) >= 24:
                if buf[:4] != MAGIC:
                    buf = buf[1:]; continue
                total = 24 + int.from_bytes(buf[16:20], "little")
                if len(buf) < total:
                    break
                msg, buf = decode_msg(buf[:total]), buf[total:]
                if not msg:
                    continue
                cmd, data = msg
                if cmd == "verack":
                    # the node must prove it holds the key behind its node id (it signs our nonce): otherwise this is not the node it claims
                    proven = (auth.valid_pubkey(data.get("pubkey")) and auth.valid_nonce(data.get("nonce"))
                              and data.get("node_id") == auth.node_id_of(data["pubkey"])
                              and auth.verify(data["pubkey"], auth.digest("resp", chain_id, params_hash, nonce, data["nonce"], me.pubkey, data["pubkey"]),
                                              data.get("sig")))
                    return {"ok": proven, "height": data.get("height"), "chain_id": data.get("chain_id"), "node_id": data.get("node_id"),
                            "error": "" if proven else "the node did not prove its identity (bad or missing signature: old protocol?)"}
                if cmd == "reject":
                    return {"ok": False, "height": None, "chain_id": None, "error": f"rejected: {data.get('reason')}"}
        return {"ok": False, "error": "no verack"}
    finally:
        s.close()


def probe_rest(url: str, timeout: float = 6.0) -> dict:
    tok = os.environ.get("ARTCOIN_ADMIN_TOKEN", "")                 # /node/* are admin routes: the node's admin token

    def get(path):
        req = urllib.request.Request(url.rstrip("/") + path, headers={"X-Admin-Token": tok} if tok else {})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    try:
        info, sh = get("/node/info"), get("/node/state_hash")
    except Exception as e:                                         # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "height": sh["height"], "chain_id": info.get("chain_id"), "tip": sh["tip"], "state_hash": sh["state_hash"], "error": ""}


def evaluate(results: list, expect: str, max_lag: int) -> list:
    """results: [(label, probe dict)] -> list of problems (empty = healthy)."""
    problems = []
    for label, r in results:
        if not r.get("ok"):
            problems.append(f"{label}: {r.get('error') or 'failed'}")
        elif r.get("chain_id") != expect:
            problems.append(f"{label}: chain id {r.get('chain_id')!r}, expected {expect!r}")
    good = [(l, r) for l, r in results if r.get("ok") and r.get("chain_id") == expect and r.get("height") is not None]
    if good:
        hs = [r["height"] for _, r in good]
        if max(hs) - min(hs) > max_lag:
            problems.append(f"heights spread {min(hs)}..{max(hs)} (> {max_lag})")
    by_height = {}
    for l, r in good:
        if "tip" in r:
            by_height.setdefault(r["height"], []).append((l, r["tip"], r["state_hash"]))
    for h, group in by_height.items():
        if len({(t, s) for _, t, s in group}) > 1:
            problems.append(f"nodes at height {h} disagree on tip / state hash: {[l for l, _, _ in group]}")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--p2p", action="append", default=[], metavar="HOST:PORT")
    ap.add_argument("--rest", action="append", default=[], metavar="URL")
    ap.add_argument("--expect-chain-id")
    ap.add_argument("--mainnet", action="store_true")
    ap.add_argument("--max-lag", type=int, default=20)
    ap.add_argument("--expect-params-hash", help="consensus-parameter hash of the network (default: that of the network's profile)")
    a = ap.parse_args(argv)
    if not (a.p2p or a.rest):
        ap.error("give at least one --p2p or --rest")
    if not a.mainnet and not a.expect_params_hash:
        from artcoin.core.testnet import TestnetConfig
        TestnetConfig.apply()                      # the constants a `node --testnet` runs under (ARTCOIN_LAUNCH_TIMESTAMP is honoured)
    expect = a.expect_chain_id or expected_chain_id(testnet=not a.mainnet)
    print("expected chain id:", expect)
    results = [(f"p2p {h}", probe_p2p(h, expect, not a.mainnet, params_hash=a.expect_params_hash)) for h in a.p2p] + [(f"rest {u}", probe_rest(u)) for u in a.rest]
    for label, r in results:
        print(f"  {label}: " + (f"height {r.get('height')} chain {r.get('chain_id')}" if r.get("ok") else r.get("error", "failed")))
    problems = evaluate(results, expect, a.max_lag)
    print("HEALTHY" if not problems else "PROBLEMS:\n  " + "\n  ".join(problems))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
