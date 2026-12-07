"""ArtCoin mining pool (docs/30-mining-pool.md).

    python -m artcoin.pool.server --node http://127.0.0.1:5001 --wallet pool_wallet.json --testnet

How it works
------------
* One block template is fetched from the node with `/mine/candidate?miner=<pool>&payout=<pool>`: the coinbase (the ART
  reward) pays the pool. The header field `miner`, which receives the block's ArtNFT, is replaced per member, so every
  member hashes its own header and the member whose share completes a block gets that block's ArtNFT directly.
* The ArtCoin proof of work is sha256(prefix + decimal(nonce) + suffix), where prefix / suffix are the header JSON on
  both sides of the nonce. A job therefore carries the two halves; the member searches nonces from its own start value.
* Members prove work with "shares": hashes below an easier share target (adjusted per connection to about one share
  every SHARE_SECONDS). A share that also meets the block target is a block, submitted to the node at once.
* PPLNS: a found block's reward (minus the pool fee) is split over the last shares worth PPLNS_FACTOR blocks of work.
  The split becomes payable when the block is COINBASE_MATURITY deep and still in the chain (an orphaned block pays
  nothing). Balances of at least MIN_PAYOUT are paid with `art_multisend` (up to 100 members per transaction).

Protocol (one JSON object per line, Stratum v1 style)
-----------------------------------------------------
  -> {"id":1,"method":"mining.subscribe","params":["agent"]}        <- {"id":1,"result":{"session":S,"nonce_start":N}}
  -> {"id":2,"method":"mining.authorize","params":["ART1...[.rig]","x"]}  <- {"id":2,"result":true}
  <- {"id":null,"method":"mining.set_target","params":["<share target, 64 hex>"]}
  <- {"id":null,"method":"mining.notify","params":[job_id, prefix_hex, suffix_hex, clean_jobs]}
  -> {"id":3,"method":"mining.submit","params":["ART1...", job_id, nonce]}  <- {"id":3,"result":true}
"""
import argparse
import collections
import copy
import hashlib
import itertools
import json
import os
import socketserver
import threading
import time

MAX_TARGET = (1 << 256) - 1
SHARE_SECONDS = 10           # aim: one share per connection every 10 s
PPLNS_FACTOR = 2             # the window holds the shares of about two blocks of work
MAX_JOBS = 8                 # jobs remembered per connection (older shares are stale)
BATCH = 100                  # art_multisend outputs per transaction


def header_parts(t: dict, miner: str):
    """prefix / suffix of the header JSON around the nonce (Block.compute_hash)."""
    header = {"index": t["index"], "previous_hash": t["previous_hash"], "merkle_root": t["merkle_root"],
              "timestamp": t["timestamp"], "nonce": 0, "miner": miner, "difficulty": t["difficulty"]}
    raw = json.dumps(header, sort_keys=True, separators=(",", ":"))
    i = raw.index('"nonce":0')
    return raw[:i + 8].encode(), raw[i + 9:].encode()


def block_target(difficulty: int) -> int:
    if difficulty <= 0:
        return MAX_TARGET
    from ..core.difficulty import compact_to_target
    return compact_to_target(difficulty)


def valid_address(a) -> bool:
    from ..core.security import is_valid_address
    return isinstance(a, str) and is_valid_address(a)


class Pool:
    def __init__(self, node: str, wallet_path: str, fee_bps: int = 100, min_payout: int = 100_000_000,
                 maturity: int = 100, state_path: str = "pool_state.json", start_share_target: int = MAX_TARGET >> 16,
                 http_get=None, http_post=None, payer=None):
        from ..validator import standalone as s
        self.s = s
        self.node = node.rstrip("/")
        self.wallet_path = wallet_path
        self.address = s.load_wallet(wallet_path)["address"]
        self.fee_bps, self.min_payout, self.maturity = fee_bps, min_payout, maturity
        self.state_path = state_path
        self.start_share_target = start_share_target
        self._get = http_get or (lambda path: s.api(self.node, path))
        self._post = http_post or (lambda path, data: s.api(self.node, path, "POST", data))
        self._payer = payer                              # tests inject a payer; None = sign with the pool wallet
        self.lock = threading.RLock()
        self.template = None
        self._template_time = 0.0
        self.template_id = 0
        self.conns = set()
        self.seq = itertools.count(1)
        self.shares = collections.deque()               # (address, weight) newest last
        self.state = {"balances": {}, "blocks": [], "paid": {}, "payouts": []}
        self._load()

    # -- persistence ---------------------------------------------------------------------------------------------
    def _load(self):
        try:
            with open(self.state_path) as f:
                self.state.update(json.load(f))
        except FileNotFoundError:
            pass

    def save(self):
        with self.lock:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.state, f, indent=1, sort_keys=True)
            os.replace(tmp, self.state_path)

    # -- templates -----------------------------------------------------------------------------------------------
    def refresh(self) -> bool:
        """Fetch a new template; returns True when connections were sent new jobs."""
        t = self._get(f"/mine/candidate?miner={self.address}&payout={self.address}")
        if not isinstance(t, dict) or "previous_hash" not in t:
            return False
        with self.lock:
            old = self.template
            clean = old is None or old["previous_hash"] != t["previous_hash"]
            if not clean and time.time() - self._template_time < 30:
                return False
            self.template, self._template_time = t, time.time()
            self.template_id += 1
            conns = list(self.conns)
        for c in conns:
            c.send_job(clean)
        return True

    # -- shares ------------------------------------------------------------------------------------------------------
    def credit(self, address: str, share_target: int):
        weight = MAX_TARGET // max(share_target, 1)
        with self.lock:
            self.shares.append((address, weight))
            keep = PPLNS_FACTOR * (MAX_TARGET // block_target(self.template["difficulty"]) if self.template else 1) * 4
            total = sum(w for _, w in self.shares)
            while self.shares and total - self.shares[0][1] >= keep:
                total -= self.shares.popleft()[1]

    def pplns_split(self, reward: int) -> dict:
        """Artoshi per member for a block reward: the newest shares worth PPLNS_FACTOR blocks of work."""
        fee = reward * self.fee_bps // 10_000
        net = reward - fee
        window = PPLNS_FACTOR * max(MAX_TARGET // block_target(self.template["difficulty"]), 1)
        weights, got = collections.Counter(), 0
        for addr, w in reversed(self.shares):
            take = min(w, window - got)
            weights[addr] += take
            got += take
            if got >= window:
                break
        if not weights:
            return {}
        total = sum(weights.values())
        split = {a: net * w // total for a, w in weights.items()}
        return {a: v for a, v in split.items() if v > 0}

    def found_block(self, job, nonce: int, h: str, finder: str):
        t = copy.deepcopy(job["template"])
        t.update(miner=finder, nonce=nonce, hash=h)
        r = self._post("/blocks/receive", t)
        ok = isinstance(r, dict) and r.get("ok")
        if not ok:
            print(f"block {t['index']} refused: {r}")
            return False
        reward = int(t["transactions"][0]["amount"])
        with self.lock:
            self.state["blocks"].append({"height": t["index"], "hash": h, "reward": reward, "finder": finder,
                                         "split": self.pplns_split(reward), "status": "pending", "time": int(time.time())})
            self.save()
        print(f"BLOCK {t['index']} found by {finder[:14]}... reward {reward / 1e8:.8f} ART")
        self.refresh()                                   # new jobs at once: shares on the old tip are stale now
        return True

    # -- maturity and payouts --------------------------------------------------------------------------------------
    def mature(self):
        st = self._get("/stats")
        tip = st.get("height") if isinstance(st, dict) else None
        if tip is None:
            return
        changed = False
        with self.lock:
            pending = [b for b in self.state["blocks"] if b["status"] == "pending"]
        for b in pending:
            if tip < b["height"] + self.maturity:
                continue
            got = self._get(f"/block/{b['height']}")
            with self.lock:
                if isinstance(got, dict) and got.get("hash") == b["hash"]:
                    b["status"] = "confirmed"
                    for a, v in b["split"].items():
                        self.state["balances"][a] = self.state["balances"].get(a, 0) + v
                elif isinstance(got, dict) and got.get("hash"):
                    b["status"] = "orphaned"
                changed = True
        if changed:
            self.save()

    def pay(self):
        with self.lock:
            due = sorted((a, v) for a, v in self.state["balances"].items() if v >= self.min_payout and a != self.address)
        for i in range(0, len(due), BATCH):
            chunk = due[i:i + BATCH]
            outputs = [{"to": a, "amount": v} for a, v in chunk]
            txid = self._send_multisend(outputs, sum(v for _, v in chunk))
            if not txid:
                break
            with self.lock:
                for a, v in chunk:
                    self.state["balances"][a] -= v
                    if self.state["balances"][a] == 0:
                        del self.state["balances"][a]
                    self.state["paid"][a] = self.state["paid"].get(a, 0) + v
                self.state["payouts"].append({"tx": txid, "outputs": len(chunk), "total": sum(v for _, v in chunk),
                                              "time": int(time.time())})
                self.save()

    def _send_multisend(self, outputs, total):
        if self._payer:
            return self._payer(outputs, total)
        w = self.s.load_wallet(self.wallet_path)
        info = self._get(f"/address/{self.address}")
        if not isinstance(info, dict) or "nonce" not in info:
            return None
        if info.get("balance", 0) < total + 10_000_000:
            print("pool balance too low for the payout; waiting")
            return None
        nonce = int(info.get("next_nonce", info["nonce"] + 1))
        memo = json.dumps({"outputs": outputs}, separators=(",", ":"), sort_keys=True)
        t = self.s.build_action(w, info.get("chain_id", ""), nonce, "art_multisend", None, total, memo)
        r = self._post("/tx/receive", t)
        if not (isinstance(r, dict) and r.get("ok")):
            print(f"payout refused: {r}")
            return None
        return self.s.tx_hash_of(t)

    def stats(self) -> dict:
        with self.lock:
            weights = collections.Counter()
            for a, w in self.shares:
                weights[a] += w
            return {"pool": self.address, "fee_bps": self.fee_bps, "min_payout": self.min_payout,
                    "height": self.template["index"] if self.template else None, "connections": len(self.conns),
                    "window_shares": dict(weights), "blocks": self.state["blocks"][-50:],
                    "balances": self.state["balances"], "paid": self.state["paid"], "payouts": self.state["payouts"][-50:]}


class Conn(socketserver.StreamRequestHandler):
    """One miner connection."""
    pool: Pool = None

    def setup(self):
        super().setup()
        p = self.pool
        self.session = next(p.seq)
        self.nonce_start = self.session << 40
        self.address = None
        self.target = p.start_share_target
        self.jobs = collections.OrderedDict()
        self.seen = set()
        self.wlock = threading.Lock()
        self.window = (time.time(), 0)

    def write(self, obj):
        with self.wlock:
            try:
                self.wfile.write((json.dumps(obj) + "\n").encode())
                self.wfile.flush()
            except OSError:
                pass

    def send_job(self, clean: bool):
        p = self.pool
        if self.address is None or p.template is None:
            return
        with p.lock:
            t = p.template
        prefix, suffix = header_parts(t, self.address)
        jid = f"{p.template_id:x}-{len(self.jobs)}"
        self.jobs[jid] = {"template": t, "prefix": prefix, "suffix": suffix}
        while len(self.jobs) > MAX_JOBS:
            self.jobs.popitem(last=False)
        if clean:
            self.seen.clear()
        self.write({"id": None, "method": "mining.notify", "params": [jid, prefix.hex(), suffix.hex(), clean]})

    def handle(self):
        self.pool.conns.add(self)
        try:
            for line in self.rfile:
                if len(line) > 4096:
                    break
                try:
                    msg = json.loads(line)
                    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or []
                except (ValueError, AttributeError):
                    break
                try:
                    res = self.dispatch(method, params)
                    self.write({"id": mid, "result": res, "error": None})
                except ValueError as e:
                    self.write({"id": mid, "result": None, "error": str(e)})
        finally:
            self.pool.conns.discard(self)

    def dispatch(self, method, params):
        if method == "mining.subscribe":
            return {"session": self.session, "nonce_start": self.nonce_start}
        if method == "mining.authorize":
            addr = str(params[0]).split(".")[0] if params else ""
            if not valid_address(addr):
                raise ValueError("user name must be an ART address (optionally .rigname)")
            self.address = addr
            threading.Timer(0.05, self._start).start()
            return True
        if method == "mining.submit":
            return self.submit(params)
        raise ValueError(f"unknown method {method}")

    def _start(self):
        self.write({"id": None, "method": "mining.set_target", "params": [f"{self.target:064x}"]})
        self.send_job(True)

    def submit(self, params):
        if self.address is None:
            raise ValueError("not authorized")
        if len(params) < 3:
            raise ValueError("submit needs [user, job_id, nonce]")
        job = self.jobs.get(params[1])
        cur = self.pool.template
        if job is None or cur is None or job["template"]["previous_hash"] != cur["previous_hash"]:
            raise ValueError("stale job")
        nonce = params[2]
        if not isinstance(nonce, int) or isinstance(nonce, bool) or nonce < 0 or nonce > 10 ** 30:
            raise ValueError("bad nonce")
        key = (params[1], nonce)
        if key in self.seen:
            raise ValueError("duplicate share")
        self.seen.add(key)
        d = hashlib.sha256(job["prefix"] + b"%d" % nonce + job["suffix"]).digest()
        v = int.from_bytes(d, "big")
        if v > self.target:
            raise ValueError("share above target")
        p = self.pool
        p.credit(self.address, self.target)
        if v <= block_target(job["template"]["difficulty"]):
            p.found_block(job, nonce, d.hex(), self.address)
        self._vardiff()
        return True

    def _vardiff(self):
        t0, n = self.window
        n += 1
        dt = time.time() - t0
        if n >= 8 or dt >= 6 * SHARE_SECONDS:
            rate = dt / max(n, 1)                                    # seconds per share
            factor = max(0.25, min(4.0, rate / SHARE_SECONDS))
            self.target = max(1, min(MAX_TARGET, int(self.target * factor)))
            self.window = (time.time(), 0)
            if factor != 1.0:
                self.write({"id": None, "method": "mining.set_target", "params": [f"{self.target:064x}"]})
        else:
            self.window = (t0, n)


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(pool: Pool, host: str, port: int) -> Server:
    handler = type("PoolConn", (Conn,), {"pool": pool})
    srv = Server((host, port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def serve_http(pool: Pool, host: str, port: int):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(pool.stats()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer((host, port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(description="ArtCoin mining pool")
    ap.add_argument("--node", default=os.environ.get("ARTCOIN_NODE", "http://127.0.0.1:5001"))
    ap.add_argument("--wallet", required=True, help="the pool's wallet: receives the coinbase, signs the payouts")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=3333, help="Stratum port (default 3333)")
    ap.add_argument("--http-port", type=int, default=8080, help="JSON statistics on GET / (0 = off)")
    ap.add_argument("--fee-bps", type=int, default=100, help="pool fee in basis points (default 100 = 1 %%)")
    ap.add_argument("--min-payout", type=float, default=1.0, help="ART a member must have earned before a payout")
    ap.add_argument("--state", default="pool_state.json")
    ap.add_argument("--testnet", action="store_true", help="testnet coinbase maturity")
    ap.add_argument("--new", action="store_true", help="create the pool wallet file (refuses to overwrite one)")
    a = ap.parse_args(argv)
    if a.new:
        if os.path.exists(a.wallet):
            raise SystemExit(f"{a.wallet} exists: not overwriting it")
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "artcoin_standalone_miner", os.path.join(os.path.dirname(__file__), "..", "miner", "standalone.py"))
        sm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sm)
        w = sm.generate_wallet("pool")
        sm.save_wallet(w, a.wallet)
        print(f"pool wallet {w['address']} saved to {a.wallet}\nSEED PHRASE (write it down, it is the only backup):\n  "
              f"{w['seed_phrase']}\n")
    from ..core import constants as C
    if a.testnet:
        from ..core.testnet import TestnetConfig
        TestnetConfig.apply()
    pool = Pool(a.node, a.wallet, a.fee_bps, int(round(a.min_payout * 1e8)), C.COINBASE_MATURITY, a.state)
    serve(pool, a.host, a.port)
    if a.http_port:
        serve_http(pool, a.host, a.http_port)
    print(f"ArtCoin pool {pool.address}: stratum+tcp://{a.host}:{a.port}  fee {a.fee_bps / 100:g} %  node {a.node}")
    last_pay = 0.0
    while True:
        try:
            pool.refresh()
            pool.mature()
            if time.time() - last_pay > 600:
                pool.pay()
                last_pay = time.time()
        except Exception as e:                       # keep serving through a node restart
            print(f"pool loop: {type(e).__name__}: {e}")
        time.sleep(2)


if __name__ == "__main__":
    main()
