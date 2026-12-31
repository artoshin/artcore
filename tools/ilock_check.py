#!/usr/bin/env python3
"""InstantLock checks against a live node: how fast payments lock, and that a locked payment cannot be double-spent.

    python tools/ilock_check.py --wallet wallets/miner1.json --node http://localhost:5001 \
        --compare https://seed1.artcoin.network --tests doublespend,latency --count 20

The payments are sent from a probe wallet (wallets/ilock_probe.json, created and funded from --wallet when needed), so
they never compete for nonces with the funder (which may be running a stress test at the same time).

  doublespend  pay 1 ART, wait for the lock, then send a second transaction with the SAME nonce, twice the fee and
               another recipient to --node and to --compare: both must refuse it ("Conflicts with an InstantLock"),
               and the block must carry the first payment, never the second.
  latency      --count payments, one every --interval seconds: the time from sending to "locked", and whether the
               lock came before the block. Run it while a validator is stopped, or during a stress-test flood, to see
               how the lock behaves then.
  race         --count double spends: two transactions for one nonce sent to --node and to --compare at the same moment,
               so each node takes its own one and the validators decide. Blocks must go on (on testnet 4, 25 December, the
               losing transaction stopped both miners), exactly one of each pair is mined, the same on both nodes, and it
               is the locked one. Needs --compare.
"""
import argparse, getpass, json, os, random, statistics, sys, threading, time, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from artcoin.core.models import Transaction  # noqa: E402
from artcoin.wallet.wallet import Wallet  # noqa: E402

ARTOSHI = 100_000_000
FEE = 20_000                         # 0.0002 ART, well above the minimum


def http(url, data=None, timeout=30):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        for left in range(12, -1, -1):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read().decode() or "null")
            except urllib.error.HTTPError as e:
                if e.code != 429 or not left:            # a public node answers 200 reads and 100 payments a minute
                    raise
                time.sleep(5)
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode())
        except Exception:
            return {"error": f"HTTP {e.code}"}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}


class Checks:
    def __init__(self, a):
        self.a, self.node = a, a.node.rstrip("/")
        self.cmp = a.compare.rstrip("/") if a.compare else ""
        self.results = []
        self.chain_id = http(f"{self.node}/address/{'0' * 64}?nft_limit=1").get("chain_id") or ""

    def check(self, name, ok, detail=""):
        self.results.append((name, bool(ok), detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}  -- {detail}")

    # -- wallets ----------------------------------------------------------------------------------------------------
    def load(self, path):
        with open(path) as f:
            enc = json.load(f).get("encrypted")
        if not enc:
            return Wallet.load(path)
        pw = os.environ.get("ARTCOIN_PASSPHRASE") or getpass.getpass(f"Passphrase for {os.path.basename(path)}: ")
        return Wallet.load(path, pw)

    def info(self, addr, node=None):
        return http(f"{node or self.node}/address/{addr}?nft_limit=1")

    def fee(self, base=FEE):
        """At least `base`, and at least what the node asks now: a busy mempool raises the minimum (2x at 60 % full up to
        32x when full; GET /fee "min_fee" for a transfer of this size). A fixed fee was refused during a spam test."""
        d = http(f"{self.node}/fee?size=440")
        return max(int(base), int(d.get("min_fee") or 0), int((d.get("medium_priority") or {}).get("total_fee") or 0))

    def tx(self, w, to, amount, nonce, fee=None):
        fee = self.fee() if fee is None else fee
        t = Transaction(sender=w.address, recipient=to, amount=int(amount), fee=int(fee), nonce=int(nonce),
                        timestamp=int(time.time()), tx_type="transfer", memo="", public_key=w.public_key_hex,
                        chain_id=self.chain_id)
        t.signature = w.sign(t.tx_hash())
        return t

    def send(self, t, node=None):
        return http(f"{node or self.node}/tx/receive", t.to_dict())

    def wait_mined(self, h, timeout=600):
        end = time.time() + timeout
        while time.time() < end:
            d = http(f"{self.node}/tx/{h}")
            if d.get("block_idx") is not None:
                return d
            time.sleep(1)
        return None

    def probe(self):
        path = os.path.join(os.path.dirname(os.path.abspath(self.a.wallet)), "ilock_probe.json")
        if os.path.exists(path):
            p = Wallet.load(path)
        else:
            p = Wallet("ilock-probe")
            p.save(path)
            print(f"  created probe wallet {path} ({p.address[:20]}...)")
        bal = int(self.info(p.address).get("balance", 0))
        need = (self.a.count + 10) * (ARTOSHI + 2 * FEE)
        if bal < need:
            funder = self.load(self.a.wallet)
            fi = self.info(funder.address)
            t = self.tx(funder, p.address, need * 2 - bal, int(fi.get("next_nonce", 1)))
            r = self.send(t)
            if not r.get("ok"):
                sys.exit(f"funding the probe wallet failed: {r}")
            print(f"  funding the probe wallet with {(need * 2 - bal) / ARTOSHI:.2f} ART, waiting for the block ...")
            if not self.wait_mined(t.tx_hash()):
                sys.exit("the funding was not mined in time")
        return p

    def watch_lock(self, h, timeout):
        """Seconds until /tx/<h> reports the lock, or None (mined first / timeout) -- and whether it was mined."""
        t0, end = time.time(), time.time() + timeout
        while time.time() < end:
            d = http(f"{self.node}/tx/{h}", timeout=10)
            if (d.get("instant") or {}).get("locked"):
                return time.time() - t0, False
            if d.get("block_idx") is not None:
                return None, True
            time.sleep(0.2)
        return None, False

    # -- tests ------------------------------------------------------------------------------------------------------
    def doublespend(self, p):
        print("== doublespend")
        other = self.load(self.a.wallet).address if not os.environ.get("ILOCK_TO") else os.environ["ILOCK_TO"]
        n = int(self.info(p.address).get("next_nonce", 1))
        t1 = self.tx(p, other, ARTOSHI, n)
        r = self.send(t1)
        self.check("payment accepted", r.get("ok"), r.get("msg") or r.get("error") or "")
        if not r.get("ok"):
            return
        secs, mined = self.watch_lock(t1.tx_hash(), 60)
        self.check("payment locked before its block", secs is not None,
                   f"{secs:.2f} s" if secs is not None else ("mined first" if mined else "no lock in 60 s"))
        if secs is None:
            return
        thief = Wallet("ilock-thief").address           # a fresh address: the conflicting payment's recipient
        t2 = self.tx(p, thief, ARTOSHI, n, fee=self.fee() * 2)
        for label, node in (("node", self.node), ("compare", self.cmp)):
            if not node:
                continue
            r = self.send(t2, node)
            msg = r.get("msg") or r.get("error") or ""
            self.check(f"{label}: the same nonce, twice the fee, other recipient is refused",
                       not r.get("ok") and "InstantLock" in msg, msg or "accepted!")
        d = self.wait_mined(t1.tx_hash())
        self.check("the locked payment was mined", d is not None, f"block {d.get('block_idx')}" if d else "not mined")
        d2 = http(f"{self.node}/tx/{t2.tx_hash()}")
        self.check("the conflicting payment exists nowhere", "error" in d2, d2.get("error") or "FOUND")
        if self.cmp:
            d3 = http(f"{self.cmp}/tx/{t1.tx_hash()}", timeout=60)
            self.check("compare node has the locked payment in the same block",
                       d and d3.get("block_idx") == d.get("block_idx"), f"block {d3.get('block_idx')}")

    def latency(self, p):
        print(f"== latency ({self.a.count} payments, one every {self.a.interval} s)")
        other = self.load(self.a.wallet).address
        n0 = int(self.info(p.address).get("next_nonce", 1))
        out, threads = [None] * self.a.count, []

        def watch(i, h):
            out[i] = self.watch_lock(h, 120)

        for i in range(self.a.count):
            t = self.tx(p, other, ARTOSHI // 100, n0 + i)
            r = self.send(t)
            if not r.get("ok"):
                print(f"    payment {i + 1}: refused: {r.get('msg') or r.get('error')}")
                out[i] = (None, False)
            else:
                th = threading.Thread(target=watch, args=(i, t.tx_hash()), daemon=True)
                th.start()
                threads.append(th)
            time.sleep(self.a.interval)
        for th in threads:
            th.join()
        lat = [x[0] for x in out if x and x[0] is not None]
        mined_first = sum(1 for x in out if x and x[0] is None and x[1])
        never = sum(1 for x in out if x and x[0] is None and not x[1])
        if lat:
            q = sorted(lat)
            print(f"    lock time: p50 {statistics.median(q):.2f} s, p90 {q[int(len(q) * 0.9) - 1 if len(q) > 1 else 0]:.2f} s, "
                  f"max {q[-1]:.2f} s; {len(lat)}/{self.a.count} locked, {mined_first} mined before a lock, {never} neither")
        self.check("every payment locked before its block", len(lat) == self.a.count,
                   f"{len(lat)}/{self.a.count} (mined first {mined_first}, neither {never})")

    def race(self, p, wallets=10, stall=600):
        print(f"== race ({self.a.count} double spends over {self.node} and {self.cmp})")
        if not self.cmp:
            sys.exit("race needs --compare (the second node)")
        path = os.path.join(os.path.dirname(os.path.abspath(self.a.wallet)), "ilock_race.json")
        ws = []
        if os.path.exists(path):
            with open(path) as f:
                ws = [Wallet.from_private_key("race", k) for k in json.load(f)]
        while len(ws) < wallets:
            ws.append(Wallet(f"race-{len(ws)}"))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:                    # throw-away keys in clear text: testnet only
            json.dump([w.private_key_hex for w in ws], f)
        n, last = int(self.info(p.address).get("next_nonce", 1)), None
        need = ARTOSHI // 5
        for w in ws:
            if int(self.info(w.address).get("balance", 0)) < need // 2:
                t = self.tx(p, w.address, need, n)
                r = self.send(t)
                if not r.get("ok"):
                    sys.exit(f"funding a race wallet failed: {r}")
                n, last = n + 1, t.tx_hash()
        if last and not self.wait_mined(last):
            sys.exit("the funding was not mined in time")
        height = lambda node: http(f"{node}/chainlock", timeout=15).get("tip")
        stop, gap, tips = threading.Event(), [0.0], [height(self.node)]
        h0 = tips[0]

        def watch():                                     # the longest time without a new block
            t0 = time.time()
            while not stop.is_set():
                h = height(self.node)
                if h is not None and h != tips[0]:
                    tips[0], t0 = h, time.time()
                gap[0] = max(gap[0], time.time() - t0)
                stop.wait(2)
        th = threading.Thread(target=watch, daemon=True)
        th.start()
        pairs, a, b = [], Wallet("race-a").address, Wallet("race-b").address
        busy, end = {}, time.time() + 60 * 60
        while len(pairs) < self.a.count and time.time() < end and gap[0] < stall:
            free = [w for w in ws if w.address not in busy]
            if not free:
                for w in ws:                             # its last nonce is mined: the wallet can race again
                    if int(self.info(w.address).get("nonce", 0)) >= busy[w.address]:
                        del busy[w.address]
                time.sleep(2)
                continue
            w = free[0]
            nonce = int(self.info(w.address).get("nonce", 0)) + 1
            x, y = self.tx(w, a, 10_000, nonce), self.tx(w, b, 10_000, nonce)
            res = [None, None]
            late = random.uniform(0, self.a.jitter)      # --node is usually closer: let either side win

            def go(i, t, node, wait):
                time.sleep(wait)
                res[i] = self.send(t, node)
            two = [threading.Thread(target=go, args=(0, x, self.node, late)), threading.Thread(target=go, args=(1, y, self.cmp, 0))]
            for k in two:
                k.start()
            for k in two:
                k.join()
            ok = [bool(r.get("ok")) for r in res]
            busy[w.address] = nonce
            if not any(ok):
                print(f"    pair {len(pairs) + 1}: both refused: {res[0].get('msg') or res[0].get('error')}")
            locked = None
            for _ in range(15):                          # which one do the validators lock?
                for i, t in enumerate((x, y)):
                    if any((http(f"{nd}/tx/{t.tx_hash()}", timeout=10).get("instant") or {}).get("locked") for nd in (self.node, self.cmp)):
                        locked = i
                if locked is not None:
                    break
                time.sleep(0.3)
            pairs.append((x.tx_hash(), y.tx_hash(), ok, locked))
            if len(pairs) % 5 == 0:
                print(f"    {len(pairs)} double spends, tip {tips[0]}, longest wait for a block {gap[0]:.0f} s")
            time.sleep(self.a.interval)
        both = [q for q in pairs if all(q[2])]
        self.check("double spends taken by both nodes at once", len(both) > 0, f"{len(both)} of {len(pairs)}")
        good = same = right = nlocked = 0
        end = time.time() + 900
        sent = [q for q in pairs if any(q[2])]
        for x, y, _, locked in sent:
            while True:
                m = [http(f"{self.node}/tx/{h}").get("block_idx") for h in (x, y)]
                if any(v is not None for v in m) or time.time() > end or gap[0] >= stall:
                    break
                time.sleep(3)
            c = [http(f"{self.cmp}/tx/{h}").get("block_idx") for h in (x, y)]
            if [v is not None for v in c] != [v is not None for v in m]:
                time.sleep(20)                           # its block may still be on the way to the other node
                c = [http(f"{self.cmp}/tx/{h}").get("block_idx") for h in (x, y)]
            good += sum(v is not None for v in m) == 1
            same += c == m
            if locked is not None:
                nlocked += 1
                right += m[locked] is not None
        stop.set()
        th.join(5)
        self.check("blocks went on", gap[0] < stall and (tips[0] or 0) > h0, f"{h0} -> {tips[0]}, longest wait {gap[0]:.0f} s")
        self.check("exactly one of each pair was mined", good == len(sent), f"{good}/{len(sent)}")
        self.check("both nodes have the same one in the same block", same == len(sent), f"{same}/{len(sent)}")
        self.check("the locked one is the one that was mined", right == nlocked, f"{right}/{nlocked} locked pairs")
        cl = http(f"{self.node}/chainlock")
        if cl.get("enabled"):
            lag = cl.get("tip", 0) - cl.get("locked_height", 0)
            self.check("ChainLock kept up", lag <= 20, f"lag {lag}")

    def run(self):
        print(f"== setup (node {self.node}{', compare ' + self.cmp if self.cmp else ''})")
        cl = http(f"{self.node}/chainlock")
        print(f"  chainlock: tip {cl.get('tip')}, locked {cl.get('locked_height')}, validators {cl.get('validators')}")
        p = self.probe()
        for t in self.a.tests.split(","):
            getattr(self, t.strip())(p)
        bad = [r for r in self.results if not r[1]]
        print(f"\n{len(self.results) - len(bad)} passed, {len(bad)} failed")
        return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--wallet", required=True, help="funder of the probe wallet (and the payments' recipient)")
    ap.add_argument("--node", default="http://localhost:5001")
    ap.add_argument("--compare", default="", help="a second node that must refuse the double spend too")
    ap.add_argument("--tests", default="doublespend,latency")
    ap.add_argument("--count", type=int, default=20)
    ap.add_argument("--interval", type=float, default=2.0)
    ap.add_argument("--jitter", type=float, default=0.2, help="race: --node gets its transaction up to this many seconds later")
    return Checks(ap.parse_args(argv)).run()


if __name__ == "__main__":
    sys.exit(main())
