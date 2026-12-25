#!/usr/bin/env python3
"""Stress test of fair mints, app fees, pools and throughput on a RUNNING testnet (rules v11).

Run it on the node machine, with the node's python, once the chain has reached FAIR_MINT_ACTIVATION_HEIGHT (testnet 20,000):

    cd ~/artcoin && venv/bin/python tools/stress_fair.py --wallet ~/artcoin/wallets/miner1.json --plan
    cd ~/artcoin && venv/bin/python tools/stress_fair.py --wallet ~/artcoin/wallets/miner1.json --compare https://seed1.artcoin.network

Phases (default: all, in this order; a finished phase is not run again, --redo PHASE runs it again):
  preflight  node, chain, activation height, funder balance, the ART budget (asks before spending unless --yes)
  wallets    --count throw-away wallets (<out>/wallets.json, mode 600, PRIVATE KEYS in clear text: testnet only)
             or reuse an earlier file with --wallets-from ~/artcoin_stress/wallets.json
  fund       fan-out with art_multisend: funder -> hubs -> every wallet (100 outputs per transaction)
  fair       eight scenarios, each checked against what the chain reports afterwards:
               FREE    free mint, many minters, per_tx 5, per_block 50: sold out, no block above its limit
               PAID    0.01 ART per lot, per_address 4: the creator receives exactly 99 % of the revenue
               POOL    paid mint with a 20 % premine and a 20 % pool reserve (50 % of the revenue): the pool opens
                       when the mint sells out, its LP shares belong to custody (locked), the creator has none
               LOCK    a premine locked for 25 blocks: unlocking early is refused, on time it works
               ENDS    a mint that does not sell out: after its end anybody closes it, the reserve is scaled
               APPFEE  deploy and mints carry app fees: the app address receives exactly their sum
               MANUAL  the creator pools its own premine and the ART it raised by hand (LP owned by the creator)
               BURN    a minter burns during the mint: the open lots stay available
  trade      swaps on both pools and orders on the order book, all with app fees: the locked pool's reserves grow
             by the swap fee (the reward of liquidity that nobody can withdraw), the app receives every fee
  negative   transactions the node must refuse (over limits, wrong amounts, app fee where none is allowed, ...)
  flood      --flood transactions as fast as the node takes them (threads, fees spread over --fee-spread x the minimum):
             fair mints of one big token (per_block --flood-per-block) and plain transfers. Measures what the node
             accepts or refuses and why (rate limit, mempool full, ...), the fee it recommends while the mempool fills,
             transactions and bytes per block, and the time to confirm by fee level
  verify     every scenario token read from --node and --compare must be identical (both nodes apply the same rules)
  report     <out>/report.md, report.json, blocks.csv, fees.csv, flood.csv

Throughput limits of a node: POST /tx/receive takes 100 per minute per IP (ARTCOIN_TX_RATE on your own node raises it,
e.g. ARTCOIN_TX_RATE="100000 per minute"; reads: ARTCOIN_READ_RATE), one address may queue 25 unconfirmed
transactions, the testnet mempool holds 500 transactions (mainnet 5,000), a block holds 1 MB.
"""
import argparse
import csv
import json
import os
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
os.environ.setdefault("ARTCOIN_NO_RUST", "1")

from stress_assets import Node, art, j, ARTOSHI, BATCH  # noqa: E402

PHASES = ["preflight", "wallets", "fund", "fair", "trade", "negative", "flood", "verify", "report"]
CENT = ARTOSHI // 100                         # 0.01 ART: every price here is a multiple of 100 artoshi, so 1 % is exact


def now():
    return time.time()


def answer_kind(reason):
    """One line per kind of answer: "Network busy: fee too low (4080 artoshi, ...)" -> "Network busy: fee too low"."""
    return (reason or "?").split(" (")[0]


def by_kind(counts):
    c = Counter()
    for k, v in counts.items():
        c[answer_kind(k)] += v
    return c.most_common()


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


class FairStress:
    def __init__(self, a):
        self.a = a
        self.out = os.path.expanduser(a.out)
        os.makedirs(self.out, mode=0o700, exist_ok=True)
        self.node = Node(a.node, a.rate, a.verbose, a.get_rate)
        self.rng = random.Random(a.seed)
        self.state_path = os.path.join(self.out, "state.json")
        self.state = json.load(open(self.state_path)) if os.path.exists(self.state_path) else {"done": [], "s": {}}
        self.S = self.state["s"]                       # scenario records (token ids, expectations, measurements)
        self.checks = self.state.setdefault("checks", [])
        self.funder = self.node.s.load_wallet(os.path.expanduser(a.wallet)) if a.wallet else None
        self.wallets, self.hubs = [], []
        self.params = {}

    # ------------------------------------------------------------------ bookkeeping
    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def check(self, name, ok, detail=""):
        self.checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})
        print(f"    [{'PASS' if ok else 'FAIL'}] {name}{'  -- ' + str(detail)[:200] if detail else ''}")
        self.save()

    def roles(self):
        """creators 12, one app address, traders (up to 200), minters (up to 3,000), the rest floods."""
        W = self.wallets
        n = len(W)
        nt = min(200, max(10, n // 20))
        nm = min(3000, max(40, (n - 13 - nt) // 2))
        traders = W[13:13 + nt]
        minters = W[13 + nt:13 + nt + nm]
        return {"creators": W[:12], "app": W[12], "traders": traders, "minters": minters, "flood": W[13 + nt + nm:]}

    def budget(self):
        base = int(round(self.a.amount * ARTOSHI))
        need = {w["address"]: base for w in self.wallets}
        r = self.roles()
        for w in r["creators"]:
            need[w["address"]] += 5 * ARTOSHI
        for w in r["traders"]:
            need[w["address"]] += ARTOSHI
        for w in r["minters"]:
            need[w["address"]] += 10 * CENT               # 4 paid lots of 0.01 + app fees + fees
        return need

    # ------------------------------------------------------------------ helpers
    def get(self, path, node=None):
        return (node or self.node).get(path)

    def balance(self, addr) -> int:
        return int(self.node.account(addr).get("balance", 0))

    def fair(self, tid, node=None):
        return self.get(f"/fair/{tid}", node)

    def wait(self, what):
        self.node.wait_all(what, timeout=self.a.wait_timeout)

    def height(self):
        return self.node.height()

    def wait_blocks(self, n):
        self.node.wait_height(self.height() + n)

    def create_fair(self, key, w, **kw):
        p = {"name": kw.pop("name"), "symbol": kw.pop("symbol"), "decimals": 0, "per_mint": 1000, "mints": 100,
             "price": 0, "per_tx": 5, "per_block": 50, "per_address": 0, "start": 0, "end": 0}
        app_fee = kw.pop("app_fee", None)
        p.update(kw)
        if app_fee:
            p["app_fee"] = app_fee
        txid = self.node.send(w, "token_fair_create", p, app_fee["amount"] if app_fee else 0, label=f"{key}:create")
        if not txid:
            self.check(f"{key}: deploy accepted", False, self.node.samples.get(f"{key}:create"))
            return None
        self.wait(f"{key} deploy")
        tid = txid[:16]
        self.S[key] = {"id": tid, "creator": w["address"], "params": {k: v for k, v in p.items() if k != "app_fee"},
                       "deploy_height": self.height()}
        self.save()
        return tid

    def mint_lots(self, key, tid, minters, qty_choices, lots, price=0, app_fee=None, per_address=0):
        """Send mints that add up to exactly `lots` (never oversell), rotating over `minters`."""
        sent = per_addr = 0
        taken = Counter()
        i = 0
        while sent < lots and i < len(minters) * 4:
            w = minters[i % len(minters)]
            i += 1
            q = min(self.rng.choice(qty_choices), lots - sent)
            if per_address and taken[w["address"]] + q > per_address:
                continue
            p = {"asset": tid, "qty": q}
            amount = price * q
            if app_fee:
                p["app_fee"] = app_fee
                amount += app_fee["amount"]
            if self.node.send(w, "token_fair_mint", p, amount, label=f"{key}:mint"):
                sent += q
                taken[w["address"]] += q
                per_addr += 1
        return sent, per_addr

    # ------------------------------------------------------------------ phases
    def ph_preflight(self):
        st = self.get("/stats")
        p = self.get("/assets/params")
        self.params = p if isinstance(p, dict) else {}
        h = int(st.get("height", 0))
        fh = int(self.params.get("FAIR_MINT_ACTIVATION_HEIGHT", 0) or 0)
        print(f"  node {self.a.node}: height {h}, fair mint from block {fh or '?'}")
        if not fh:
            raise SystemExit("this node does not know the fair mint (rules v11): update it first")
        if h + 1 < fh:
            if not self.a.wait_activation:
                raise SystemExit(f"the fair mint starts at block {fh}; now {h}. Run again then, or pass --wait-activation")
            print(f"  waiting for block {fh} ...")
            self.node.wait_height(fh - 1, timeout=10 ** 7)
        if self.funder is None:
            raise SystemExit("--wallet (the funder) is required")
        fee = self.get("/fee")
        self.state["preflight"] = {"height": h, "fair_height": fh, "fee": fee, "time": now()}
        self.load_wallets()
        if self.wallets:
            need = sum(self.budget().values())
            have = self.balance(self.funder["address"])
            print(f"  funder {self.funder['address'][:16]}...: {art(have)}; this run sends out {art(need)} + fees")
            if have < need * 1.02:
                raise SystemExit("the funder does not have enough ART: lower --count or --amount")

    def load_wallets(self):
        path = os.path.join(self.out, "wallets.json")
        if os.path.exists(path):
            d = json.load(open(path))
            self.wallets, self.hubs = d["wallets"], d["hubs"]
        return len(self.wallets) >= self.a.count

    def ph_wallets(self):
        path = os.path.join(self.out, "wallets.json")
        if self.a.wallets_from and not os.path.exists(path):
            d = json.load(open(os.path.expanduser(self.a.wallets_from)))
            self.wallets, self.hubs = d["wallets"][:self.a.count], d.get("hubs", [])
            print(f"  reusing {len(self.wallets)} wallets from {self.a.wallets_from}")
        self.load_wallets()
        from artcoin.wallet.wallet import Wallet
        t0 = now()
        while len(self.wallets) < self.a.count:
            w = Wallet(f"fair-{len(self.wallets) + 1}")
            self.wallets.append({"address": w.address, "private_key_hex": w.private_key_hex, "public_key_hex": w.public_key_hex})
            if len(self.wallets) % 1000 == 0:
                print(f"    {len(self.wallets)} wallets ({now() - t0:.0f} s)")
        n_hubs = (len(self.wallets) + BATCH - 1) // BATCH
        self.hubs = self.hubs[:n_hubs]
        while len(self.hubs) < n_hubs:
            w = Wallet(f"fair-hub-{len(self.hubs) + 1}")
            self.hubs.append({"address": w.address, "private_key_hex": w.private_key_hex, "public_key_hex": w.public_key_hex})
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"wallets": self.wallets, "hubs": self.hubs}, f)
        print(f"  {len(self.wallets)} wallets, {len(self.hubs)} hubs in {path}")
        if not self.a.yes:
            need = sum(self.budget().values())
            ans = input(f"  The funder will send out {art(need)} (+ fees). Continue? [y/N] ")
            if ans.strip().lower() != "y":
                raise SystemExit("stopped")

    def ph_fund(self):
        need = self.budget()
        groups = [self.wallets[i:i + BATCH] for i in range(0, len(self.wallets), BATCH)]
        hub_need = [sum(need[w["address"]] for w in g) + 2 * ARTOSHI // 100 for g in groups]
        t0, h0 = now(), self.height()
        have = self.balance(self.funder["address"])
        if have < sum(hub_need) + ARTOSHI:
            raise SystemExit(f"the funder has {art(have)} but this run needs {art(sum(hub_need) + ARTOSHI)}: lower --count or --amount")
        hub_outs = [{"to": h["address"], "amount": n} for h, n in zip(self.hubs, hub_need)]
        for i in range(0, len(hub_outs), BATCH):
            chunk = hub_outs[i:i + BATCH]
            self.node.send(self.funder, "art_multisend", {"outputs": chunk}, sum(o["amount"] for o in chunk), label="fund:hubs")
        self.wait("funder -> hubs")
        for hub, g in zip(self.hubs, groups):
            outs = [{"to": w["address"], "amount": need[w["address"]]} for w in g]
            self.node.send(hub, "art_multisend", {"outputs": outs}, sum(o["amount"] for o in outs), label="fund:wallets")
        self.wait("hubs -> wallets")
        for w in self.wallets:
            self.node.nonce.setdefault(w["address"], 1)          # new wallets: first nonce 1, no need to ask the node
        sample = self.rng.sample(self.wallets, min(20, len(self.wallets)))
        short = [w["address"][:12] for w in sample if self.balance(w["address"]) < need[w["address"]]]
        self.check("fund: sampled wallets hold their ART", not short, f"short: {short}" if short else "20 sampled")
        self.state["fund"] = {"seconds": round(now() - t0), "blocks": self.height() - h0, "wallets": len(self.wallets)}

    def ph_fair(self):
        r = self.roles()
        C, M = r["creators"], r["minters"]
        app = r["app"]
        if len(M) < 40:
            raise SystemExit("too few wallets: use --count 1000 or more")
        scale = max(1, min(10, len(M) // 300))      # bigger runs mint more lots

        # FREE: many minters, per_block 50
        tid = self.create_fair("FREE", C[0], name="Stress Free", symbol="SFREE", per_mint=1000, mints=200 * scale,
                               per_tx=5, per_block=50)
        if tid:
            self.mint_lots("FREE", tid, M, [1, 2, 3, 4, 5], 200 * scale)
            self.wait("FREE mints")
            f = self.fair(tid)["fair"]
            self.check("FREE: sold out", f["status"] == "done" and f["minted"] == f["mints"], f"{f['minted']}/{f['mints']}")
            self.S["FREE"]["minters"] = f["minters"]

        # PAID: 0.01 ART per lot, per_address 4
        tid = self.create_fair("PAID", C[1], name="Stress Paid", symbol="SPAID", per_mint=100, mints=100 * scale,
                               price=CENT, per_tx=2, per_block=20, per_address=4)
        if tid:
            b0 = self.balance(C[1]["address"])
            self.mint_lots("PAID", tid, M[::-1], [1, 2], 100 * scale, price=CENT, per_address=4)
            self.wait("PAID mints")
            f = self.fair(tid)["fair"]
            got = self.balance(C[1]["address"]) - b0
            want = f["minted"] * (CENT - CENT // 100)
            self.check("PAID: sold out", f["status"] == "done", f"{f['minted']}/{f['mints']}")
            self.check("PAID: creator received 99 % of the revenue", got == want, f"got {art(got)}, expected {art(want)}")
            over = self.get(f"/fair/{tid}/minted/{M[-1]['address']}").get("minted", 0)
            self.check("PAID: per_address respected", over <= 4, f"{over} lots")

        # POOL: premine 20 %, reserve 20 %, 50 % of the revenue
        lots, per = 50 * scale, 1000
        pub = lots * per
        tid = self.create_fair("POOL", C[2], name="Stress Pool", symbol="SPOOL", per_mint=per, mints=lots, price=2 * CENT,
                               per_tx=3, per_block=30, premine=pub // 3, pool_tokens=pub // 3, pool_bps=5000)
        if tid:
            pc = self.node._req("/tx/receive", self.node.build(C[3], "pool_create", {"asset": tid, "token_amount": 1, "art": ARTOSHI}, ARTOSHI))
            self.check("POOL: nobody may create the pool during the mint", not pc.get("ok") and "opens when" in str(pc), pc.get("msg") or pc.get("error"))
            self.node.nonce.pop(C[3]["address"], None)
            self.mint_lots("POOL", tid, M[len(M) // 3:], [1, 2, 3], lots, price=2 * CENT)
            self.wait("POOL mints")
            d = self.fair(tid)
            f, pool = d["fair"], d.get("pool")
            revenue = f["minted"] * 2 * CENT
            want_art = (revenue - revenue // 100) // 2
            self.check("POOL: sold out and the pool opened", f["status"] == "done" and pool is not None, pool)
            if pool:
                self.check("POOL: pool holds the whole reserve", int(pool["token"]) == pub // 3, pool["token"])
                self.check("POOL: pool holds 50 % of the revenue after the 1 % fee", int(pool["art"]) == want_art,
                           f"{art(int(pool['art']))} vs {art(want_art)}")
                rm = self.node._req("/tx/receive", self.node.build(C[2], "pool_remove", {"asset": tid, "lp": 1, "min_token": 0, "min_art": 0}))
                self.check("POOL: the creator cannot remove the locked liquidity", not rm.get("ok"), rm.get("msg") or rm.get("error"))
                self.node.nonce.pop(C[2]["address"], None)
                self.S["POOL"]["pool_after_mint"] = pool

        # LOCK: premine locked for 25 blocks
        h = self.height()
        tid = self.create_fair("LOCK", C[4], name="Stress Lock", symbol="SLOCK", per_mint=10, mints=100, per_tx=5,
                               per_block=100, premine=500, premine_unlock=h + 25)
        if tid:
            early = self.node._req("/tx/receive", self.node.build(C[4], "token_fair_unlock", {"asset": tid}))
            self.check("LOCK: unlocking early is refused", not early.get("ok"), early.get("msg") or early.get("error"))
            self.node.nonce.pop(C[4]["address"], None)
            self.node.wait_height(h + 25)
            self.node.send(C[4], "token_fair_unlock", {"asset": tid}, label="LOCK:unlock")
            self.wait("LOCK unlock")
            bal = self.get(f"/assets/address/{C[4]['address']}")
            held = next((int(t["balance"]) for t in bal.get("tokens", []) if t["asset"] == tid), 0)
            self.check("LOCK: the creator holds the premine after unlocking", held == 500, held)

        # ENDS: does not sell out, closed after its end by somebody else
        h = self.height()
        tid = self.create_fair("ENDS", C[5], name="Stress Ends", symbol="SENDS", per_mint=100, mints=1000, price=CENT,
                               per_tx=5, per_block=100, end=h + 20, pool_tokens=50_000, pool_bps=10_000)
        if tid:
            self.mint_lots("ENDS", tid, M[:200], [1, 2, 3], 100, price=CENT)
            self.wait("ENDS mints")
            self.node.wait_height(h + 21)
            self.node.send(C[6], "token_fair_close", {"asset": tid}, label="ENDS:close")
            self.wait("ENDS close")
            d = self.fair(tid)
            f, pool = d["fair"], d.get("pool")
            want = 50_000 * f["minted"] // f["mints"]
            self.check("ENDS: closed by another wallet", f["status"] == "done", f["status"])
            self.check("ENDS: the reserve was scaled to the minted share", pool and int(pool["token"]) == want,
                       f"{pool and pool['token']} vs {want}")
            self.check("ENDS: max_supply shrank to the supply", d["max_supply"] == d["supply"], f"{d['supply']}/{d['max_supply']}")

        # APPFEE: deploy and mints pay the app
        af = {"to": app["address"], "amount": CENT}
        a0 = self.balance(app["address"])
        tid = self.create_fair("APPFEE", C[7], name="Stress App", symbol="SAPP", per_mint=10, mints=60, per_tx=1,
                               per_block=60, app_fee=af)
        if tid:
            _, ntx = self.mint_lots("APPFEE", tid, M[len(M) // 4:], [1], 60, app_fee=af)
            self.wait("APPFEE mints")
            got = self.balance(app["address"]) - a0
            minted = self.fair(tid)["fair"]["minted"]
            self.check("APPFEE: the app received deploy + every mint fee", got == CENT * (1 + minted), f"{art(got)} for {minted} mints")

        # MANUAL: the creator pools premine + raised ART by hand
        tid = self.create_fair("MANUAL", C[8], name="Stress Manual", symbol="SMAN", per_mint=1000, mints=30, price=5 * CENT,
                               per_tx=3, per_block=30, premine=12_000)
        if tid:
            b0 = self.balance(C[8]["address"])
            self.mint_lots("MANUAL", tid, M[-100:], [1, 2, 3], 30, price=5 * CENT)
            self.wait("MANUAL mints")
            raised = self.balance(C[8]["address"]) - b0
            put = max(ARTOSHI // 10, raised // 2)
            self.node.send(C[8], "pool_create", {"asset": tid, "token_amount": 12_000, "art": put}, put, label="MANUAL:pool")
            self.wait("MANUAL pool")
            pool = self.get(f"/amm/pool/{tid}")
            self.check("MANUAL: the creator made a pool from premine + raised ART", int(pool.get("art", 0)) == put, pool)
            lp = self.get(f"/assets/address/{C[8]['address']}").get("lp_shares", [])
            self.check("MANUAL: its LP shares belong to the creator (removable, unlike POOL)", any(x["asset"] == tid for x in lp), lp)

        # BURN during a mint
        tid = self.create_fair("BURN", C[9], name="Stress Burn", symbol="SBURN", per_mint=100, mints=20, per_tx=5, per_block=20)
        if tid:
            self.node.send(M[0], "token_fair_mint", {"asset": tid, "qty": 5}, label="BURN:mint")
            self.wait("BURN first mint")
            self.node.send(M[0], "token_burn", {"asset": tid, "amount": 200}, label="BURN:burn")
            self.wait("BURN burn")
            self.mint_lots("BURN", tid, M[1:20], [5], 15)
            self.wait("BURN rest")
            d = self.fair(tid)
            self.check("BURN: all lots minted after a burn", d["fair"]["status"] == "done" and int(d["supply"]) == 1800,
                       f"supply {d['supply']}")

    def ph_trade(self):
        r = self.roles()
        T, app = r["traders"], r["app"]
        af = {"to": app["address"], "amount": CENT // 10}
        a0 = self.balance(app["address"])
        n_fee = 0
        pool_id = self.S.get("POOL", {}).get("id")
        if pool_id:
            p0 = self.get(f"/amm/pool/{pool_id}")
            k0 = int(p0["token"]) * int(p0["art"])
            for w in T[: self.a.swaps]:
                amt = self.rng.choice([CENT, 5 * CENT, 10 * CENT])
                if self.node.send(w, "pool_swap", {"asset": pool_id, "dir": "buy", "amount_in": amt, "min_out": 1, "app_fee": af},
                                  amt + af["amount"], label="trade:swap"):
                    n_fee += 1
            self.wait("swaps")
            p1 = self.get(f"/amm/pool/{pool_id}")
            k1 = int(p1["token"]) * int(p1["art"])
            self.check("trade: the locked pool's k grew (swap fees stay with the locked liquidity)", k1 > k0, f"k x{k1 / max(k0, 1):.6f}")
            self.S["POOL"]["pool_after_trade"] = p1
        free_id = self.S.get("FREE", {}).get("id")
        if free_id:
            sellers = [w for w in r["minters"][:60]]
            for w in sellers[:20]:
                hold = self.get(f"/assets/address/{w['address']}").get("tokens", [])
                q = next((int(t["balance"]) for t in hold if t["asset"] == free_id), 0)
                if q >= 1000:
                    self.node.send(w, "order_place", {"asset": free_id, "side": "sell", "price": CENT // 1000, "qty": 1000,
                                                      "expires": 0}, label="trade:sell")
            self.wait("sell orders")
            for w in T[self.a.swaps: self.a.swaps + 20]:
                d = {"asset": free_id, "side": "buy", "price": CENT // 1000, "qty": 500, "expires": 0}
                want = (CENT // 1000) * 500 + 20       # 0 decimals: price x qty, + MAX_FILLS_PER_ORDER (refunded)
                if self.node.send(w, "order_place", {**d, "app_fee": af}, want + af["amount"], label="trade:buy"):
                    n_fee += 1
            self.wait("buy orders")
            book = self.get(f"/market/orderbook/{free_id}")
            self.S["FREE"]["book"] = {"asks": len(book.get("asks", [])), "bids": len(book.get("bids", []))}
        got = self.balance(app["address"]) - a0
        self.check("trade: the app received every trade fee", got == n_fee * af["amount"], f"{art(got)} for {n_fee} trades")

    def ph_negative(self):
        r = self.roles()
        C, M = r["creators"], r["minters"]
        free = self.S.get("FREE", {}).get("id")
        paid = self.S.get("PAID", {}).get("id")
        base = {"name": "Bad", "symbol": "BAD", "decimals": 0, "per_mint": 10, "mints": 10, "price": 0, "per_tx": 1,
                "per_block": 1, "per_address": 0, "start": 0, "end": 0}
        cases = [
            ("creator share above 50 %", C[10], "token_fair_create", {**base, "premine": 100, "pool_tokens": 10, "pool_bps": 100, "price": CENT}, 0, "at most 50"),
            ("pool reserve without a price", C[10], "token_fair_create", {**base, "pool_tokens": 10, "pool_bps": 100}, 0, "pool reserve"),
            ("per_block 0", C[10], "token_fair_create", {**base, "per_block": 0}, 0, "per_block"),
            ("per_tx above 20", C[10], "token_fair_create", {**base, "per_tx": 21}, 0, "per_tx"),
            ("reserved symbol", C[10], "token_fair_create", {**base, "symbol": "USDT"}, 0, "reserved"),
            ("app fee on a token transfer", C[0], "token_transfer", {"asset": free or "x", "to": M[0]["address"], "amount": 1,
                                                                     "app_fee": {"to": r["app"]["address"], "amount": 100}}, 100, "Invalid"),
            ("app fee above 1,000 ART", C[10], "token_create", {"name": "Bad", "symbol": "BAD", "decimals": 0, "supply": 1,
                                                                 "mintable": False, "app_fee": {"to": r["app"]["address"], "amount": 1001 * ARTOSHI}}, 0, "Invalid"),
            ("app fee not covered by the amount", C[10], "token_create", {"name": "Bad", "symbol": "BAD", "decimals": 0, "supply": 1,
                                                                           "mintable": False, "app_fee": {"to": r["app"]["address"], "amount": 500}}, 100, "exactly"),
            ("mint of a sold-out token", M[5], "token_fair_mint", {"asset": free or "x", "qty": 1}, 0, "over"),
            ("mint paying the wrong amount", M[5], "token_fair_mint", {"asset": paid or "x", "qty": 1}, 1, "exactly"),
            ("creator mints its fair token", C[0], "token_mint", {"asset": free or "x", "to": C[0]["address"], "amount": 1}, 0, "not mintable"),
            ("close a mint without an end", M[5], "token_fair_close", {"asset": free or "x"}, 0, "over"),
        ]
        for name, w, t, p, amount, why in cases:
            res = self.node._req("/tx/receive", self.node.build(w, t, p, amount))
            msg = str(res.get("msg") or res.get("error") or res)
            self.check(f"negative: {name}", not res.get("ok") and why.lower() in msg.lower(), msg[:120])
            self.node.nonce.pop(w["address"], None)

    # ------------------------------------------------------------------ flood
    def ph_flood(self):
        a, r = self.a, self.roles()
        F = r["flood"][: a.flood]
        if len(F) < a.flood:
            print(f"  only {len(F)} flood wallets (each sends one transaction): flooding with {len(F)}")
        creator = r["creators"][11]
        ftid = self.S.get("FLOOD", {}).get("id") or self.create_fair(
            "FLOOD", creator, name="Stress Flood", symbol="SFLOOD", per_mint=1, mints=max(1000, len(F) * 2), per_tx=1,
            per_block=a.flood_per_block)
        if not ftid:
            return
        chain_id = self.node.chain_id or self.node.account(creator["address"])["chain_id"]
        s = self.node.s
        info = self.node.account(F[0]["address"])
        first_nonce = int(info.get("next_nonce", int(info.get("nonce", 0)) + 1))   # the same for every flood wallet
        built = []
        print(f"  signing {len(F)} transactions ...")
        for i, w in enumerate(F):
            info_nonce = first_nonce
            mult = 1 + int(self.rng.random() ** 2 * (a.fee_spread - 1))     # most near the minimum, a few far above
            if i % 10 < 7:
                t = s.build_action(w, chain_id, info_nonce, "token_fair_mint", None, 0, j({"asset": ftid, "qty": 1}))
                kind = "fair_mint"
            else:
                to = self.rng.choice(self.wallets)["address"]
                t = s.build_action(w, chain_id, info_nonce, "transfer", to, 10_000, "")
                kind = "transfer"
            t["fee"] = t["fee"] * mult
            t.pop("signature", None)
            t["signature"] = s.sign_message(w["private_key_hex"], s.tx_hash_of(t))
            built.append({"tx": t, "kind": kind, "fee": t["fee"], "mult": mult, "id": s.tx_hash_of(t)})
        nodes = [x.strip().rstrip("/") for x in (a.flood_nodes or a.node).split(",") if x.strip()]
        results = [None] * len(built)
        samples = []
        stop = threading.Event()
        h_start = self.height()

        def sampler():
            while not stop.is_set():
                t0 = now()
                try:
                    fee = json.loads(urllib.request.urlopen(nodes[0] + "/fee", timeout=5).read())
                    mp = json.loads(urllib.request.urlopen(nodes[0] + "/mempool", timeout=5).read())
                    samples.append({"t": round(t0, 2), "mempool": mp.get("count", mp.get("size", fee.get("mempool_size"))),
                                    "fill_pct": fee.get("mempool_fill_pct"),
                                    "rate_fast": (fee.get("high_priority") or {}).get("rate"),
                                    "rate_slow": (fee.get("low_priority") or {}).get("rate")})
                except Exception as e:
                    samples.append({"t": round(t0, 2), "error": str(e)[:80]})
                stop.wait(a.sample_every)

        def post(i):
            b = built[i]
            url = nodes[i % len(nodes)] + "/tx/receive"
            req = urllib.request.Request(url, data=json.dumps(b["tx"]).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            t0 = now()
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    body = json.loads(resp.read().decode() or "{}")
                    code = resp.status
            except urllib.error.HTTPError as e:
                code = e.code
                try:
                    body = json.loads(e.read().decode() or "{}")
                except Exception:
                    body = {}
            except Exception as e:
                code, body = 0, {"msg": f"{type(e).__name__}: {e}"}
            ok = bool(body.get("ok"))
            reason = "accepted" if ok else ("HTTP 429 rate limit" if code == 429 else str(body.get("msg") or body.get("error") or f"HTTP {code}"))
            prev = results[i] or {}
            if not ok and prev and (reason.startswith("Duplicate transaction") or reason.startswith("Replay attack")):
                # the very same transaction is already in the mempool or in a block: an earlier attempt went through
                # and only its answer was lost (a client timeout), so it counts as accepted
                ok, reason = True, "accepted earlier (answer lost)"
            results[i] = {"sent": prev.get("sent", t0), "accepted_at": t0 if ok else None,
                          "latency_ms": round((now() - t0) * 1000), "ok": ok, "code": code, "reason": reason[:100],
                          "first_reason": prev.get("first_reason", reason[:100]), "attempts": prev.get("attempts", 0) + 1}

        th = threading.Thread(target=sampler, daemon=True)
        th.start()
        t_start = now()
        print(f"  flooding {len(built)} transactions with {a.flood_threads} threads to {', '.join(nodes)} ...")
        with ThreadPoolExecutor(max_workers=a.flood_threads) as ex:
            list(ex.map(post, range(len(built))))
        t_sent = now()
        burst_ok = sum(1 for x in results if x and x["ok"])
        print(f"  burst sent in {t_sent - t_start:.1f} s: {burst_ok} accepted at once")
        burst = Counter(x["reason"] for x in results if x)
        if a.flood_retry:
            # resend what the node turned away for lack of room (rate limit, busy or full mempool, sender queue) until it fits
            busy = ("429", "Network busy", "Mempool full", "Too many", "unreachable", "Timeout", "timed out", "Connection")
            deadline = now() + a.flood_wait
            while now() < deadline:
                todo = [i for i, x in enumerate(results) if x and not x["ok"] and any(k in x["reason"] for k in busy)]
                if not todo:
                    break
                print(f"    {len(todo)} waiting for room, mempool ~{(samples[-1].get('mempool') if samples else '?')} ...")
                with ThreadPoolExecutor(max_workers=a.flood_threads) as ex:
                    list(ex.map(post, todo))
                time.sleep(3)
        t_in = now()
        accepted = {built[i]["id"]: i for i in range(len(built)) if results[i] and results[i]["ok"]}
        print(f"  {len(accepted)} of {len(built)} accepted after {t_in - t_start:.0f} s. Waiting for blocks ...")
        confirmed = {}
        blocks = []
        h = h_start
        idle = 0
        resent = Counter()                     # a full mempool gives an accepted cheap transaction's place to a better
        last_resend = now()                    # payer: like a wallet, send the unconfirmed ones again now and then
        deadline = now() + a.flood_wait
        while now() < deadline and len(confirmed) < len(accepted) and idle < 30:
            time.sleep(3)
            if now() - last_resend > 15:
                last_resend = now()
                for tid_, i in accepted.items():
                    if tid_ in confirmed:
                        continue
                    before = results[i]
                    post(i)
                    if results[i]["reason"] == "accepted":
                        resent[built[i]["kind"]] += 1       # it had left the mempool and is back in
                    results[i] = dict(before, attempts=results[i]["attempts"])
            top = self.height()
            if top == h:
                continue
            for n in range(h + 1, top + 1):
                b = self.get(f"/block/{n}")
                txs = b.get("transactions", []) if isinstance(b, dict) else []
                mine = lots = 0
                for t in txs[1:]:
                    tid_ = s.tx_hash_of(t)
                    if tid_ in accepted:
                        confirmed[tid_] = (n, b.get("timestamp", now()))
                        mine += 1
                    if t.get("tx_type") == "token_fair_mint":
                        try:
                            d = json.loads(t.get("memo") or "{}")
                            lots += int(d.get("qty", 0)) if d.get("asset") == ftid else 0
                        except (ValueError, TypeError):
                            pass
                blocks.append({"height": n, "time": b.get("timestamp"), "user_txs": len(txs) - 1, "flood_txs": mine,
                               "fair_lots": lots, "bytes": len(json.dumps(b))})
                idle = 0 if mine else idle + 1
            h = top
        stop.set()
        th.join(timeout=5)
        # per transaction outcome
        rows = []
        for i, b in enumerate(built):
            res = results[i] or {}
            c = confirmed.get(b["id"])
            rows.append({"kind": b["kind"], "fee": b["fee"], "fee_x": b["mult"], "accepted": res.get("ok", False),
                         "reason": res.get("reason"), "first_reason": res.get("first_reason"),
                         "attempts": res.get("attempts"), "http_ms": res.get("latency_ms"),
                         "wait_to_enter_s": round(res["accepted_at"] - res["sent"], 1) if res.get("accepted_at") else None,
                         "confirmed_block": c[0] if c else None,
                         "confirm_s": round(c[1] - res["sent"], 1) if c and res.get("sent") else None})
        reasons = Counter(r_["reason"] for r_ in rows)
        conf = [r_["confirm_s"] for r_ in rows if r_["confirm_s"] is not None]
        by_fee = defaultdict(list)
        for r_ in rows:
            if r_["confirm_s"] is not None:
                by_fee["1x" if r_["fee_x"] == 1 else "2-4x" if r_["fee_x"] <= 4 else "5x+"].append(r_["confirm_s"])
        fb = [b_ for b_ in blocks if b_["flood_txs"]]
        span = (fb[-1]["time"] - fb[0]["time"]) if len(fb) > 1 else None
        mp = [x["mempool"] for x in samples if isinstance(x.get("mempool"), int)]
        rates = [x["rate_fast"] for x in samples if isinstance(x.get("rate_fast"), int)]
        per_block_cap = self.fair(ftid)["fair"]
        summary = {
            "transactions": len(built), "threads": a.flood_threads, "nodes": nodes,
            "send_seconds": round(t_sent - t_start, 1), "send_rate_per_s": round(len(built) / max(t_sent - t_start, 0.01), 1),
            "burst_accepted": burst_ok, "burst_answers": dict(burst),
            "seconds_until_all_in": round(t_in - t_start, 1),
            "accepted": len(accepted), "confirmed": len(confirmed), "final_refusals": dict(reasons),
            "resent_after_replacement": dict(resent),
            "blocks_with_flood": len(fb), "max_txs_per_block": max([b_["user_txs"] for b_ in blocks] or [0]),
            "max_flood_txs_per_block": max([b_["flood_txs"] for b_ in blocks] or [0]),
            "max_block_bytes": max([b_["bytes"] for b_ in blocks] or [0]),
            "confirmed_tps": round(len(confirmed) / span, 2) if span else None,
            "confirm_seconds": {"p50": pct(conf, 50), "p90": pct(conf, 90), "max": max(conf) if conf else None},
            "confirm_by_fee": {k: {"n": len(v), "p50": pct(v, 50), "p90": pct(v, 90)} for k, v in sorted(by_fee.items())},
            "mempool_max_seen": max(mp) if mp else None,
            "fee_rate_fast": {"min": min(rates) if rates else None, "max": max(rates) if rates else None},
            "flood_token": {"id": ftid, "per_block": a.flood_per_block, "minted": per_block_cap["minted"]},
        }
        self.state["flood"] = summary
        for name, rows_, fields in (("flood.csv", rows, list(rows[0].keys()) if rows else []),
                                    ("blocks.csv", blocks, ["height", "time", "user_txs", "flood_txs", "fair_lots", "bytes"]),
                                    ("fees.csv", samples, ["t", "mempool", "fill_pct", "rate_fast", "rate_slow", "error"])):
            with open(os.path.join(self.out, name), "w", newline="") as f:
                wr = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                wr.writeheader()
                wr.writerows(rows_)
        worst = max([b_["fair_lots"] for b_ in blocks] or [0])
        self.check("flood: no block took more fair-mint lots than per_block", worst <= a.flood_per_block,
                   f"most in one block: {worst}")
        self.check("flood: every accepted transaction confirmed", len(confirmed) == len(accepted),
                   f"{len(confirmed)}/{len(accepted)}")
        print(json.dumps(summary, indent=2))

    def ph_verify(self):
        if not self.a.compare:
            print("  no --compare node: skipped")
            return
        other = Node(self.a.compare, self.a.rate, self.a.verbose, self.a.get_rate)
        self.node.wait_height(other.height())
        for key, rec in sorted(self.S.items()):
            if "id" not in rec:
                continue
            x, y = self.fair(rec["id"]), self.fair(rec["id"], other)
            same = {k: x.get(k) for k in ("supply", "max_supply", "fair", "pool")} == {k: y.get(k) for k in ("supply", "max_supply", "fair", "pool")}
            if not same:                 # one node may be a block ahead: give it time and look again
                time.sleep(30)
                x, y = self.fair(rec["id"]), self.fair(rec["id"], other)
                same = {k: x.get(k) for k in ("supply", "max_supply", "fair")} == {k: y.get(k) for k in ("supply", "max_supply", "fair")}
            self.check(f"verify: {key} identical on both nodes", same, rec["id"])

    def ph_report(self):
        fails = [c for c in self.checks if not c["ok"]]
        rep = {"time": now(), "node": self.a.node, "compare": self.a.compare, "wallets": len(self.wallets),
               "preflight": self.state.get("preflight"), "fund": self.state.get("fund"), "scenarios": self.S,
               "flood": self.state.get("flood"), "checks": self.checks, "passed": len(self.checks) - len(fails),
               "failed": len(fails), "sent": dict(self.node.ok), "refused": dict(self.node.refused),
               "refusal_samples": dict(self.node.samples)}
        with open(os.path.join(self.out, "report.json"), "w") as f:
            json.dump(rep, f, indent=2)
        L = ["# Fair mint stress test", "",
             f"Node {self.a.node}" + (f", compared with {self.a.compare}" if self.a.compare else "") + f"; {len(self.wallets)} wallets.", "",
             f"**{rep['passed']} checks passed, {rep['failed']} failed.**", "", "| Check | Result | Detail |", "|---|---|---|"]
        L += [f"| {c['name']} | {'PASS' if c['ok'] else '**FAIL**'} | {c['detail'].replace('|', '/')[:120]} |" for c in self.checks]
        fl = self.state.get("flood")
        if fl:
            L += ["", "## Flood", "", "| | |", "|---|---|"]
            for k in ("transactions", "send_seconds", "send_rate_per_s", "burst_accepted", "seconds_until_all_in", "accepted",
                      "confirmed", "blocks_with_flood",
                      "max_txs_per_block", "max_flood_txs_per_block", "max_block_bytes", "confirmed_tps", "mempool_max_seen"):
                L.append(f"| {k} | {fl.get(k)} |")
            L.append(f"| fast fee rate (artoshi/byte) | {fl['fee_rate_fast']} |")
            L.append(f"| seconds to confirm | {fl['confirm_seconds']} |")
            L += ["", "Answers to the first burst:", ""] + [f"* {v} x {k}" for k, v in by_kind(fl["burst_answers"])]
            L += ["", "Final answers (after retries):", ""] + [f"* {v} x {k}" for k, v in by_kind(fl["final_refusals"])]
            L += ["", "Time to confirm by fee:", ""] + [f"* {k}: {v}" for k, v in fl["confirm_by_fee"].items()]
        L += ["", "Files: report.json, flood.csv (every flood transaction), blocks.csv, fees.csv (mempool and fee every few seconds)."]
        with open(os.path.join(self.out, "report.md"), "w") as f:
            f.write("\n".join(L) + "\n")
        print(f"\n  report: {os.path.join(self.out, 'report.md')}  ({rep['passed']} passed, {rep['failed']} failed)")

    # ------------------------------------------------------------------ driver
    def plan(self):
        a = self.a
        if not self.load_wallets():
            self.wallets = [{"address": f"x{i}"} for i in range(a.count)]     # only to size the roles
        r = self.roles()
        txs = len(self.wallets) // BATCH + 2 + 600 + a.swaps + 40 + 12
        print(f"plan: {len(self.wallets)} wallets: {len(r['traders'])} traders, {len(r['minters'])} minters, "
              f"{len(r['flood'])} flood wallets, --amount {a.amount} ART each")
        print(f"      scenarios + trades: about {txs:,} transactions = about {txs / a.rate:.0f} min at {a.rate}/min, "
              f"plus waiting for scenario blocks (LOCK 25, ENDS 20)")
        print(f"      flood: {min(a.flood, len(r['flood']))} transactions with {a.flood_threads} threads "
              f"(fair mint per_block {a.flood_per_block})")
        print(f"      the funder sends out {art(sum(self.budget().values()))} + fees")
        if self.funder:
            st = self.get("/stats")
            fh = (self.get("/assets/params") or {}).get("FAIR_MINT_ACTIVATION_HEIGHT")
            print(f"      funder {self.funder['address'][:20]}... holds {art(self.balance(self.funder['address']))}; "
                  f"node height {st.get('height')}, fair mint from block {fh}")

    def run(self, phases):
        if self.a.plan:
            self.plan()
            return 0
        for ph in phases:
            if ph in self.state["done"] and ph not in self.a.redo and ph not in ("preflight", "verify", "report"):
                print(f"== {ph}: done earlier (--redo {ph} to run it again)")
                continue
            print(f"== {ph}")
            if ph != "preflight" and not self.wallets:
                self.load_wallets()
            if not self.params:
                p = self.get("/assets/params")
                self.params = p if isinstance(p, dict) else {}
            getattr(self, "ph_" + ph)()
            if ph not in self.state["done"]:
                self.state["done"].append(ph)
            self.save()
        fails = [c for c in self.checks if not c["ok"]]
        return 1 if fails else 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", default=os.environ.get("ARTCOIN_NODE", "http://localhost:5001"))
    p.add_argument("--compare", default="", help="a second node checked in verify (e.g. https://seed1.artcoin.network)")
    p.add_argument("--wallet", default=os.environ.get("ARTCOIN_WALLET", ""), help="funder wallet file")
    p.add_argument("--out", default="~/artcoin_fairstress")
    p.add_argument("--phases", default=",".join(PHASES))
    p.add_argument("--redo", default="")
    p.add_argument("--count", type=int, default=2_500, help="throw-away wallets (each one stays in the chain state for good: keep testnets light)")
    p.add_argument("--wallets-from", default="", help="reuse a wallets.json (e.g. from tools/stress_assets.py)")
    p.add_argument("--amount", type=float, default=0.05, help="ART every wallet receives (more for creators, traders, minters)")
    p.add_argument("--swaps", type=int, default=100)
    p.add_argument("--flood", type=int, default=1000, help="transactions in the flood")
    p.add_argument("--flood-threads", type=int, default=32)
    p.add_argument("--flood-nodes", default="", help="comma-separated node URLs to spread the flood over (default --node)")
    p.add_argument("--flood-per-block", type=int, default=200, help="per_block of the flood's fair mint")
    p.add_argument("--flood-wait", type=int, default=1800, help="seconds to wait for the flood to confirm")
    p.add_argument("--no-flood-retry", dest="flood_retry", action="store_false",
                   help="send the flood once; by default what the node turns away for lack of room is resent until it fits")
    p.add_argument("--fee-spread", type=int, default=10, help="flood fees range from 1x to this x the minimum")
    p.add_argument("--sample-every", type=float, default=2.0)
    p.add_argument("--rate", type=int, default=95, help="POST /tx/receive per minute outside the flood (node limit 100)")
    p.add_argument("--get-rate", type=int, default=180)
    p.add_argument("--wait-timeout", type=int, default=1800)
    p.add_argument("--wait-activation", action="store_true", help="wait for the fair mint activation height")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--plan", action="store_true")
    p.add_argument("--yes", action="store_true", help="do not ask before spending")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    a.redo = [x for x in a.redo.split(",") if x]
    phases = [x for x in a.phases.split(",") if x]
    for x in phases:
        if x not in PHASES:
            p.error(f"unknown phase {x}; use {','.join(PHASES)}")
    return FairStress(a).run(phases)


if __name__ == "__main__":
    sys.exit(main())
