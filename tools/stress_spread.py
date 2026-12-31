#!/usr/bin/env python3
"""Testnet stress test: many senders pay many recipients at the same time.

    python3 tools/stress_spread.py --funder ~/artcoin/wallets/miner1.json \
        --nodes http://localhost:5001,http://localhost:5002,http://localhost:5003 \
        --senders 300 --recipients 1000 --amount 0.01 --out ~/artcoin/stress

Phases (each one is skipped when it is already done, so the same command can simply be run again):
  1. create  -- `--senders` sender wallets and `--recipients` recipient wallets in `--out` (files are never overwritten).
  2. fund    -- the funder sends each sender enough ART for its share of the transfers (25 unconfirmed at a time,
                the node's per-sender limit), waiting for the chain to confirm each batch.
  3. blast   -- every sender pays its recipients `--amount` ART. All transactions are signed first, then submitted
                in parallel: each sender's transactions go to one node, in nonce order; senders are spread over
                all `--nodes`. Then the blocks are watched until every transfer is confirmed.
  4. report  -- submission time and rate, time until the last confirmation, transactions per block, rejections.
                Also written to `<out>/report.json`.

Limits that shape the result (testnet): POST /tx/receive accepts 100 requests per minute per client IP on each node
(stay under it with `--rate`, per node), at most 25 unconfirmed transfers per sender, a mempool of 500 transactions,
blocks every ~10 s. The wallet files hold unencrypted private keys (testnet only): `--out` is created with mode 700.
Use `--blast-only` to repeat phase 3 with the same wallets (the senders must still have ART).
"""
import argparse
import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.getcwd())

from artcoin.core.models import Transaction                              # noqa: E402
from artcoin.core.units import art_to_artoshi, artoshi_to_str           # noqa: E402
from artcoin.wallet.wallet import Wallet                                # noqa: E402

FEE_ALLOWANCE = 10_000          # artoshi per transfer set aside when funding (a transfer costs about 3,600)


def http(method, url, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


class Pacer:
    """At most `per_minute` calls in any 60 s window (thread-safe)."""

    def __init__(self, per_minute):
        self.per_minute, self.stamps, self.lock = per_minute, deque(), threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = time.time()
                while self.stamps and now - self.stamps[0] > 60:
                    self.stamps.popleft()
                if len(self.stamps) < self.per_minute:
                    self.stamps.append(now)
                    return
                delay = 60 - (now - self.stamps[0]) + 0.05
            time.sleep(max(0.05, delay))


def address_info(base, addr):
    for _ in range(10):
        st, info = http("GET", f"{base}/address/{addr}")
        if st == 200 and "nonce" in info:
            return info
        time.sleep(10 if st == 429 else 2)
    raise SystemExit(f"Cannot read {addr} from {base}. Is the node running?")


def height(base):
    st, s = http("GET", f"{base}/stats")
    return s.get("height", -1) if st == 200 else -1


def build_tx(w, info, nonce, to, amount_art):
    chain = SimpleNamespace(account_nonces=defaultdict(int, {w.address: info["nonce"]}),
                            chain_id=info.get("chain_id", ""), next_nonce=lambda _a: nonce)
    tx = w.create_tx(chain, to, amount_art)
    min_fee = tx.calc_min_fee()
    if tx.fee < min_fee:
        tx = w.create_tx(chain, to, amount_art, fee=str((min_fee + 100) / 10 ** 8))
    return tx


# -- 1. wallets ------------------------------------------------------------------------------------------------------

def make_wallets(folder, prefix, count):
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    for i in range(1, count + 1):
        path = os.path.join(folder, f"{prefix}_{i:04d}.json")
        if not os.path.exists(path):
            Wallet(f"{prefix}-{i:04d}").save(path)
            os.chmod(path, 0o600)
    paths = [os.path.join(folder, f"{prefix}_{i:04d}.json") for i in range(1, count + 1)]
    return paths


def addr_of(path):
    with open(path) as f:
        return json.load(f)["address"]


# -- 2. funding ------------------------------------------------------------------------------------------------------

def fund(base, funder_path, passphrase, senders, per_sender_art, pacer, out):
    w = Wallet.load(funder_path, passphrase or "")
    want = art_to_artoshi(per_sender_art)
    funded_path = os.path.join(out, "funded.json")
    funded = set(json.load(open(funded_path))) if os.path.exists(funded_path) else set()
    todo = [a for a in map(addr_of, senders) if a not in funded]
    if not todo:
        print("All senders are funded already.")
        return
    info = address_info(base, w.address)
    need = len(todo) * (want + FEE_ALLOWANCE)
    print(f"Funder {w.address}\n  spendable {artoshi_to_str(info.get('balance', 0))} ART, "
          f"sending {len(todo)} x {per_sender_art} ART (about {artoshi_to_str(need)} ART with fees)")
    if info.get("balance", 0) < need:
        raise SystemExit("The funder does not have enough spendable ART.")
    t0 = time.time()
    done = 0
    while todo:
        info = address_info(base, w.address)
        nxt = info.get("next_nonce", info["nonce"] + 1)
        room = 25 - max(0, nxt - info["nonce"] - 1)
        if room <= 0:
            time.sleep(2)
            continue
        batch = todo[:room]
        sent = 0
        for j, to in enumerate(batch):
            pacer.wait()
            st, r = http("POST", f"{base}/tx/receive", build_tx(w, info, nxt + j, to, per_sender_art).to_dict())
            if st == 429:
                time.sleep(15)
                break
            if not r.get("ok"):
                print(f"  refused: {r.get('msg') or r.get('error') or r}")
                break
            sent += 1
        if not sent:
            time.sleep(5)
            continue
        last = nxt + sent - 1
        end = time.time() + 300
        while time.time() < end and address_info(base, w.address)["nonce"] < last:
            time.sleep(2)
        funded.update(todo[:sent])
        with open(funded_path, "w") as f:
            json.dump(sorted(funded), f)
        todo = todo[sent:]
        done += sent
        print(f"  funded {done} senders ({len(todo)} left, {time.time() - t0:.0f}s)", flush=True)
    print(f"Funding done in {time.time() - t0:.0f}s.")


# -- 3. blast --------------------------------------------------------------------------------------------------------

def blast(nodes, senders, recipients, amount_art, rate, threads_per_node, out):
    n_s = len(senders)
    plan = defaultdict(list)                      # sender index -> recipient addresses
    for i, r in enumerate(recipients):
        plan[i % n_s].append(r)
    print(f"Signing {len(recipients)} transfers from {n_s} senders ...", flush=True)
    jobs = []                                     # (node, [tx, ...]) one entry per sender, txs in nonce order
    readers = {n: Pacer(150) for n in nodes}       # GET /address: stay under the node's general limit (200/min)
    for si, path in enumerate(senders):
        if not plan[si]:
            continue
        w = Wallet.load(path, "")
        node = nodes[si % len(nodes)]
        readers[node].wait()
        info = address_info(node, w.address)
        nxt = info.get("next_nonce", info["nonce"] + 1)
        txs = [build_tx(w, info, nxt + k, to, amount_art) for k, to in enumerate(plan[si])]
        jobs.append((nodes[si % len(nodes)], txs))
        if si % 50 == 49:
            print(f"  signed for {si + 1}/{n_s} senders", flush=True)
    wanted = {tx.tx_hash(): None for _, txs in jobs for tx in txs}
    pacers = {n: Pacer(rate) for n in nodes}
    results = {"ok": 0, "rejected": defaultdict(int)}
    lock = threading.Lock()
    h0 = height(nodes[0])

    def run(job):
        node, txs = job
        for tx in txs:
            for attempt in range(6):
                pacers[node].wait()
                st, r = http("POST", f"{node}/tx/receive", tx.to_dict())
                if st == 429:
                    time.sleep(5)
                    continue
                with lock:
                    if r.get("ok"):
                        results["ok"] += 1
                    else:
                        results["rejected"][str(r.get("msg") or r.get("error") or st)[:80]] += 1
                        wanted.pop(tx.tx_hash(), None)
                break
            if not r.get("ok"):
                return                            # later nonces of this sender would only be refused too

    print(f"Submitting to {len(nodes)} node(s), {rate}/min per node ...", flush=True)
    t_start = time.time()
    with ThreadPoolExecutor(max_workers=threads_per_node * len(nodes)) as ex:
        list(ex.map(run, jobs))
    t_sent = time.time()
    print(f"  submitted {results['ok']} in {t_sent - t_start:.1f}s ({results['ok'] / max(0.1, t_sent - t_start) * 60:.0f}/min); "
          f"rejected {sum(results['rejected'].values())}", flush=True)

    # watch the blocks
    watch = nodes[-1]
    per_block, confirmed, seen_h = {}, {}, h0
    t_deadline = time.time() + 600
    while len(confirmed) < len(wanted) and time.time() < t_deadline:
        tip = height(watch)
        while seen_h < tip:
            seen_h += 1
            st, b = http("GET", f"{watch}/block/{seen_h}")
            if st != 200:
                seen_h -= 1
                break
            mine = 0
            for d in b.get("transactions", []):
                try:
                    hsh = Transaction.from_dict(d).tx_hash()
                except Exception:
                    continue
                if hsh in wanted and hsh not in confirmed:
                    confirmed[hsh] = time.time()
                    mine += 1
            per_block[seen_h] = {"ours": mine, "all": len(b.get("transactions", []))}
            if mine:
                print(f"  block {seen_h}: {mine} of ours ({per_block[seen_h]['all']} tx in the block); "
                      f"confirmed {len(confirmed)}/{len(wanted)}", flush=True)
        time.sleep(2)
    t_done = max(confirmed.values()) if confirmed else time.time()
    blocks_used = [h for h, v in per_block.items() if v["ours"]]
    report = {
        "senders": n_s, "transfers_signed": sum(len(t) for _, t in jobs), "amount_art": str(amount_art),
        "nodes": nodes, "rate_per_node_per_min": rate,
        "accepted": results["ok"], "rejected": dict(results["rejected"]),
        "submit_seconds": round(t_sent - t_start, 1),
        "submit_rate_per_min": round(results["ok"] / max(0.1, t_sent - t_start) * 60),
        "confirmed": len(confirmed), "seconds_until_last_confirmation": round(t_done - t_start, 1),
        "blocks_with_our_tx": len(blocks_used),
        "max_ours_in_one_block": max((per_block[h]["ours"] for h in blocks_used), default=0),
        "max_tx_in_one_block": max((v["all"] for v in per_block.values()), default=0),
        "first_block": min(blocks_used, default=None), "last_block": max(blocks_used, default=None),
    }
    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(report, f, indent=1)
    print("\n== report ==")
    for k, v in report.items():
        print(f"  {k}: {v}")
    if len(confirmed) < len(wanted):
        print(f"  NOTE: {len(wanted) - len(confirmed)} accepted transfers were not confirmed within 10 minutes")


def main():
    p = argparse.ArgumentParser(description="Testnet stress test: many senders pay many recipients at once.")
    p.add_argument("--funder", help="wallet that funds the senders (needed unless --blast-only)")
    p.add_argument("--passphrase", default="")
    p.add_argument("--nodes", default="http://localhost:5001", help="comma separated node URLs")
    p.add_argument("--senders", type=int, default=300)
    p.add_argument("--recipients", type=int, default=1000)
    p.add_argument("--amount", default="0.01", help="ART per transfer")
    p.add_argument("--rate", type=int, default=95, help="submissions per minute per node (node limit: 100)")
    p.add_argument("--threads", type=int, default=4, help="parallel submitters per node")
    p.add_argument("--out", default=os.path.expanduser("~/artcoin/stress"))
    p.add_argument("--blast-only", action="store_true")
    a = p.parse_args()
    nodes = [n.strip().rstrip("/") for n in a.nodes.split(",") if n.strip()]
    out = os.path.expanduser(a.out)
    t = time.time()
    senders = make_wallets(os.path.join(out, "senders"), "s", a.senders)
    recipients = [addr_of(x) for x in make_wallets(os.path.join(out, "recipients"), "r", a.recipients)]
    print(f"{len(senders)} senders and {len(recipients)} recipients ready in {out} ({time.time() - t:.0f}s)")
    per_sender = math.ceil(a.recipients / a.senders)
    if not a.blast_only:
        if not a.funder:
            raise SystemExit("--funder is required (or use --blast-only)")
        fund_art = (art_to_artoshi(a.amount) + FEE_ALLOWANCE) * per_sender
        fund(nodes[0], os.path.expanduser(a.funder), a.passphrase, senders, artoshi_to_str(fund_art),
             Pacer(a.rate), out)
    blast(nodes, senders, recipients, a.amount, a.rate, a.threads, out)


if __name__ == "__main__":
    main()
