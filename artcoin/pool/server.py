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
MAX_LINE = 4096              # bytes of one protocol line
MAX_AUTHS = 20               # user names one connection may use
SAVE_SECONDS = 60            # the PPLNS window is written this often
BATCH = 100                  # art_multisend outputs per transaction
MAX_CONNS = 2000             # miner connections in total
MAX_CONNS_PER_IP = 64        # ...and from one IP address (a farm behind one NAT)
PAYOUT_CONFIRMATIONS = 3     # a payout counts as paid once its transaction is this deep
WRITE_TIMEOUT = 10           # seconds a miner may take to read a job before it is disconnected


def header_parts(t: dict, miner: str):
    """prefix / suffix of the header JSON around the nonce (Block.compute_hash)."""
    header = {"index": t["index"], "previous_hash": t["previous_hash"], "merkle_root": t["merkle_root"],
              "timestamp": t["timestamp"], "nonce": 0, "miner": miner, "difficulty": t["difficulty"]}
    raw = json.dumps(header, sort_keys=True, separators=(",", ":"))
    i = raw.index('"nonce":0')
    return raw[:i + 8].encode(), raw[i + 9:].encode()


def _send_timeout(sock, seconds: int) -> None:
    """A timeout on SENDS only (SO_SNDTIMEO). socket.settimeout() set around a write also applied to the read the handler
    thread was blocked in at that moment: a miner quiet for 10 s was disconnected."""
    import socket as _socket
    import struct
    try:
        if os.name == "nt":
            val = struct.pack("I", seconds * 1000)
        else:
            val = struct.pack("ll", seconds, 0)
        sock.setsockopt(_socket.SOL_SOCKET, _socket.SO_SNDTIMEO, val)
    except (OSError, AttributeError, struct.error):
        pass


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
        # loaded ONCE: an encrypted pool wallet asks for its passphrase at start (or reads ARTCOIN_PASSPHRASE), never
        # again for each payout
        self.wallet = s.load_wallet(wallet_path)
        self.address = self.wallet["address"]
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
        # every share hash credited on the current tip, pool-wide: one solution counted once however many connections
        # or job ids it is sent through (all connections of one address hash the same header)
        self.seen, self.seen_tip = set(), None
        self.ip_conns = collections.Counter()
        self.state = {"balances": {}, "blocks": [], "paid": {}, "payouts": [], "pending": None, "shares": []}
        self._load()
        self.shares.extend((a, int(w)) for a, w in self.state.get("shares") or [])   # PPLNS window survives a restart
        self.total = sum(w for _, w in self.shares)      # weight of all shares kept (summing them for every share took 27 ms at a million)
        self._saved = time.time()

    # -- persistence ---------------------------------------------------------------------------------------------
    def _load(self):
        try:
            with open(self.state_path) as f:
                self.state.update(json.load(f))
        except FileNotFoundError:
            pass

    def save(self):
        """Write the state atomically and durably (fsync before the rename): balances and the payout in flight are money."""
        with self.lock:
            self.state["shares"] = [[a, w] for a, w in self.shares]
            tmp = self.state_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.state, f, indent=1, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_path)
            try:
                dfd = os.open(os.path.dirname(os.path.abspath(self.state_path)), os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass

    def accept_share(self, digest: bytes, tip: str) -> bool:
        """True the first time a share hash is seen on this tip, pool-wide."""
        with self.lock:
            if self.seen_tip != tip:
                self.seen, self.seen_tip = set(), tip
            if digest in self.seen:
                return False
            self.seen.add(digest)
            return True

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
        for c in conns:                                   # one thread each: a miner that reads slowly holds up no one
            threading.Thread(target=c.send_job, args=(clean,), daemon=True).start()
        return True

    # -- shares ------------------------------------------------------------------------------------------------------
    def credit(self, address: str, share_target: int):
        weight = MAX_TARGET // max(share_target, 1)
        with self.lock:
            self.shares.append((address, weight))
            self.total += weight
            keep = PPLNS_FACTOR * (MAX_TARGET // block_target(self.template["difficulty"]) if self.template else 1) * 4
            while self.shares and self.total - self.shares[0][1] >= keep:
                self.total -= self.shares.popleft()[1]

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
        ok = bool(isinstance(r, dict) and r.get("ok"))
        # The block is written down whatever the answer was: the node may have taken it and answered too late, another node of the
        # list may know it already, or it may win a fork later. mature() asks the chain and pays only a block that is in it. (A
        # block whose answer was lost used to be forgotten: its reward stayed with the pool and no member was paid.)
        if not ok:
            print(f"block {t['index']} not confirmed by the node ({r}): the chain decides when it is mature")
        reward = int(t["transactions"][0]["amount"])
        with self.lock:
            if any(b["hash"] == h for b in self.state["blocks"]):
                return ok
            self.state["blocks"].append({"height": t["index"], "hash": h, "reward": reward, "finder": finder,
                                         "split": self.pplns_split(reward), "status": "pending", "time": int(time.time())})
            self.save()
        if ok:
            print(f"BLOCK {t['index']} found by {finder[:14]}... reward {reward / 1e8:.8f} ART")
        self.refresh()                                   # new jobs at once: shares on the old tip are stale now
        return ok

    def save_window(self):
        """Every SAVE_SECONDS: a restart or a crash used to forget all shares since the last block or payout."""
        if time.time() - self._saved >= SAVE_SECONDS:
            self._saved = time.time()
            self.save()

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
        """One payout transaction in flight at a time. It is signed, written to the state with the balances already moved
        into it (fsync) and only then sent; until it is PAYOUT_CONFIRMATIONS deep, every call checks it and sends the SAME
        signed transaction again if the node lost it. A payout used to deduct the balances once the node had accepted it
        into its mempool (lost if the transaction was later dropped) and to sign a new one with a new nonce when the
        node's answer timed out (paid twice if the first one had been accepted)."""
        with self.lock:
            pend = self.state.get("pending")
        if pend:
            self._settle(pend)
            return
        with self.lock:
            due = sorted((a, v) for a, v in self.state["balances"].items() if v >= self.min_payout and a != self.address)
        if not due:
            return
        chunk = due[:BATCH]
        total = sum(v for _, v in chunk)
        signed = self._sign_multisend([{"to": a, "amount": v} for a, v in chunk], total)
        if signed is None:
            return
        t, txid, nonce = signed
        with self.lock:
            for a, v in chunk:
                self.state["balances"][a] -= v
                if self.state["balances"][a] == 0:
                    del self.state["balances"][a]
            self.state["pending"] = {"tx": t, "hash": txid, "nonce": nonce, "outputs": [[a, v] for a, v in chunk],
                                     "total": total, "created": int(time.time()), "sends": 0}
            self.save()                                  # durable BEFORE it leaves the process
        self._send_pending()

    def _send_pending(self):
        with self.lock:
            pend = self.state.get("pending")
            if not pend:
                return None
            pend["sends"] = int(pend.get("sends", 0)) + 1
        r = self._post("/tx/receive", pend["tx"])
        if not (isinstance(r, dict) and r.get("ok")):
            print(f"payout {pend['hash'][:16]}... not accepted (will retry): {r}")
        return r

    def _settle(self, pend):
        st = self._get(f"/tx/{pend['hash']}")
        if isinstance(st, dict) and st.get("block_idx") is not None:
            if int(st.get("confirmations", 0)) < PAYOUT_CONFIRMATIONS:
                return
            with self.lock:
                for a, v in pend["outputs"]:
                    self.state["paid"][a] = self.state["paid"].get(a, 0) + v
                self.state["payouts"].append({"tx": pend["hash"], "outputs": len(pend["outputs"]),
                                              "total": pend["total"], "time": int(time.time())})
                self.state["pending"] = None
                self.save()
            return
        if isinstance(st, dict) and st.get("status") == "pending":
            return                                        # in the mempool: wait
        if not st:                                        # node unreachable: say nothing, try again next round
            return
        # not known (lost by the node, or dropped from its mempool): the same signed transaction again. If its nonce
        # has been used, it may be by THIS payout, mined between the two questions (or known to one node of a failover
        # list and not yet to the other): restoring the balances then would pay twice. So a used nonce is only noted;
        # the balances come back after PAYOUT_CONFIRMATIONS more blocks in which /tx still does not know the payout
        # (every call asks /tx first, and a payout found there is settled as paid).
        info = self._get(f"/address/{self.address}")
        if isinstance(info, dict) and "nonce" in info and int(info["nonce"]) >= int(pend["nonce"]):
            st_ = self._get("/stats")
            height = st_.get("height") if isinstance(st_, dict) else None
            if height is None:
                return
            with self.lock:
                if pend.get("unminable_at") is None:
                    pend["unminable_at"] = int(height)
                    self.save()
                    return
            if int(height) < int(pend["unminable_at"]) + PAYOUT_CONFIRMATIONS:
                return
            again = self._get(f"/tx/{pend['hash']}")                     # one last look, just before giving back
            if not (isinstance(again, dict) and again.get("error")):
                return
            with self.lock:
                for a, v in pend["outputs"]:
                    self.state["balances"][a] = self.state["balances"].get(a, 0) + v
                self.state["pending"] = None
                self.save()
            print(f"payout {pend['hash'][:16]}... can never be mined (nonce {pend['nonce']} used by another transaction "
                  f"for {PAYOUT_CONFIRMATIONS} blocks): balances restored")
            return
        with self.lock:
            pend.pop("unminable_at", None)                # the nonce is free again: the payout can still be mined
        self._send_pending()

    def _sign_multisend(self, outputs, total):
        """(signed tx dict, tx hash, nonce) of an art_multisend paying `outputs`, or None."""
        if self._payer:
            return self._payer(outputs, total)
        w = self.wallet
        info = self._get(f"/address/{self.address}")
        if not isinstance(info, dict) or "nonce" not in info:
            return None
        if info.get("balance", 0) < total + 10_000_000:
            print("pool balance too low for the payout; waiting")
            return None
        nonce = int(info.get("next_nonce", info["nonce"] + 1))
        memo = json.dumps({"outputs": outputs}, separators=(",", ":"), sort_keys=True)
        t = self.s.build_action(w, info.get("chain_id", ""), nonce, "art_multisend", None, total, memo)
        return t, self.s.tx_hash_of(t), nonce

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
        self.auths = 0
        self.target = p.start_share_target
        self.jobs = collections.OrderedDict()
        self.wlock = threading.Lock()
        self.window = (time.time(), 0)
        self.ip = self.client_address[0] if isinstance(self.client_address, tuple) else str(self.client_address)
        _send_timeout(self.connection, WRITE_TIMEOUT)
        with p.lock:
            self.refused = len(p.conns) >= MAX_CONNS or p.ip_conns[self.ip] >= MAX_CONNS_PER_IP
            if not self.refused:
                p.ip_conns[self.ip] += 1

    def write(self, obj):
        """A miner that does not read for WRITE_TIMEOUT seconds is disconnected (a blocked write used to hold the pool)."""
        with self.wlock:
            try:
                self.wfile.write((json.dumps(obj) + "\n").encode())
                self.wfile.flush()
            except OSError:
                try:
                    self.connection.shutdown(2)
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
        self.write({"id": None, "method": "mining.notify", "params": [jid, prefix.hex(), suffix.hex(), clean]})

    def handle(self):
        if self.refused:
            self.write({"id": None, "result": None, "error": "too many connections"})
            return
        self.pool.conns.add(self)
        try:
            while True:
                line = self.rfile.readline(MAX_LINE + 1)     # (iterating over the file read a line without an end into memory for ever)
                if not line or len(line) > MAX_LINE:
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
            p = self.pool
            p.conns.discard(self)
            with p.lock:
                p.ip_conns[self.ip] -= 1
                if p.ip_conns[self.ip] <= 0:
                    del p.ip_conns[self.ip]

    def dispatch(self, method, params):
        if method == "mining.subscribe":
            return {"session": self.session, "nonce_start": self.nonce_start}
        if method == "mining.authorize":
            addr = str(params[0]).split(".")[0] if params else ""
            if not valid_address(addr):
                raise ValueError("user name must be an ART address (optionally .rigname)")
            if addr == self.address:
                return True                              # the jobs it has are still right (each new one started a thread)
            self.auths += 1
            if self.auths > MAX_AUTHS:
                raise ValueError("too many user names on one connection")
            self.address = addr
            self.jobs.clear()                            # their headers name the old user: a block found on them would be invalid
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
        d = hashlib.sha256(job["prefix"] + b"%d" % nonce + job["suffix"]).digest()
        v = int.from_bytes(d, "big")
        if v > self.target:
            raise ValueError("share above target")
        p = self.pool
        # pool-wide, by the hash: the same solution through another connection of the same address, or through another
        # job id of the same template, used to be credited again (20 connections = 20 shares)
        if not p.accept_share(d, cur["previous_hash"]):
            raise ValueError("duplicate share")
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
        # The pool wallet holds every member's unpaid balance: it is written ENCRYPTED (scrypt + AES-256-GCM, mode 0600).
        # The passphrase is asked here and at every start (or read from ARTCOIN_PASSPHRASE, e.g. a systemd credential).
        import getpass
        from ..wallet.wallet import Wallet
        pw = os.environ.get("ARTCOIN_PASSPHRASE") or ""
        while not pw:
            p1 = getpass.getpass("  Passphrase for the pool wallet (at least 12 characters): ")
            if len(p1) >= 12 and getpass.getpass("  Repeat it: ") == p1:
                pw = p1
            else:
                print("  too short or not the same: again")
        w = Wallet("pool")
        w.save(a.wallet, pw)
        print(f"pool wallet {w.address} saved (encrypted) to {a.wallet}\nSEED PHRASE (write it down offline, it is the only "
              f"backup):\n  {w.seed_phrase}\n")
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
            pool.save_window()
            if time.time() - last_pay > 600:
                pool.pay()
                last_pay = time.time()
        except Exception as e:                       # keep serving through a node restart
            print(f"pool loop: {type(e).__name__}: {e}")
        time.sleep(2)


if __name__ == "__main__":
    main()
