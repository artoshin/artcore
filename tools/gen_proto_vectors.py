"""Writes docs/proto_vectors.json (and artcoin-rs/vectors/) -- behaviour vectors for the P2P protocol engine.

The ORACLE is the real `P2PNetwork` (handlers, `_identify`, `_penalize`, `_add_peer`) and the real
`PeerConnection._process_buf` (rate limit, solicited blocks).  Only the outside world is faked: sockets (nothing is
sent over a network; `send` records), the clock (`p2p.time`), `Block/Transaction.from_dict` and the chain
(scripted verdicts by hash prefix, see FakeChain).  The Rust `artcoin-net` engine must reproduce, after EVERY step,
the messages sent and the whole observable peer state.

Known, documented simplification: payload fields of the wrong type make Python raise `TypeError`/`KeyError` and answer
`reject {cmd, reason: <python exception text>}`.  The vectors keep the `reject` but the Rust side only has to send a
`reject` with the same `cmd` (the text is a CPython message).  Floats are not used.

Usage: python3 tools/gen_proto_vectors.py [out.json]"""
import json, os, random, sys, types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
from artcoin.network import p2p as P  # noqa: E402
from artcoin.core import models as M  # noqa: E402

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "proto_vectors.json")
ATTEST_NEW = "Attestation accepted"
CLOCK = [1_000_000.0]


def canon(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


# ── fakes ────────────────────────────────────────────────────────────────────────────────────────────────────
class FakeBlk:
    def __init__(self, index, h): self.index, self.hash = index, h
    def to_dict(self): return {"index": self.index, "hash": self.hash}


class FakeTx:
    def __init__(self, d): self.d = d
    def tx_hash(self): return self.d["hash"]
    def to_dict(self): return self.d


def _parse_block(d):
    if not isinstance(d, dict) or not isinstance(d["index"], int) or not isinstance(d["hash"], str):
        raise ValueError("bad block")
    return FakeBlk(d["index"], d["hash"])


def _parse_tx(d):
    if not isinstance(d, dict) or not isinstance(d["hash"], str):
        raise ValueError("bad tx")
    return FakeTx(d)


M.Block.from_dict = staticmethod(_parse_block)
M.Transaction.from_dict = staticmethod(_parse_tx)


class FakePool(list):
    """The part of core/mempool.py the protocol code asks for."""
    @property
    def by_hash(self): return {t.tx_hash(): t for t in reversed(self)}


class FakeChain:
    chain_id = "testchain"
    """Verdicts by hash prefix: block ok*/orp*/bad*/boom*, tx ok*/sig*/pkf*/bad*/boom*, attestation new*/dup*/sig*/dnm*/bad*/boom*."""
    def __init__(self, n, side, pending, pool):
        self.chain = [FakeBlk(i, f"h{i}") for i in range(n)]
        self.side_blocks = set(side)
        self.pending_tx = FakePool(FakeTx(d) for d in pending)
        self.attestation_pool = {i: FakeTx(d) for i, d in enumerate(pool)}

    @property
    def height(self): return len(self.chain) - 1

    def submit_block(self, b):
        if b.hash.startswith("boom"): raise RuntimeError("boom")
        if b.hash.startswith("ok"):
            if b.index == len(self.chain): self.chain.append(b)
            return True, "accepted"
        if b.hash.startswith("orp"): return False, "Orphan block"
        return False, "invalid block"

    def add_transaction(self, tx):
        h = tx.d["hash"]
        if h.startswith("boom"): raise RuntimeError("boom")
        if h.startswith("ok"):
            self.pending_tx.append(tx); return True, "ok"
        if h.startswith("sig"): return False, "Invalid Signature"
        if h.startswith("pkf"): return False, "Invalid public key format"
        return False, "rejected"

    def add_attestation(self, tx):
        h = tx.d["hash"]
        if h.startswith("boom"): raise RuntimeError("boom")
        if h.startswith("new"): return True, ATTEST_NEW
        if h.startswith("dup"): return True, "already known"
        if h.startswith("sig"): return False, "bad signature"
        if h.startswith("dnm"): return False, "key does not match"
        return False, "rejected"


class _Sock:
    def shutdown(self, *_): pass
    def close(self): pass


OUTBOX = []


class FakePeer(P.PeerConnection):
    def start(self): pass                                  # no threads
    def send(self, command, payload):
        if not self.connected: return False
        OUTBOX.append([self.pid, command, canon(payload)])
        return True


P.PeerConnection = FakePeer
P.P2PNetwork.REQUIRE_AUTH = False        # conformance vectors: scripted peers have no keys (peer authentication is tested by test_p2p_auth.py)
P.time = types.SimpleNamespace(time=lambda: CLOCK[0], sleep=lambda s: None)


def snapshot(net, chain):
    peers = []
    for p in net.peers.values():
        peers.append({"id": p.pid, "connected": p.connected, "handshaked": p.handshaked, "version": int(p.version),
                      "score": p.misbehavior_score, "expected": p.expected_blocks, "sync_until": p.sync_until,
                      "listen": p.listen_addr, "node_id": p.node_id, "msg_count": p._msg_count})
    return {"peers": peers, "known": sorted(net.known_peers), "self": sorted(net._self_addrs),
            "banned": {k: v for k, v in sorted(net.banned.items())}, "height": chain.height,
            "seeds": sorted(net.seeds)}


# ── scenario drivers ─────────────────────────────────────────────────────────────────────────────────────────
def run(scn):
    c = scn["chain"]
    chain = FakeChain(c["n"], c["side"], c["pending"], c["pool"])
    net = P.P2PNetwork("0.0.0.0", 6001, [chain], testnet=True, max_peers=scn["max_peers"])
    net.node_id = scn["node_id"]
    for s in scn["seeds"]:
        net.seeds.add(s)
    for k in scn["known"]:
        net.known_peers.add(k)
    objs, steps = {}, []
    for st in scn["steps"]:
        CLOCK[0] = st["t"]
        OUTBOX.clear()
        res = {}
        if st["op"] == "add_peer":
            p = net._add_peer(_Sock(), (st["ip"], st["port"]), outbound=st["outbound"], listen=st["listen"])
            res["added"] = p is not None
            if p is not None:
                p.pid = st["id"]; objs[st["id"]] = p
        elif st["op"] == "msg":
            p = objs.get(st["peer"])
            if p is None:                       # that peer was refused (banned / full): nothing to deliver to
                res["skipped"] = True
            else:
                p._buf += P.encode_msg(st["cmd"], st["payload"])
                p._process_buf()
        steps.append({"out": [list(o) for o in OUTBOX], "state": snapshot(net, chain), **res})
        # getpeers answers are shuffled by Python: store them sorted, the Rust side compares sorted
        for o in steps[-1]["out"]:
            if o[1] == "peers":
                d = json.loads(o[2]); d["peers"] = sorted(d["peers"]); o[2] = canon(d)
    return steps


def pick(r, xs): return xs[r.randrange(len(xs))]


def rand_scenario(r, kind):
    n = r.randrange(1, 12)
    side = [f"s{i}" for i in range(r.randrange(0, 3))]
    pending = [{"hash": f"tx{i}", "v": i} for i in range(r.randrange(0, 3))]
    pool = [{"hash": f"new{i}", "v": i} for i in range(r.randrange(0, 4))]
    scn = {"max_peers": r.choice([2, 3, 50]), "node_id": "m" + "%02d" % r.randrange(50),
           "seeds": [], "known": ["1.1.1.1:1", "2.2.2.2:2"] if r.random() < .5 else [],
           "chain": {"n": n, "side": side, "pending": pending, "pool": pool}, "steps": []}
    t = 1_000_000.0 + r.randrange(1000)
    ids = []
    ips = ["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"]

    def step(**kw):
        nonlocal t
        t += r.choice([0, 0, 0.5, 1, 7, 61, 100000]) if kind == "random" else 0.1
        scn["steps"].append({"t": t, **kw})

    def new_peer():
        pid = len(ids) + 1
        ids.append(pid)
        ob = r.random() < .5
        port = 7000 + pid
        step(op="add_peer", id=pid, ip=pick(r, ips), port=port, outbound=ob,
             listen=(f"{pick(r, ips)}:{6001 + pid}" if ob else None))
        if r.random() < .8:       # most peers introduce themselves (nothing else is processed before version / verack)
            step(op="msg", peer=pid, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": f"n{pid}x{r.randrange(99)}",
                                                              "addr": f"10.{r.randrange(200)}.{pid}.1:{6001 + pid}"})
            step(op="msg", peer=pid, cmd="verack", payload={"chain_id": "testchain", "height": r.randrange(0, n + 3), "node_id": f"n{pid}"})
        return pid

    for _ in range(r.randrange(1, 4)):
        new_peer()

    def hsh(): return r.choice([f"h{r.randrange(0, n + 3)}", "zz", f"s{r.randrange(3)}"])

    def inv_item():
        it = {"type": r.choice(["block"] * 6 + ["tx"]), "height": r.randrange(-1, n + 6)}
        if r.random() < .8: it["hash"] = hsh()
        return it

    def block_payload():
        idx = r.randrange(0, n + 4)
        pfx = r.choice(["ok", "ok", "orp", "bad", "boom"])
        return {"block": {"index": r.choice([idx, n]), "hash": f"{pfx}{r.randrange(10)}"}}

    def tx_payload(pfxs):
        return {"tx": {"hash": f"{r.choice(pfxs)}{r.randrange(10)}"}}

    def version_payload():
        d = {"version": r.choice([3, 3, 3, 4, 2, 1, 0, -5, "x", None, 2**40]), "node_id": r.choice([None, "m07", "a01", "zz9", "m01"]),
             "chain_id": r.choice(["testchain"] * 60 + ["other-chain", None, "", 5])}
        if r.random() < .01: del d["chain_id"]
        if r.random() < .7: d["addr"] = r.choice(["1.2.3.4:6001", "10.0.0.1:6002", "bad", 5, None, "10.0.0.2:6003"])
        return d

    def msg_payload():
        c = pick(r, ["version", "verack", "getblocks", "inv", "getdata", "block", "tx", "attest", "ping", "pong",
                     "getpeers", "peers", "weird", "block", "block", "inv"])
        if c == "version": return c, version_payload()
        if c == "verack":
            d = {"height": r.choice([0, n - 1, n + 5, "x", None, -1]), "chain_id": r.choice(["testchain"] * 60 + ["other-chain", None])}
            if r.random() < .01: del d["chain_id"]
            if r.random() < .5: d["node_id"] = r.choice([None, "m07", "a01", "zz9", "m01"])
            return c, d
        if c == "getblocks":
            d = {}
            if r.random() < .9: d["from_height"] = r.choice([0, 1, n, n + 3, -1, -3, -100, "x"])
            if r.random() < .8: d["limit"] = r.choice([1, 2, 5, 500, 10**6, 0, -1, -4])
            return c, d
        if c == "inv": return c, {"items": [inv_item() for _ in range(r.randrange(0, 7))]} if r.random() < .9 else {"items": r.choice(["x", [{}], [3], [{"type": "block"}]])}
        if c == "getdata":
            its = [{"type": r.choice(["block", "block", "tx"]), "height": r.randrange(-1, n + 2),
                    "hash": r.choice(["tx0", "tx1", "nope", ""])} for _ in range(r.randrange(0, 4))]
            if r.random() < .1: its.append({"height": 1})
            return c, {"items": its}
        if c == "block": return c, block_payload() if r.random() < .93 else r.choice([{}, {"block": 5}, {"block": {"index": "x", "hash": "ok1"}}])
        if c == "tx": return c, tx_payload(["ok", "ok", "sig", "pkf", "bad", "boom"]) if r.random() < .93 else r.choice([{}, {"tx": 3}])
        if c == "attest": return c, tx_payload(["new", "dup", "sig", "dnm", "bad", "boom"]) if r.random() < .93 else r.choice([{}, {"tx": []}])
        if c == "ping": return c, r.choice([{"nonce": r.randrange(100)}, {}])
        if c == "peers":
            return c, {"peers": r.choice([["5.5.5.5:5", "bad", "1.1.1.1:1", "m:7", 3], None, [], "x"][:3]
                                          + [["9.9.9.9:9"] * 3, [f"{i}.0.0.1:80" for i in range(120)]])}
        return c, {}

    for _ in range(r.randrange(10, 60) if kind == "random" else 0):
        k = r.random()
        if k < .06 and len(ids) < 6:
            new_peer()
        else:
            cmd, pl = msg_payload()
            step(op="msg", peer=pick(r, ids), cmd=cmd, payload=pl)
    return scn


def handcrafted():
    out = []

    def base(**kw):
        d = {"max_peers": 50, "node_id": "mmm", "seeds": [], "known": [], "steps": [],
             "chain": {"n": 5, "side": ["side1"], "pending": [{"hash": "tx0"}], "pool": [{"hash": "new0"}, {"hash": "new1"}]}}
        d.update(kw); return d
    t = [1_000_000.0]

    def add(s, op, **kw):
        t[0] += 1; s["steps"].append({"t": t[0], "op": op, **kw})

    # 1. handshake, both directions, then a sync that finishes and one that hits an orphan
    s = base()
    add(s, "add_peer", id=1, ip="10.0.0.1", port=7001, outbound=False, listen=None)
    add(s, "msg", peer=1, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": "other", "addr": "10.0.0.1:6001"})
    add(s, "msg", peer=1, cmd="verack", payload={"chain_id": "testchain", "height": 9, "node_id": "other"})
    add(s, "msg", peer=1, cmd="inv", payload={"items": [{"type": "block", "height": h, "hash": f"x{h}"} for h in range(5, 10)]})
    for h in range(5, 10):
        add(s, "msg", peer=1, cmd="block", payload={"block": {"index": h, "hash": f"ok{h}"}})
    add(s, "msg", peer=1, cmd="block", payload={"block": {"index": 20, "hash": "orp20"}})
    add(s, "msg", peer=1, cmd="block", payload={"block": {"index": 21, "hash": "orp21"}})   # within 5 s: no second getblocks
    out.append(("handshake_and_sync", s))
    # 2. misbehaviour until banned, then reconnect attempt
    s = base()
    add(s, "add_peer", id=1, ip="6.6.6.6", port=1, outbound=False, listen=None)
    for i in range(11):
        add(s, "msg", peer=1, cmd="block", payload={"block": {"index": 99, "hash": f"bad{i}"}})
    add(s, "add_peer", id=2, ip="6.6.6.6", port=2, outbound=False, listen=None)
    add(s, "add_peer", id=3, ip="7.7.7.7", port=3, outbound=False, listen=None)
    s["steps"].append({"t": t[0] + 86400 - 5, "op": "add_peer", "id": 4, "ip": "6.6.6.6", "port": 4, "outbound": False, "listen": None})
    s["steps"].append({"t": t[0] + 86400 + 5, "op": "add_peer", "id": 5, "ip": "6.6.6.6", "port": 5, "outbound": False, "listen": None})
    out.append(("ban_and_expiry", s))
    # 3. self connection + duplicate links in both initiator orders
    for me, other in (("aaa", "zzz"), ("zzz", "aaa")):
        s = base(node_id=me)
        add(s, "add_peer", id=1, ip="10.0.0.1", port=7001, outbound=True, listen="10.0.0.1:6001")
        add(s, "msg", peer=1, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": other})
        add(s, "add_peer", id=2, ip="10.0.0.1", port=7002, outbound=False, listen=None)
        add(s, "msg", peer=2, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": other, "addr": "10.0.0.1:6001"})
        add(s, "add_peer", id=3, ip="10.0.0.9", port=7003, outbound=True, listen="10.0.0.9:6001")
        add(s, "msg", peer=3, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": me, "addr": "10.0.0.9:6001"})   # ourselves
        add(s, "add_peer", id=4, ip="10.0.0.8", port=7004, outbound=False, listen=None)
        add(s, "msg", peer=4, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": me, "addr": "10.0.0.8:6001"})
        add(s, "msg", peer=4, cmd="getpeers", payload={})
        out.append((f"duplicate_links_{me}", s))
    # 4. getblocks slicing, negative and huge arguments
    s = base()
    add(s, "add_peer", id=1, ip="10.0.0.1", port=1, outbound=False, listen=None)
    for fh, lim in [(0, 2), (3, 500), (4, 1), (5, 5), (-2, 500), (-3, 2), (-9, 500), (1, -1), (2, 0), (0, 10**9), (3, -2), (-1, -1)]:
        add(s, "msg", peer=1, cmd="getblocks", payload={"from_height": fh, "limit": lim})
    add(s, "msg", peer=1, cmd="getblocks", payload={})
    out.append(("getblocks_slicing", s))
    # 5. rate limit: 1000 non-block messages per 60 s window, solicited blocks exempt
    s = base()
    add(s, "add_peer", id=1, ip="10.0.0.1", port=1, outbound=False, listen=None)
    for i in range(1001):
        s["steps"].append({"t": 2_000_000.0 + i * 0.01, "op": "msg", "peer": 1, "cmd": "pong", "payload": {}})
    out.append(("rate_limit", s))
    s = base()
    add(s, "add_peer", id=1, ip="10.0.0.1", port=1, outbound=False, listen=None)
    for i in range(999):
        s["steps"].append({"t": 2_000_000.0 + i * 0.01, "op": "msg", "peer": 1, "cmd": "pong", "payload": {}})
    s["steps"].append({"t": 2_000_061.0, "op": "msg", "peer": 1, "cmd": "pong", "payload": {}})    # window expired
    for i in range(3):
        s["steps"].append({"t": 2_000_062.0, "op": "msg", "peer": 1, "cmd": "ping", "payload": {"nonce": i}})
    out.append(("rate_window", s))
    # 7. exact time boundaries: flood window (60.0), fork request spacing (5.0), ban expiry, and the height - 30 start
    s = base()
    s["steps"].append({"t": 2_000_000.0, "op": "add_peer", "id": 1, "ip": "10.0.0.1", "port": 1, "outbound": False, "listen": None})
    for i in range(1000):
        s["steps"].append({"t": 2_000_010.0, "op": "msg", "peer": 1, "cmd": "pong", "payload": {}})
    s["steps"].append({"t": 2_000_060.0, "op": "msg", "peer": 1, "cmd": "pong", "payload": {}})   # exactly 60 s after the window start
    out.append(("window_exactly_60", s))
    for n in (5, 30, 31, 32, 40):
        s = base(chain={"n": n, "side": [], "pending": [], "pool": []})
        s["steps"].append({"t": 3_000_000.0, "op": "add_peer", "id": 1, "ip": "10.0.0.1", "port": 1, "outbound": False, "listen": None})
        for k, dt in enumerate((1.0, 5.0, 5.0, 4.99, 5.01)):
            s["steps"].append({"t": 3_000_000.0 + 10 + sum((1.0, 5.0, 5.0, 4.99, 5.01)[:k]) + dt, "op": "msg", "peer": 1, "cmd": "block",
                               "payload": {"block": {"index": n + 50 + k, "hash": f"orp{k}"}}})
        out.append((f"fork_request_spacing_{n}", s))
    s = base()
    s["steps"].append({"t": 4_000_000.0, "op": "add_peer", "id": 1, "ip": "6.6.6.6", "port": 1, "outbound": False, "listen": None})
    for i in range(10):
        s["steps"].append({"t": 4_000_001.0, "op": "msg", "peer": 1, "cmd": "block", "payload": {"block": {"index": 99, "hash": f"bad{i}"}}})
    for k, dt in enumerate((86400 - 1.0, 86400.0)):       # the ban was set at t = 4_000_001 + 86400
        s["steps"].append({"t": 4_000_001.0 + dt, "op": "add_peer", "id": 2 + k, "ip": "6.6.6.6", "port": 2 + k, "outbound": False, "listen": None})
    out.append(("ban_expiry_exact", s))
    # 8. size caps: 500 needed per inv, getdata in chunks of 50, expected_blocks capped at 1000, getdata reads 50 items
    s = base(chain={"n": 600, "side": [], "pending": [{"hash": "tx0"}], "pool": []})
    add(s, "add_peer", id=1, ip="10.0.0.1", port=1, outbound=False, listen=None)
    for rep in range(3):
        add(s, "msg", peer=1, cmd="inv", payload={"items": [{"type": "block", "height": 700 + rep * 1000 + k, "hash": f"x{rep}_{k}"} for k in range(600)]})
    for k in range(5):
        add(s, "msg", peer=1, cmd="block", payload={"block": {"index": 5000 + k, "hash": f"orp{k}"}})
    add(s, "msg", peer=1, cmd="getdata", payload={"items": [{"type": "block", "height": k % 600} for k in range(60)]})
    add(s, "msg", peer=1, cmd="getdata", payload={"items": [{"type": "tx", "hash": "tx0"}] * 3 + [{"type": "block", "height": 1}] * 49})
    for fh, lim in [(0, 600), (0, 501), (0, 500), (10, 10**6), (-100, 600), (590, 600)]:
        add(s, "msg", peer=1, cmd="getblocks", payload={"from_height": fh, "limit": lim})
    out.append(("size_caps", s))
    # 9. negative indices into the chain (n = 5): -5 is the first block, -6 is out of range
    s = base()
    add(s, "add_peer", id=1, ip="10.0.0.1", port=1, outbound=False, listen=None)
    for h in (-1, -5, -6, -7):
        add(s, "msg", peer=1, cmd="inv", payload={"items": [{"type": "block", "height": h, "hash": "other"}]})
    for h in (-5, -6):
        add(s, "msg", peer=1, cmd="getdata", payload={"items": [{"type": "block", "height": h}]})
    out.append(("negative_indices", s))
    # 10. tx / attestation verdict strings that cost reputation, all the way to a ban
    s = base()
    add(s, "add_peer", id=1, ip="10.0.0.1", port=1, outbound=False, listen=None)
    add(s, "add_peer", id=2, ip="10.0.0.2", port=2, outbound=False, listen=None)
    add(s, "msg", peer=2, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": "p2"})
    for k in ("pkf1", "sig1", "bad1", "ok1", "pkf2", "sig2", "pkf3", "sig3", "pkf4", "sig4", "pkf5", "sig5", "pkf6", "sig6", "pkf7"):
        add(s, "msg", peer=1, cmd="tx", payload={"tx": {"hash": k}})
    out.append(("tx_penalties", s))
    # 11. seeds and known peers that turn out to be ourselves
    s = base(seeds=["10.0.0.9:6001", "10.0.0.7:6001"], known=["10.0.0.9:6001", "10.0.0.7:6001", "10.0.0.1:6001"])
    add(s, "add_peer", id=1, ip="10.0.0.9", port=7003, outbound=True, listen="10.0.0.9:6001")
    add(s, "msg", peer=1, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": "mmm", "addr": "10.0.0.9:6001"})
    add(s, "add_peer", id=2, ip="10.0.0.7", port=7004, outbound=False, listen=None)
    add(s, "msg", peer=2, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": "mmm", "addr": "10.0.0.7:6001"})
    add(s, "add_peer", id=3, ip="10.0.0.1", port=7005, outbound=False, listen=None)
    add(s, "msg", peer=3, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": "q", "addr": "10.0.0.1:6001"})
    add(s, "msg", peer=3, cmd="getpeers", payload={})
    out.append(("self_in_seeds", s))
    # 12. we dialled ourselves (outbound, not yet handshaked) and the same node also dialled us: both links must go
    s = base(known=["10.0.0.9:6001"])
    add(s, "add_peer", id=1, ip="10.0.0.9", port=6001, outbound=True, listen="10.0.0.9:6001")
    add(s, "add_peer", id=2, ip="10.0.0.5", port=7010, outbound=True, listen="10.0.0.5:6001")
    add(s, "add_peer", id=3, ip="10.0.0.9", port=7011, outbound=False, listen=None)
    add(s, "msg", peer=3, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": "mmm", "addr": "10.0.0.9:6001"})
    add(s, "msg", peer=2, cmd="ping", payload={"nonce": 1})
    out.append(("self_dial_twins", s))
    # 13. peers on another chain are refused at the handshake (version AND verack), a missing or non-string chain_id too
    s = base()
    for pid in range(1, 7):
        add(s, "add_peer", id=pid, ip=f"10.1.0.{pid}", port=pid, outbound=False, listen=None)
    add(s, "msg", peer=1, cmd="version", payload={"version": 3, "chain_id": "othernet", "node_id": "x1"})
    add(s, "msg", peer=2, cmd="version", payload={"version": 3, "node_id": "x2"})
    add(s, "msg", peer=3, cmd="version", payload={"version": 3, "chain_id": 7, "node_id": "x3"})
    add(s, "msg", peer=4, cmd="verack", payload={"height": 99, "chain_id": "othernet", "node_id": "x4"})
    add(s, "msg", peer=5, cmd="verack", payload={"height": 99, "node_id": "x5"})
    add(s, "msg", peer=6, cmd="version", payload={"version": 3, "chain_id": "testchain", "node_id": "x6"})
    add(s, "msg", peer=6, cmd="ping", payload={"nonce": 1})
    add(s, "msg", peer=1, cmd="ping", payload={"nonce": 2})        # a dropped peer's object lives on: nothing is sent to it
    out.append(("wrong_chain", s))
    # 6. max_peers
    s = base(max_peers=2)
    for i in range(1, 4):
        add(s, "add_peer", id=i, ip=f"10.0.0.{i}", port=i, outbound=False, listen=None)
    out.append(("max_peers", s))
    return out


def build():
    scenarios = []
    for name, s in handcrafted():
        scenarios.append({"name": name, **s, "steps_out": run(s)})
    r = random.Random(20261101)
    for i in range(150):
        s = rand_scenario(r, "random" if i % 3 else "dense")
        scenarios.append({"name": f"random_{i}", **s, "steps_out": run(s)})
    return {
        "spec": "Python P2PNetwork + PeerConnection._process_buf are the oracle; chain and clock are scripted. "
                "Per step: messages sent (peer id, command, canonical payload) and the whole peer state.",
        "scenarios": scenarios,
    }


if __name__ == "__main__":
    data = build()
    text = json.dumps(data, separators=(",", ":"))
    with open(OUT, "w") as f:
        f.write(text)
    vec = os.path.join(ROOT, "artcoin-rs", "vectors", "proto_vectors.json")
    if os.path.isdir(os.path.dirname(vec)) and os.path.abspath(OUT) != os.path.abspath(vec):
        with open(vec, "w") as f:
            f.write(text)
    n = sum(len(s["steps"]) for s in data["scenarios"])
    print("wrote", OUT, f"({len(text)//1024} KiB): {len(data['scenarios'])} scenarios, {n} steps")
