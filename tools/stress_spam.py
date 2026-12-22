#!/usr/bin/env python3
"""Spam test on a RUNNING testnet: many addresses flood the mempool with transfers while an ordinary user keeps paying.

What it answers: does the node keep answering while the mempool is full, how high does the minimum fee climb (a busy
mempool asks 2x the minimum at 60 % full, then 4x, 8x, 16x, and 32x when full), does an ordinary payment that pays what
the wallet quotes still get in, and how many blocks does the mempool take to drain once the spam stops.

    cd ~/artcoin && venv/bin/python tools/stress_spam.py --wallet wallets/miner1.json --plan
    cd ~/artcoin && venv/bin/python tools/stress_spam.py --wallet wallets/miner1.json --count 300 --minutes 10 \\
        --compare https://seed1.artcoin.network --spam-nodes http://localhost:5001,https://seed1.artcoin.network

Phases (default all; a finished phase is not run again, --redo PHASE runs it again):
  preflight  node, chain, funder balance and the ART budget (asks before spending unless --yes)
  wallets    --count throw-away spam wallets (<out>/wallets.json, mode 600, PRIVATE KEYS in clear text: testnet only)
  fund       funder -> hubs -> every wallet (art_multisend, 100 outputs per transaction), --amount ART each
  spam       for --minutes: --threads workers send transfers between the spam wallets, each wallet keeping up to 25
             unconfirmed. --attacker cheap: always the normal minimum fee (refused once the mempool is busy);
             --attacker pay: pays what the node asks, up to --max-mult x the minimum. Meanwhile the funder sends an
             ordinary payment every --user-every seconds with the fee the node quotes (/fee "medium"), and a monitor
             reads /fee, /mempool, /chainlock every 2 s and times /stats (no answer within 10 s = NO ANSWER).
             After the spam: monitoring goes on until the mempool is below 5 % (or --drain-minutes)
             --doublespend N: every N seconds one of 10 reserved wallets sends two transactions with the SAME nonce to two
             different nodes at once (the attacker of testnet 3, 19 December: validators that promised the losing one used
             to stop attesting for MAX_REORG_DEPTH blocks; rules v13 lets them go on). Needs two --spam-nodes.
  report     <out>/report.md, report.json, samples.csv (the monitor), user.csv (the ordinary payments)

The testnet mempool holds 500 transactions (mainnet 5,000): the fill percentages, not the counts, are what carry over.
Raise the node's limits for the run: ARTCOIN_TX_RATE="100000 per minute" ARTCOIN_READ_RATE="100000 per minute".
"""
import argparse
import csv
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
os.environ.setdefault("ARTCOIN_NO_RUST", "1")

from stress_assets import Node, art, ARTOSHI, BATCH  # noqa: E402

PHASES = ["preflight", "wallets", "fund", "spam", "report"]
QUEUE = 25


def now():
    return time.time()


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def http(url, data=None, timeout=10):
    """(status, json body or {}, seconds)."""
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    t0 = now()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}"), now() - t0
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}"), now() - t0
        except Exception:
            return e.code, {}, now() - t0
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"[:120]}, now() - t0


class SpamStress:
    def __init__(self, a):
        self.a = a
        self.out = os.path.expanduser(a.out)
        os.makedirs(self.out, mode=0o700, exist_ok=True)
        self.node = Node(a.node, a.rate, a.verbose, a.get_rate)
        self.s = self.node.s
        self.rng = random.Random(a.seed)
        self.state_path = os.path.join(self.out, "state.json")
        self.state = json.load(open(self.state_path)) if os.path.exists(self.state_path) else {"done": []}
        self.funder = self.s.load_wallet(os.path.expanduser(a.wallet)) if a.wallet else None
        self.wallets, self.hubs = [], []

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def need_each(self):
        return int(round(self.a.amount * ARTOSHI))

    # ------------------------------------------------------------------ phases
    def ph_preflight(self):
        st = self.node.get("/stats")
        fee = self.node.get("/fee")
        if "min_multiplier" not in (fee or {}):
            raise SystemExit("this node does not raise the fee when its mempool is busy: update it first (release50+)")
        if self.funder is None:
            raise SystemExit("--wallet (the funder) is required")
        need = self.need_each() * self.a.count + ARTOSHI
        have = int(self.node.account(self.funder["address"]).get("balance", 0))
        print(f"  node {self.a.node}: height {st.get('height')}, mempool max {fee.get('mempool_max')}")
        print(f"  funder {self.funder['address'][:16]}...: {art(have)}; this run sends out {art(need)} + fees")
        if have < need * 1.02:
            raise SystemExit("the funder does not have enough ART: lower --count or --amount")
        self.state["preflight"] = {"height": st.get("height"), "mempool_max": fee.get("mempool_max"), "time": now()}

    def load_wallets(self):
        path = os.path.join(self.out, "wallets.json")
        if os.path.exists(path):
            d = json.load(open(path))
            self.wallets, self.hubs = d["wallets"], d["hubs"]
        return len(self.wallets) >= self.a.count

    def ph_wallets(self):
        from artcoin.wallet.wallet import Wallet
        self.load_wallets()
        while len(self.wallets) < self.a.count:
            w = Wallet(f"spam-{len(self.wallets) + 1}")
            self.wallets.append({"address": w.address, "private_key_hex": w.private_key_hex, "public_key_hex": w.public_key_hex})
        n_hubs = (len(self.wallets) + BATCH - 1) // BATCH
        while len(self.hubs) < n_hubs:
            w = Wallet(f"spam-hub-{len(self.hubs) + 1}")
            self.hubs.append({"address": w.address, "private_key_hex": w.private_key_hex, "public_key_hex": w.public_key_hex})
        path = os.path.join(self.out, "wallets.json")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"wallets": self.wallets, "hubs": self.hubs}, f)
        print(f"  {len(self.wallets)} wallets, {len(self.hubs)} hubs in {path}")
        if not self.a.yes:
            ans = input(f"  The funder will send out {art(self.need_each() * len(self.wallets))} (+ fees). Continue? [y/N] ")
            if ans.strip().lower() != "y":
                raise SystemExit("stopped")

    def ph_fund(self):
        self.load_wallets()
        each = self.need_each()
        groups = [self.wallets[i:i + BATCH] for i in range(0, len(self.wallets), BATCH)]
        hub_need = [each * len(g) + ARTOSHI // 50 for g in groups]
        outs = [{"to": h["address"], "amount": n} for h, n in zip(self.hubs, hub_need)]
        for i in range(0, len(outs), BATCH):
            chunk = outs[i:i + BATCH]
            self.node.send(self.funder, "art_multisend", {"outputs": chunk}, sum(o["amount"] for o in chunk), label="fund:hubs")
        self.node.wait_all("funder -> hubs", timeout=self.a.wait_timeout)
        for hub, g in zip(self.hubs, groups):
            o = [{"to": w["address"], "amount": each} for w in g]
            self.node.send(hub, "art_multisend", {"outputs": o}, sum(x["amount"] for x in o), label="fund:wallets")
        self.node.wait_all("hubs -> wallets", timeout=self.a.wait_timeout)
        print(f"  {len(self.wallets)} wallets hold {art(each)} each")

    def ph_spam(self):
        a = self.a
        self.load_wallets()
        W = self.wallets
        chain_id = self.node.account(W[0]["address"]).get("chain_id", "")
        nodes = [x.strip().rstrip("/") for x in (a.spam_nodes or a.node).split(",") if x.strip()]
        base = a.node.rstrip("/")
        stop_spam, stop_all, settle, user_reset = threading.Event(), threading.Event(), threading.Event(), threading.Event()
        lock = threading.Lock()
        cur = {"mult": 1}
        samples, users, answers = [], [], Counter()
        sent_ok = {"n": 0, "fees": 0}
        nonce = {}
        reserved = W[-10:] if a.doublespend else []
        W_spam = W[:-10] if a.doublespend else W
        doubles = []

        def monitor():
            while not stop_all.is_set():
                t0 = now()
                code, st, dt = http(base + "/stats", timeout=10)
                _, fee, _ = http(base + "/fee?size=440", timeout=10)
                _, cl, _ = http(base + "/chainlock", timeout=10)
                tips = []
                for n in nodes if len(nodes) > 1 else []:          # every node the spam goes to: do they stay together?
                    c2, s2, _ = http(n + "/chainlock", timeout=10)
                    tips.append(s2.get("tip") if c2 == 200 else None)
                row = {"t": round(t0 - T0, 1), "answer_s": round(dt, 2), "no_answer": int(code != 200),
                       "height": st.get("height"), "mempool": fee.get("mempool_size"), "fill_pct": fee.get("mempool_fill_pct"),
                       "min_mult": fee.get("min_multiplier"), "medium_fee": (fee.get("medium_priority") or {}).get("total_fee"),
                       "cl_lag": (cl.get("tip", 0) - cl.get("locked_height", 0)) if cl.get("enabled") else None,
                       "tips": "/".join("-" if x is None else str(x) for x in tips),
                       "tip_gap": (max(x for x in tips if x is not None) - min(x for x in tips if x is not None))
                                  if tips and None not in tips else (None if not tips else -1),
                       "phase": "spam" if not stop_spam.is_set() else ("drain" if not settle.is_set() else "after"),
                       "spam": int(not stop_spam.is_set())}
                if row["min_mult"]:
                    cur["mult"] = int(row["min_mult"])
                samples.append(row)
                if len(samples) % 15 == 0:
                    print(f"    t={row['t']:>5}s  mempool {row['mempool']} ({row['fill_pct']}%)  fee x{row['min_mult']}  "
                          f"stats {row['answer_s']} s  ChainLock lag {row['cl_lag']}  accepted {sent_ok['n']}"
                          + (f"  tips {row['tips']}" if tips else ""))
                stop_all.wait(2)

        def user():
            """An ordinary payment with the fee the node quotes, every --user-every seconds, while the spam lasts. It does NOT
            wait for the last one to be mined (it used to, and sent 2 payments in 10 minutes); track_users follows them."""
            to = W[0]["address"]
            n = None
            while not stop_spam.is_set():
                _, fee, _ = http(base + "/fee?size=440")
                f = int((fee.get("medium_priority") or {}).get("total_fee") or 0)
                if n is None or user_reset.is_set():
                    user_reset.clear()
                    n = int(self.node.account(self.funder["address"]).get("next_nonce") or 1)
                t = self.s.build_action(self.funder, chain_id, int(n), "transfer", to, 10_000, "")
                t["fee"] = max(t["fee"], f)
                t.pop("signature", None)
                t["signature"] = self.s.sign_message(self.funder["private_key_hex"], self.s.tx_hash_of(t))
                h = self.s.tx_hash_of(t)
                t0 = now()
                code, r, _ = http(base + "/tx/receive", t, timeout=20)
                rec = {"t": round(t0 - T0, 1), "fee": t["fee"], "mult": fee.get("min_multiplier"), "ok": bool(r.get("ok")),
                       "why": "" if r.get("ok") else str(r.get("msg") or r.get("error") or code)[:100],
                       "block_after_s": None, "dropped": 0, "spam": int(not stop_spam.is_set()), "hash": h, "_t0": t0}
                users.append(rec)
                if rec["ok"]:
                    n += 1
                elif "nonce" in rec["why"].lower():
                    user_reset.set()
                stop_spam.wait(max(0, a.user_every - (now() - t0)))

        def track_users():
            """Follow every accepted ordinary payment to its block -- or to "dropped" (a better-paying one took its place)."""
            while not stop_all.is_set():
                for rec in [x for x in users if x["ok"] and x["block_after_s"] is None and not x["dropped"]]:
                    _, d, _ = http(base + "/tx/" + rec["hash"])
                    if d.get("block_idx") is not None or d.get("status") == "confirmed":
                        rec["block_after_s"] = round(now() - rec["_t0"], 1)
                    elif d.get("status") == "dropped":
                        rec["dropped"] = 1
                        user_reset.set()                  # its nonce is free again
                stop_all.wait(3)

        def doublespender():
            """Two transactions for one (sender, nonce), to two nodes at the same moment."""
            k = 0
            while not stop_spam.is_set():
                stop_spam.wait(a.doublespend)
                if stop_spam.is_set() or len(nodes) < 2:
                    break
                w = reserved[k % len(reserved)]
                k += 1
                n = int(self.node.account(w["address"]).get("next_nonce", 1))
                pair = []
                for to in (W[0]["address"], W[1]["address"]):
                    t = self.s.build_action(w, chain_id, n, "transfer", to, 10_000, "")
                    t["fee"] = t["fee"] * max(1, min(cur["mult"], a.max_mult))
                    t.pop("signature", None)
                    t["signature"] = self.s.sign_message(w["private_key_hex"], self.s.tx_hash_of(t))
                    pair.append(t)
                res = [None, None]
                ths = [threading.Thread(target=lambda j=j: res.__setitem__(j, http(nodes[j] + "/tx/receive", pair[j], timeout=20)))
                       for j in range(2)]
                for x in ths:
                    x.start()
                for x in ths:
                    x.join()
                doubles.append({"t": round(now() - T0, 1), "sender": w["address"], "nonce": n,
                                "a_ok": bool((res[0] or (0, {}))[1].get("ok")), "b_ok": bool((res[1] or (0, {}))[1].get("ok"))})

        retry = {}

        def worker(k):
            mine = W_spam[k::a.threads]
            i = 0
            while not stop_spam.is_set():
                w = mine[i % len(mine)]
                i += 1
                addr = w["address"]
                if addr not in nonce:
                    nonce[addr] = int(self.node.account(addr).get("next_nonce", 1))
                # an answer that never came may still have been accepted: send the SAME transaction again, to the same
                # node, never a different one for that nonce (that is a double spend; --doublespend makes those on purpose)
                t = retry.pop(addr, None)
                if t is None:
                    to = W_spam[self.rng.randrange(len(W_spam))]["address"]
                    t = self.s.build_action(w, chain_id, nonce[addr], "transfer", to, 10_000, "")
                    mult = 1 if a.attacker == "cheap" else min(cur["mult"], a.max_mult)
                    if mult > 1:
                        t["fee"] = t["fee"] * mult
                        t.pop("signature", None)
                        t["signature"] = self.s.sign_message(w["private_key_hex"], self.s.tx_hash_of(t))
                target = nodes[W_spam.index(w) % len(nodes)] if len(nodes) > 1 else nodes[0]   # each wallet keeps its node
                code, r, _ = http(target + "/tx/receive", t, timeout=20)
                if code == 0 or code >= 500:
                    retry[addr] = t
                msg = "accepted" if r.get("ok") else ("HTTP 429 rate limit" if code == 429 else str(r.get("msg") or r.get("error") or code))
                key = msg.split("(")[0].split(":")[0].strip()[:60]
                with lock:
                    answers[key] += 1
                    if r.get("ok"):
                        sent_ok["n"] += 1
                        sent_ok["fees"] += t["fee"]
                if r.get("ok") or "Duplicate" in msg:     # (a retry of one the node had taken)
                    nonce[addr] += 1
                elif "Invalid nonce" in msg and "expected" in msg:
                    try:
                        nonce[addr] = int(msg.rsplit("expected", 1)[1].strip(" )"))
                    except ValueError:
                        nonce.pop(addr, None)
                elif "Too many unconfirmed" in msg or "busy" in msg or "Mempool full" in msg or code in (0, 429):
                    time.sleep(0.2)

        T0 = now()
        th = [threading.Thread(target=monitor, daemon=True), threading.Thread(target=user, daemon=True),
              threading.Thread(target=track_users, daemon=True)]
        th += [threading.Thread(target=worker, args=(k,), daemon=True) for k in range(a.threads)]
        if a.doublespend:
            th.append(threading.Thread(target=doublespender, daemon=True))
        print(f"  spamming for {a.minutes} min with {len(W)} wallets, {a.threads} threads, attacker {a.attacker}"
              f"{' (up to x' + str(a.max_mult) + ')' if a.attacker == 'pay' else ''}, to {', '.join(nodes)}")
        for t in th:
            t.start()
        time.sleep(a.minutes * 60)
        stop_spam.set()
        t_stop = now()
        print("  spam stopped; waiting for the mempool to drain ...")
        h_stop = (samples[-1] if samples else {}).get("height") or 0
        drained = False
        while now() - t_stop < a.drain_minutes * 60:
            time.sleep(4)
            last = samples[-1] if samples else {}
            if last.get("fill_pct") is not None and last["fill_pct"] < 5:
                drained = True
                break
        t_drained = now()
        # After the spam: ChainLock and the nodes must come back together by themselves (testnet 3, 19 December: the test
        # stopped watching here and passed, while ChainLock stalled for 40 minutes and the seed had lost its link)
        settle.set()
        if a.settle_minutes > 0:
            print(f"  drained; watching ChainLock and the nodes for {a.settle_minutes} more min ...")
            stop_all.wait(a.settle_minutes * 60)
        stop_all.set()
        time.sleep(3)
        last = samples[-1] if samples else {}
        for x in users:
            x.pop("_t0", None)
        self.state["spam"] = {"samples": samples, "users": users, "settle_seconds": round(now() - t_drained), "doubles": doubles, "answers": dict(answers), "accepted": sent_ok["n"],
                              "fees_paid": sent_ok["fees"], "spam_seconds": round(t_stop - T0), "drain_seconds": round(now() - t_stop),
                              "drain_blocks": (last.get("height") or 0) - h_stop, "drained": drained}

    def ph_report(self):
        d = self.state.get("spam")
        if not d:
            print("  no spam phase recorded")
            return
        S, U = d["samples"], d["users"]
        during = [x for x in S if x["spam"]]
        fills = [x["fill_pct"] for x in during if x["fill_pct"] is not None]
        mults = [x["min_mult"] for x in during if x["min_mult"]]
        ans = [x["answer_s"] for x in S if not x["no_answer"]]
        lags = [x["cl_lag"] for x in S if x["cl_lag"] is not None]
        u_spam = [x for x in U if x["spam"]]
        u_ok = [x for x in u_spam if x["ok"]]
        u_conf = [x["block_after_s"] for x in u_ok if x["block_after_s"] is not None]
        u_drop = [x for x in u_ok if x.get("dropped")]
        after = [x for x in S if x.get("phase") == "after"]
        gaps = [x.get("tip_gap") for x in S if x.get("tip_gap") is not None]
        checks = [
            ("the node answered every time (/stats within 10 s)", sum(x["no_answer"] for x in S) == 0,
             f"NO ANSWER {sum(x['no_answer'] for x in S)} of {len(S)}"),
            ("the fee rose with the fill and stayed at most 32x", bool(mults) and max(mults) <= 32,
             f"fill up to {max(fills or [0])} %, fee up to x{max(mults or [0])}"),
            ("an ordinary payment at the quoted fee got in during the spam", bool(u_spam) and len(u_ok) == len(u_spam),
             f"{len(u_ok)}/{len(u_spam)} accepted"),
            ("every accepted ordinary payment reached a block (or was reported dropped)",
             len(u_conf) + len(u_drop) == len(u_ok),
             f"{len(u_conf)}/{len(u_ok)} mined, {len(u_drop)} dropped for a better-paying one (the wallet says so)"),
            ("the mempool drained after the spam", d["drained"], f"{d['drain_blocks']} blocks, {d['drain_seconds']} s"),
        ]
        if lags:
            checks.append(("ChainLock kept up (lag at most 20 blocks), during the spam and after it", max(lags) <= 20,
                           f"max lag {max(lags)} blocks" + (f"; {d.get('settle_seconds', 0)} s watched after the drain, "
                           f"lag at the end {lags[-1]}" if after else "")))
        if gaps:
            bad = [g for g in gaps if g < 0]
            good = [g for g in gaps if g >= 0]
            # a gap of a few blocks for a moment is a block on its way; what counts is that they never drift apart
            # and end on the same tip (a node that did not answer within 10 s is reported, not counted as a split)
            checks.append(("the nodes stayed together (never more than 10 blocks apart, together at the end)",
                           bool(good) and max(good) <= 10 and good[-1] <= 2,
                           f"largest gap {max(good or [0])} blocks, gap at the end {good[-1] if good else '?'}"
                           + (f"; {len(bad)} samples with a node not answering within 10 s" if bad else "")))
        D = d.get("doubles") or []
        if D:
            both = sum(1 for x in D if x["a_ok"] and x["b_ok"])
            checks.append(("double spends were sent to two nodes at once", True,
                           f"{len(D)} sent, {both} accepted by both nodes (each node took its own one)"))
        lines = ["# Spam test", "", f"Node {self.a.node}; {len(self.wallets) or self.a.count} spam wallets; attacker "
                 f"{self.a.attacker}; {d['spam_seconds']} s of spam.", ""]
        lines += [f"**{sum(c[1] for c in checks)} of {len(checks)} checks passed.**", "", "| Check | Result | Detail |", "|---|---|---|"]
        lines += [f"| {n} | {'PASS' if ok else 'FAIL'} | {det} |" for n, ok, det in checks]
        lines += ["", "| | |", "|---|---|",
                  f"| spam transactions accepted | {d['accepted']:,} |",
                  f"| fees the spam paid | {art(d['fees_paid'])} |",
                  f"| mempool fill during the spam | p50 {pct(fills, 50)} %, max {max(fills or [0])} % |",
                  f"| fee multiplier during the spam | p50 x{pct(mults, 50)}, max x{max(mults or [0])} |",
                  f"| /stats answer time | p50 {pct(ans, 50)} s, p90 {pct(ans, 90)} s, max {max(ans or [0])} s |",
                  f"| ChainLock lag (blocks) | " + (f"p50 {pct(lags, 50)}, max {max(lags)}" if lags else "no ChainLock on this network") + " |",
                  f"| ordinary payment to its block | p50 {pct(u_conf, 50)} s, p90 {pct(u_conf, 90)} s |",
                  f"| ordinary payment fee | up to {art(max((x['fee'] for x in U), default=0))} |",
                  f"| drain after the spam | {d['drain_blocks']} blocks, {d['drain_seconds']} s |",
                  "", "Answers to the spam:", ""]
        lines += [f"* {n:,} x {k}" for k, n in sorted(d["answers"].items(), key=lambda kv: -kv[1])]
        refused = [x for x in U if not x["ok"]]
        if refused:
            lines += ["", "Ordinary payments refused:", ""] + [f"* t={x['t']} s: {x['why']}" for x in refused[:10]]
        lines += ["", "Files: report.json, samples.csv (every 2 s), user.csv (the ordinary payments)."]
        open(os.path.join(self.out, "report.md"), "w").write("\n".join(lines) + "\n")
        json.dump({"checks": [{"name": n, "ok": ok, "detail": det} for n, ok, det in checks], **{k: v for k, v in d.items()
                   if k not in ("samples", "users")}}, open(os.path.join(self.out, "report.json"), "w"), indent=1)
        for name, rows in (("samples.csv", S), ("user.csv", U)):
            if rows:
                with open(os.path.join(self.out, name), "w", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                    w.writeheader()
                    w.writerows(rows)
        print("\n".join(lines[3:3 + len(checks) + 4]))
        print(f"  report: {os.path.join(self.out, 'report.md')}")

    # ------------------------------------------------------------------ driver
    def plan(self):
        a = self.a
        print(f"  {a.count} spam wallets x {art(self.need_each())} = {art(self.need_each() * a.count)} from the funder")
        print(f"  {a.minutes} min of spam ({a.attacker} attacker, {a.threads} threads), an ordinary payment every "
              f"{a.user_every} s, then up to {a.drain_minutes} min of drain")

    def run(self, phases):
        for p in phases:
            if p in self.state["done"] and p not in (self.a.redo or []) and p != "report":
                print(f"== {p} (done earlier; --redo {p} to run it again)")
                continue
            print(f"== {p}")
            getattr(self, "ph_" + p)()
            if p not in self.state["done"]:
                self.state["done"].append(p)
            self.save()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wallet", help="funder wallet file (pays everything)")
    ap.add_argument("--node", default="http://localhost:5001")
    ap.add_argument("--spam-nodes", help="comma-separated nodes the spam is sent to (default --node); others get it by P2P")
    ap.add_argument("--compare", help="(unused, kept for the same command line as the other stress tools)")
    ap.add_argument("--out", default="~/artcoin_spam")
    ap.add_argument("--count", type=int, default=300, help="spam wallets")
    ap.add_argument("--amount", type=float, default=0.5, help="ART given to each spam wallet")
    ap.add_argument("--minutes", type=float, default=10, help="how long the spam lasts")
    ap.add_argument("--drain-minutes", type=float, default=15, help="how long to wait for the mempool to drain")
    ap.add_argument("--settle-minutes", type=float, default=15,
                    help="after the drain: how long to keep watching ChainLock and the nodes' tips")
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--attacker", choices=["cheap", "pay"], default="pay")
    ap.add_argument("--max-mult", type=int, default=32, help="pay attacker: the highest multiple of the minimum it pays")
    ap.add_argument("--user-every", type=float, default=20, help="seconds between the ordinary payments")
    ap.add_argument("--doublespend", type=float, default=0,
                    help="every N seconds, two transactions with one nonce to two nodes at once (0 = off; needs 2 --spam-nodes)")
    ap.add_argument("--rate", type=int, default=100000, help="POSTs per minute for funding")
    ap.add_argument("--get-rate", type=int, default=100000)
    ap.add_argument("--wait-timeout", type=int, default=1800)
    ap.add_argument("--phases", default=",".join(PHASES))
    ap.add_argument("--redo", action="append")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)
    t = SpamStress(a)
    if a.plan:
        return t.plan()
    t.run([p for p in a.phases.split(",") if p])


if __name__ == "__main__":
    main()
