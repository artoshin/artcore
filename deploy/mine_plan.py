#!/usr/bin/env python3
"""Runs the standalone miner through a list of addresses, one after the other.

The plan is a text file, one step per line; `#` starts a comment:

    ART1…  until-block 1000      mine to this address until the chain has block 1000
    ART1…  artnfts 22            … until this address owns 22 ArtNFTs
    ART1…  forever               the last step

Only addresses are needed, no keys. A finished step stays finished (the ArtNFTs may be burned or locked later): finished
steps are kept in the state file, so the plan goes on where it was after a restart, and later steps can be edited.

  mine_plan.py --plan /etc/artcoin/mining_plan --state DIR/mining_plan.done --node URL[,URL] [--workers N] [--check]
"""
import argparse
import os
import signal
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
MINER = os.path.join(ROOT, "artcoin", "miner", "standalone.py")


def parse(text):
    """[(address, rule, number)]; ValueError names the line that is wrong."""
    from artcoin.core.security import is_valid_address
    steps = []
    for n, line in enumerate(text.splitlines(), 1):
        w = line.split("#", 1)[0].split()
        if not w:
            continue
        if not is_valid_address(w[0]):
            raise ValueError(f"line {n}: {w[0]} is not a valid ART1 address (a typo?)")
        if w[1:] == ["forever"]:
            steps.append((w[0], "forever", 0))
        elif len(w) == 3 and w[1] in ("until-block", "artnfts") and w[2].isdigit() and int(w[2]) > 0:
            steps.append((w[0], w[1], int(w[2])))
        else:
            raise ValueError(f"line {n}: expected `until-block N`, `artnfts N` or `forever` after the address")
    if not steps:
        raise ValueError("the plan is empty")
    if any(s[1] == "forever" for s in steps[:-1]) or steps[-1][1] != "forever":
        raise ValueError("the last step, and only the last, must be `forever`")
    if len(set(steps)) != len(steps):
        raise ValueError("the same step is listed twice")
    return steps


def key(step):
    return " ".join(str(x) for x in step)


def reached(step, ask):
    """Is this step's goal reached? `ask(path)` reads the node."""
    addr, rule, n = step
    if rule == "until-block":
        return int(ask("/stats")["height"]) >= n
    if rule == "artnfts":
        return int(ask(f"/address/{addr}?nft_limit=1")["nft_count"]) >= n
    return False


def current(steps, done, ask):
    """(the step to mine now, steps that were finished just now)."""
    new = []
    for s in steps:
        if key(s) in done:
            continue
        if reached(s, ask):
            new.append(s); continue
        return s, new
    raise AssertionError("a plan ends with `forever`")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Mine to a list of addresses, one after the other")
    ap.add_argument("--plan", required=True); ap.add_argument("--state", required=True); ap.add_argument("--node", required=True)
    ap.add_argument("--workers", default="1"); ap.add_argument("--check", action="store_true", help="only check the plan file")
    ap.add_argument("--interval", type=float, default=15)
    a = ap.parse_args(argv)
    try:
        steps = parse(open(a.plan, encoding="utf-8").read())
    except (OSError, ValueError) as e:
        print(f"mining plan {a.plan}: {e}", flush=True); return 2
    if a.check:
        for s in steps: print("  " + key(s).replace(" 0", "") if s[1] == "forever" else "  " + key(s))
        return 0
    import requests

    def ask(path):
        err = None
        for u in a.node.split(","):
            try:
                r = requests.get(u.rstrip("/") + path, timeout=10); r.raise_for_status(); return r.json()
            except Exception as e:
                err = e
        raise err
    done = set(open(a.state, encoding="utf-8").read().splitlines()) if os.path.exists(a.state) else set()
    child, mining = None, None

    def stop(*_):
        if child and child.poll() is None:
            child.send_signal(signal.SIGINT)
            try: child.wait(15)
            except subprocess.TimeoutExpired: child.kill(); child.wait()
    signal.signal(signal.SIGTERM, lambda *_: (stop(), sys.exit(0)))
    try:
        while True:
            try:
                step, new = current(steps, done, ask)
            except Exception as e:
                print(f"  plan: the node does not answer ({type(e).__name__}); asking again", flush=True)
                time.sleep(a.interval); continue
            for s in new:
                done.add(key(s))
                with open(a.state, "a", encoding="utf-8") as f: f.write(key(s) + "\n")
                print(f"  plan: finished {key(s)}", flush=True)
            if step != mining or child.poll() is not None:
                stop()
                print(f"  plan: step {steps.index(step) + 1} of {len(steps)}: {key(step)}", flush=True)
                child = subprocess.Popen([sys.executable, "-u", MINER, "--address", step[0], "--node", a.node, "--workers", a.workers])
                mining = step
            time.sleep(a.interval)
    except KeyboardInterrupt:
        stop(); return 0


if __name__ == "__main__":
    sys.exit(main())
