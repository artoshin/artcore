#!/usr/bin/env python3
"""A real multi-node ArtCoin testnet on THIS machine: the actual `cli.py node --testnet` processes (REST + P2P, real mining,
real persistence) and, optionally, the Rust node, each in its own directory with its own wallet and database.

    python3 local_testnet/local_testnet.py smoke --rust     # everything, scripted, ~1-2 minutes, exit code 0 = healthy
    python3 local_testnet/local_testnet.py up --nodes 3 --rust
    python3 local_testnet/local_testnet.py status           # heights / peers / chain ids
    python3 local_testnet/local_testnet.py send --amount 2  # a signed transfer from node1's miner wallet to a fresh payee
    python3 local_testnet/local_testnet.py check            # chain ids, convergence, identical state hashes
    python3 local_testnet/local_testnet.py down | clean

Layout (like deploy/P2P_TESTING.md, automated): run/node1..N/ each with symlinks to artcoin/ and cli.py, so the code is shared and
testnet_data/ (chain.db, miner_wallet.json) is per node.  REST ports 5001.. (P2P = REST + 1000: 6001..), the Rust node listens on 6010.
Node 1 mines; the others follow (add --mine-all to let every node mine and watch the fork choice work).
"""
import argparse, json, os, shutil, signal, subprocess, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RUN = os.path.join(HERE, "run")
STATE = os.path.join(RUN, "state.json")
RUST_BIN = os.path.join(ROOT, "artcoin-rs", "target", "release", "artcoin-rs-node")
RUST_BIN_DIST = os.path.join(ROOT, "artcoin-rs", "dist", "artcoin-rs-node")
REST0, RUST_P2P = 5001, 6010
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))


# ── small helpers ────────────────────────────────────────────────────────────────────────────────────────────────────────
def say(msg=""): print(msg, flush=True)

def load_state():
    return json.load(open(STATE)) if os.path.exists(STATE) else {"nodes": [], "rust": None}

def save_state(st):
    os.makedirs(RUN, exist_ok=True); json.dump(st, open(STATE, "w"), indent=1)

def rest(port, path, timeout=3.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:                                                              # noqa: BLE001
        return None

def wait(pred, timeout, step=0.5, what=""):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v: return v
        time.sleep(step)
    say(f"  .. timed out waiting for {what or 'condition'}")
    return None

def rust_binary():
    for p in (RUST_BIN, RUST_BIN_DIST):
        if os.path.exists(p): return p
    return None

def rust_status(st):
    try: return json.load(open(st["rust"]["status_file"]))
    except Exception: return None                                                  # noqa: BLE001

def alive(pid):
    """running = exists and is not a zombie (a killed child whose parent has not reaped it still answers kill(pid, 0))"""
    try: os.kill(pid, 0)
    except OSError: return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True                                                                 # no /proc (macOS): trust kill()


# ── up / down ────────────────────────────────────────────────────────────────────────────────────────────────────────────
def cmd_up(a):
    st = load_state()
    if any(alive(n["pid"]) for n in st["nodes"]):
        say("already running (use `down` first)"); return 1
    shutil.rmtree(RUN, ignore_errors=True); os.makedirs(RUN)
    st = {"nodes": [], "rust": None}
    for i in range(1, a.nodes + 1):
        d = os.path.join(RUN, f"node{i}"); os.makedirs(d)
        os.symlink(os.path.join(ROOT, "artcoin"), os.path.join(d, "artcoin"))
        os.symlink(os.path.join(ROOT, "cli.py"), os.path.join(d, "cli.py"))
        port = REST0 + i - 1
        cmd = [sys.executable, "cli.py", "node", "--testnet", "--port", str(port)]
        if i > 1: cmd += ["--peer", f"localhost:{REST0}"]
        if i > 1 and not a.mine_all: cmd += ["--no-mine"]
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        log = open(os.path.join(d, "node.log"), "w")
        p = subprocess.Popen(cmd, cwd=d, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        st["nodes"].append({"i": i, "rest": port, "p2p": port + 1000, "pid": p.pid, "dir": d})
        save_state(st)
        say(f"  node{i}: REST :{port}  P2P :{port + 1000}  pid {p.pid}  ({'mining' if i == 1 or a.mine_all else 'follower'})")
        if not wait(lambda: rest(port, "/node/info"), 40, what=f"node{i} REST"):
            say(f"  node{i} did not start, see {d}/node.log"); return 1
    if a.rust:
        rc = start_rust(st, a)
        if rc: return rc
    save_state(st)
    return 0


def start_rust(st, a):
    binp = rust_binary()
    if not binp:
        say("  the Rust node is not built: cd artcoin-rs && cargo build --release -p artcoin-node   (or run without --rust)"); return 1
    d = os.path.join(RUN, "rust"); os.makedirs(d, exist_ok=True)
    params = os.path.join(RUN, "params_testnet.json")
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "export_params.py"), params, "--profile", "testnet"],
                   check=True, stdout=subprocess.DEVNULL, env=dict(os.environ, ARTCOIN_NO_RUST="1"))
    os.environ["ARTCOIN_NO_RUST"] = "1"
    from artcoin.wallet.wallet import Wallet
    w = Wallet("rust-miner"); wf = os.path.join(d, "miner_wallet.json"); w.save(wf)
    status = os.path.join(d, "status.json")
    cmd = [binp, "--db", os.path.join(d, "chain.db"), "--params", params, "--testnet", "--listen", f"127.0.0.1:{RUST_P2P}",
           "--seed", f"127.0.0.1:{REST0 + 1000}", "--peers-file", os.path.join(d, "peers.json"), "--status-file", status,
           "--maintain-secs", "1", "--node-id", "RUST-LOCAL", "--mine", w.address, "--mine-max", str(a.rust_mine)]
    log = open(os.path.join(d, "node.log"), "w")
    p = subprocess.Popen(cmd, cwd=d, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    st["rust"] = {"pid": p.pid, "p2p": RUST_P2P, "status_file": status, "miner": w.address, "dir": d, "mine_max": a.rust_mine}
    save_state(st)
    say(f"  rust : P2P :{RUST_P2P}  pid {p.pid}  mining {a.rust_mine} blocks then following  ({binp})")
    if not wait(lambda: rust_status(st), 30, what="the Rust node status file"):
        say(f"  the Rust node did not start, see {d}/node.log"); return 1
    return 0


def cmd_down(a=None):
    st = load_state()
    pids = [n["pid"] for n in st["nodes"]] + ([st["rust"]["pid"]] if st.get("rust") else [])
    for pid in pids:
        try: os.killpg(pid, signal.SIGTERM)
        except OSError: pass
    time.sleep(1.0)
    for pid in pids:
        if alive(pid):
            try: os.killpg(pid, signal.SIGKILL)
            except OSError: pass
    if pids: say(f"stopped {len(pids)} process(es)")
    return 0


def cmd_clean(a):
    cmd_down(); shutil.rmtree(RUN, ignore_errors=True); say("removed local_testnet/run"); return 0


# ── observation ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def snapshot(st):
    """[(label, height, tip, state_hash, chain_id, peers)] for every running node"""
    rows = []
    for n in st["nodes"]:
        info, sh = rest(n["rest"], "/node/info"), rest(n["rest"], "/node/state_hash")
        if info and sh:
            rows.append((f"node{n['i']}", sh["height"], sh["tip"], sh["state_hash"], sh.get("chain_id") or info.get("chain_id"),
                         len(info.get("peers", [])) if isinstance(info.get("peers"), list) else info.get("peers")))
        else:
            rows.append((f"node{n['i']}", None, None, None, None, None))
    if st.get("rust"):
        r = rust_status(st)
        rows.append(("rust", r and r["height"], r and r["tip"], r and r["state_hash"], None, r and r["peers"]))
    return rows


def cmd_status(a=None):
    st = load_state()
    if not st["nodes"]: say("not running"); return 1
    say(f"{'node':7}{'height':>8}  {'tip':14}{'state hash':14}{'chain id':20}peers")
    for lab, h, tip, sh, cid, peers in snapshot(st):
        say(f"{lab:7}{str(h):>8}  {(tip or '-')[:12]:14}{(sh or '-')[:12]:14}{str(cid or '-'):20}{peers}")
    return 0


def converged(st, need_height=0):
    rows = snapshot(st)
    if any(r[1] is None for r in rows): return False
    return len({(r[1], r[2], r[3]) for r in rows}) == 1 and rows[0][1] >= need_height


def stop_mining(st):
    for n in st["nodes"]:
        rest(n["rest"], "/node/mine/stop")


def cmd_check(a=None):
    """Healthy = every node reachable on the expected chain id, all at the same height with the same tip and state hash."""
    import testnet_check as T
    from artcoin.core.testnet import TestnetConfig
    TestnetConfig.apply()          # the probe sends the hash of THIS process's constants: they must be the testnet's (else "wrong chain")
    st = load_state()
    expect = T.expected_chain_id(testnet=True)
    results = [(f"p2p node{n['i']}", T.probe_p2p(f"127.0.0.1:{n['p2p']}", expect, True)) for n in st["nodes"]]
    if st.get("rust"):
        results.append(("p2p rust", T.probe_p2p(f"127.0.0.1:{st['rust']['p2p']}", expect, True)))
    problems = T.evaluate(results, expect, 1000)
    rows = snapshot(st)
    for lab, h, tip, sh, cid, _ in rows:
        if h is None: problems.append(f"{lab}: no answer")
        if cid and cid != expect: problems.append(f"{lab}: chain id {cid}")
    live = [r for r in rows if r[1] is not None]
    if len({(r[1], r[2], r[3]) for r in live}) > 1:
        problems.append("nodes are not on the same height / tip / state hash right now (mining still running? try `status`)")
    say("expected chain id: " + expect)
    for lab, r in results:
        say(f"  {lab}: " + (f"height {r.get('height')} chain {r.get('chain_id')}" if r.get("ok") else r.get("error", "failed")))
    say("HEALTHY" if not problems else "PROBLEMS:\n  " + "\n  ".join(problems))
    return 0 if not problems else 1


def cmd_send(a):
    st = load_state()
    n1 = st["nodes"][0]
    os.environ["ARTCOIN_NO_RUST"] = "1"
    from artcoin.wallet.wallet import Wallet
    payee = st.get("payee")
    if not payee:
        w = Wallet("payee"); w.save(os.path.join(RUN, "payee_wallet.json")); payee = st["payee"] = w.address; save_state(st)
    wf = os.path.join(n1["dir"], "testnet_data", "miner_wallet.json")
    say(f"  node1 miner wallet -> payee {payee[:16]}... amount {a.amount} ART")
    p = subprocess.run([sys.executable, "cli.py", "send", "--testnet", "--wallet", wf, "--to", payee, "--amount", str(a.amount),
                        "--node", f"http://127.0.0.1:{n1['rest']}"], cwd=n1["dir"], capture_output=True, text=True)
    say("  " + (p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr.strip()[-200:]))
    if "✅" not in p.stdout and "submitted" not in p.stdout.lower() and "accepted" not in p.stdout.lower():
        return 1
    ok = wait(lambda: all((rest(n["rest"], f"/address/{payee}") or {}).get("balance", 0) > 0 for n in st["nodes"]), 90,
              what="the payee's balance on every node")
    say("  payee balance visible on every node" if ok else "  payee balance NOT visible everywhere")
    return 0 if ok else 1


# ── the scripted scenario ────────────────────────────────────────────────────────────────────────────────────────────────
def cmd_smoke(a):
    ok = True
    def step(title): say(f"\n== {title}")
    try:
        step(f"start {a.nodes} Python node(s)" + (" + the Rust node" if a.rust else ""))
        if cmd_up(argparse.Namespace(nodes=a.nodes, rust=False, mine_all=a.mine_all, rust_mine=0)): return 1
        st = load_state()
        step("wait for height >= 8 on every node (node1 mines, the others sync over P2P)")
        if not wait(lambda: converged(st, 8) or all((r[1] or 0) >= 8 for r in snapshot(st)), 120, what="height 8 everywhere"):
            ok = False
        cmd_status()
        if a.rust:
            step(f"start the Rust node: it syncs from node1, then mines {a.rust_mine} blocks of its own")
            if start_rust(st, a): return 1
            target = a.rust_mine
            wait(lambda: (rust_status(st) or {}).get("height", 0) >= 8, 60, what="the Rust node to sync")
        step("a signed transfer from node1's miner wallet, confirmed on every node")
        if cmd_send(argparse.Namespace(amount=2.5)): ok = False
        step("stop mining, wait until every node is on the same tip")
        stop_mining(st)
        time.sleep(2)
        if a.rust:
            wait(lambda: (rust_status(st) or {}).get("height", 0) > 0 and not alive_mining(st), 90, what="the Rust miner to finish")
        if not wait(lambda: converged(st), 90, what="all nodes on one tip"):
            ok = False
        cmd_status()
        if a.rust:
            miner = st["rust"]["miner"]
            bal = (rest(st["nodes"][1]["rest"] if len(st["nodes"]) > 1 else st["nodes"][0]["rest"], f"/address/{miner}") or {}).get("balance", 0)
            if a.mine_all:                       # four miners race: the fork choice may legitimately orphan all of the Rust node's blocks
                say(f"  the Rust miner's balance on a Python node: {bal}  ->  " + ("some Rust-mined blocks won the race" if bal > 0 else "its blocks lost the race (fine)"))
            else:
                say(f"  the Rust miner's balance on a Python node: {bal}  ->  " + ("its blocks are part of the Python chain" if bal > 0 else "NO Rust-mined block survived"))
                if bal <= 0: ok = False
        step("check: chain ids, probes, identical state hashes")
        if cmd_check(): ok = False
    finally:
        if not a.keep: cmd_down()
    say("\nSMOKE TEST: " + ("PASSED" if ok else "FAILED"))
    return 0 if ok else 1


def alive_mining(st):
    """the Rust miner is done when it has mined its quota (blocks by miner in its own chain are not tracked: wait for stable height)"""
    r1 = rust_status(st); time.sleep(3); r2 = rust_status(st)
    return not (r1 and r2 and r1["height"] == r2["height"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name in ("up", "smoke"):
        p = sp.add_parser(name)
        p.add_argument("--nodes", type=int, default=3); p.add_argument("--rust", action="store_true")
        p.add_argument("--rust-mine", type=int, default=3, help="blocks the Rust node mines before it only follows")
        p.add_argument("--mine-all", action="store_true", help="every Python node mines (races, forks, reorgs)")
        if name == "smoke": p.add_argument("--keep", action="store_true", help="leave the nodes running afterwards")
    sp.add_parser("status"); sp.add_parser("check"); sp.add_parser("down"); sp.add_parser("clean")
    p = sp.add_parser("send"); p.add_argument("--amount", type=float, default=2.0)
    a = ap.parse_args()
    return {"up": cmd_up, "smoke": cmd_smoke, "status": cmd_status, "check": cmd_check, "down": cmd_down, "clean": cmd_clean, "send": cmd_send}[a.cmd](a) or 0


if __name__ == "__main__":
    sys.exit(main())
