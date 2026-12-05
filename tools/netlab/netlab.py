import os, sys, time, json, subprocess, signal, urllib.request, shutil
HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.environ.get("PROJECT", os.path.abspath(os.path.join(HERE, "..", "..")))
BASE = os.environ.get("NETLAB_DIR", os.path.join(os.environ.get("TMPDIR", "/tmp"), "artcoin_netlab"))
os.makedirs(BASE, exist_ok=True)
procs = {}
def start(n, peers=(), mine=True, port_base=5100, extra=()):
    d = f"{BASE}/n{n}"; os.makedirs(f"{d}/testnet_data", exist_ok=True)
    for name, target in (("artcoin", f"{PROJECT}/artcoin"), ("cli.py", f"{PROJECT}/cli.py"), ("_lab_node.py", f"{HERE}/lab_node.py")):
        link = f"{d}/{name}"
        if os.path.lexists(link): os.remove(link)
        os.symlink(target, link)
    cmd = [sys.executable, os.environ.get("NODE_LAUNCHER", "cli.py"), "node", "--testnet", "--port", str(port_base + n)]
    for p in peers: cmd += ["--peer", p]
    if not mine: cmd.append("--no-mine")
    cmd += list(extra)
    log = open(f"{d}/log.txt", "ab")
    procs[n] = subprocess.Popen(cmd, cwd=d, stdout=log, stderr=log, env=dict(os.environ, PYTHONUNBUFFERED="1", ARTCOIN_P2P_DEBUG="1"))
    return procs[n]
def run_tool(args, name, cwd=None, stdin=None):
    """start a helper process (miner / attester); output goes to /tmp/net/<name>.log"""
    log = open(f"{BASE}/{name}.log", "ab")
    p = subprocess.Popen([sys.executable] + args, cwd=cwd or PROJECT, stdout=log, stderr=log,
                         stdin=subprocess.PIPE if stdin else None, env=dict(os.environ, PYTHONUNBUFFERED="1"))
    procs[name] = p
    if stdin: p.stdin.write(stdin.encode()); p.stdin.flush()
    return p
def kill(n):
    p = procs.get(n)
    if p and p.poll() is None:
        p.send_signal(signal.SIGKILL); p.wait()   # SIGKILL = a crash, not a graceful shutdown
def get(n, path, port_base=5100, timeout=3):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port_base+n}{path}", timeout=timeout) as r: return json.load(r)
    except Exception: return None
def tip(n):
    c = get(n, "/chain?size=1")
    if not c: return None
    b = (c.get("blocks") or c.get("chain"))[-1]
    return b["index"], b["hash"][:10]
def peers(n):
    s = get(n, "/node/p2p")
    return s["connected_count"] if s else "?"
def report(label, nodes):
    row = []
    for n in nodes:
        t = tip(n); row.append(f"n{n}: " + (f"#{t[0]} {t[1]} peers={peers(n)}" if t else "DOWN"))
    print(f"{label:34s} | " + " | ".join(row), flush=True)
def stop_all():
    for n in list(procs): kill(n)
def wipe():
    shutil.rmtree(BASE + "/n1", ignore_errors=True); shutil.rmtree(BASE + "/n2", ignore_errors=True); shutil.rmtree(BASE + "/n3", ignore_errors=True)
