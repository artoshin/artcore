#!/usr/bin/env python3
"""Load test of a RUNNING ArtCoin testnet: thousands of new addresses and every kind of user transaction.

    python3 tools/stress_assets.py --wallet ~/artcoin/wallets/miner1.json --count 10000
    python3 tools/stress_assets.py --wallet ... --phases names,verify          (only some phases)
    python3 tools/stress_assets.py --wallet ... --plan                         (print the plan and the ART budget, send nothing)

Phases (default: all, in this order; each is skipped with a note until its activation height):
  wallets    create --count throw-away wallets (one file, <out>/wallets.json, mode 600) plus hub wallets
  fund       fan-out with art_multisend: funder -> hubs (100 per tx) -> every wallet (100 per tx)
  transfers  --transfers plain ART transfers between random wallets
  names      --names wallets register a random ArtName, set it as primary, renew, transfer, list and sell some
  tokens     --tokens creators make a token, token_multisend it to --token-holders wallets, holders send it on, burn
  nfts       --collections creators batch-mint --items items to random wallets, owners transfer them, an
             allowlist public mint (Merkle proofs) for --allowlist wallets
  market     --listings item owners list their item, other wallets buy, a few listings are cancelled
  vaults     --vaults locks (vesting), HTLCs (claimed with the secret) and 2-of-3 multisigs (propose + approve)
  verify     compares what the node reports with what this script expects (names, primaries, token balances,
             item owners, counts) and writes <out>/report.json

Limits it honours: POST /tx/receive takes 100 requests per minute per IP (--rate, default 95), an address may queue
25 unconfirmed transactions, a batch carries at most 100 entries, the mempool holds 5,000 transactions. Throughput is
therefore about 95 transactions a minute: the default plan (10,000 wallets) is roughly 4,000 transactions, ~45 min.

Progress is kept in <out>/state.json: a finished phase is not run again (--redo PHASE runs it again). Stopping in the
middle of a phase and starting again resends that phase (testnet ART only). The wallets file holds PRIVATE KEYS in
clear text: testnet only. Standard library plus the repo's own code (run it with the node's venv python).
"""
import argparse
import hashlib
import json
import os
import random
import string
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict, deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ARTCOIN_NO_RUST", "1")

ARTOSHI = 100_000_000
BATCH = 100
MAX_QUEUE = 25
PHASES = ["wallets", "fund", "transfers", "names", "tokens", "nfts", "market", "vaults", "verify"]
DEFAULT_HEIGHTS = {"names": 330, "artnft": 660, "assets": 1100}      # testnet; read from /assets/params when present
NAME_PRICE = {3: 10 * ARTOSHI, 4: 7 * ARTOSHI, 5: 5 * ARTOSHI, 6: 3 * ARTOSHI}


def art(sat: int) -> str:
    return f"{sat / ARTOSHI:,.8f}".rstrip("0").rstrip(".") + " ART"


def j(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


# ------------------------------------------------------------------------------------------------ node access

class Node:
    """REST access with pacing, local nonce tracking, queue limits and confirmation tracking by block scan."""

    def __init__(self, url, rate, verbose=False, get_rate=180):
        self.url, self.rate, self.verbose = url.rstrip("/"), max(1, rate), verbose
        self.get_rate = max(1, get_rate)
        self.max_pending = None
        self.sent = deque()                 # times of recent POST /tx/receive
        self.gets = deque()
        self.nonce = {}                     # address -> next nonce to use
        self.inflight = defaultdict(int)    # address -> unconfirmed count
        self.pending = {}                   # txid -> (sender, label, submitted at height)
        self.scanned = None                 # last block height scanned
        self.ok = Counter()
        self.confirmed = Counter()
        self.refused = Counter()
        self.samples = defaultdict(list)
        self.dropped = Counter()
        self.block_txs = []                 # (height, user tx count) of blocks seen while running
        self.chain_id = None
        from artcoin.validator import standalone as s
        self.s = s

    # -- plain HTTP
    def _req(self, path, data=None, timeout=20):
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(self.url + path, data=body, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json"} if data is not None else {})
        for attempt in range(8):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read().decode() or "null")
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    time.sleep(5 + 5 * attempt)
                    continue
                try:
                    return json.loads(e.read().decode())
                except Exception:
                    return {"error": f"HTTP {e.code}"}
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                time.sleep(2 + 2 * attempt)
                last = e
        return {"error": f"node unreachable: {path}"}

    def _pace(self, q, per_min):
        while True:
            now = time.time()
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) < per_min:
                q.append(now)
                return
            time.sleep(60 - (now - q[0]) + 0.05)

    def get(self, path):
        self._pace(self.gets, self.get_rate)
        return self._req(path)

    def height(self) -> int:
        # a node that is restarting answers with an error for a while: wait for it instead of crashing a run that may
        # have been waiting for hours (it crashed with KeyError 'height' when the node was restarted during the wait)
        for attempt in range(300):
            d = self.get("/stats")
            if isinstance(d, dict) and "height" in d:
                return int(d["height"])
            if attempt % 15 == 0:
                print(f"    node not answering ({(d or {}).get('error', 'no height')}); retrying ...")
            time.sleep(4)
        raise RuntimeError("node did not answer /stats for 20 minutes")

    def account(self, addr):
        return self.get(f"/address/{addr}")

    # -- sending
    def next_nonce(self, addr):
        if addr not in self.nonce:
            info = self.account(addr)
            self.chain_id = self.chain_id or info.get("chain_id", "")
            self.nonce[addr] = int(info.get("next_nonce", int(info.get("nonce", 0)) + 1))
        return self.nonce[addr]

    def build(self, w, tx_type, payload=None, amount=0, recipient=None):
        memo = "" if payload is None else j(payload)
        nonce = self.next_nonce(w["address"])          # first: on a resumed run this is what reads the chain id
        if not self.chain_id:
            self.chain_id = self.account(w["address"]).get("chain_id", "")
        return self.s.build_action(w, self.chain_id, nonce, tx_type, recipient, int(amount), memo)

    def room(self):
        """How many unconfirmed transactions this test keeps: half the node's mempool (it asks 2x the fee from 60 %)."""
        if self.max_pending is None:
            fee = self.get("/fee")
            size = fee.get("mempool_max") if isinstance(fee, dict) else None
            self.max_pending = max(25, int(size or 5000) // 2)
        return self.max_pending

    def send(self, w, tx_type, payload=None, amount=0, recipient=None, label=None, tx=None):
        """Sign and submit. Returns the txid or None (refused)."""
        addr, label = w["address"], label or tx_type
        while self.inflight[addr] >= MAX_QUEUE:
            self.scan()
            time.sleep(2)
        while len(self.pending) >= self.room():        # stay below the fill at which the node raises its fee
            self.scan()
            time.sleep(3)
        busy_until = time.time() + 900
        attempt = 0
        while attempt < 3:
            t = tx or self.build(w, tx_type, payload, amount, recipient)
            self._pace(self.sent, self.rate)
            r = self._req("/tx/receive", t) or {}
            if r.get("ok"):
                txid = self.s.tx_hash_of(t)
                self.nonce[addr] = int(t["nonce"]) + 1
                self.inflight[addr] += 1
                self.pending[txid] = (addr, label, self.scanned or 0)
                self.ok[label] += 1
                return txid
            msg = str(r.get("msg") or r.get("error") or r)
            if "Invalid nonce" in msg and "expected" in msg and tx is None:
                try:
                    self.nonce[addr] = int(msg.rsplit("expected", 1)[1].strip(" )"))
                    attempt += 1
                    continue
                except ValueError:
                    pass
            attempt += 1
            if "Too many unconfirmed" in msg:
                self.scan(); time.sleep(5); continue
            if ("Network busy" in msg or "Mempool full" in msg) and time.time() < busy_until:
                attempt -= 1                           # somebody else fills the mempool: wait for the next block
                self.scan(); time.sleep(5); continue
            break
        self.refused[label] += 1
        if len(self.samples[label]) < 5:
            self.samples[label].append(msg[:160])
        if self.verbose:
            print(f"    refused {label}: {msg[:160]}")
        return None

    # -- confirmations
    def scan(self):
        """Read the blocks mined since the last scan and mark their transactions confirmed."""
        h = self.height()
        if self.scanned is None:
            self.scanned = h
            return h
        for n in range(self.scanned + 1, h + 1):
            b = self.get(f"/block/{n}")
            txs = b.get("transactions", []) if isinstance(b, dict) else []
            self.block_txs.append((n, len(txs) - 1))
            for t in txs:
                try:
                    txid = self.s.tx_hash_of(t)
                except Exception:
                    continue
                p = self.pending.pop(txid, None)
                if p:
                    self.inflight[p[0]] -= 1
                    self.confirmed[p[1]] += 1
        self.scanned = max(self.scanned, h)
        return h

    def wait_all(self, what, timeout=1800):
        """Wait until every submitted transaction is in a block. Transactions the node no longer knows are dropped."""
        start, last_print, checked = time.time(), 0, set()
        self.scan()
        while self.pending and time.time() - start < timeout:
            time.sleep(3)
            h = self.scan()
            if time.time() - last_print > 30:
                print(f"    {what}: {len(self.pending)} unconfirmed, height {h}")
                last_print = time.time()
            for txid, (addr, label, at) in list(self.pending.items()):
                if h - at >= 6 and txid not in checked:          # 6 blocks without it: still in the mempool?
                    checked.add(txid)
                    r = self.get(f"/tx/{txid}")
                    if isinstance(r, dict) and r.get("error"):
                        self.pending.pop(txid, None)
                        self.inflight[addr] -= 1
                        self.dropped[label] += 1
                        self.nonce.pop(addr, None)             # re-read the nonce before its next transaction
        if self.pending:
            print(f"    {what}: {len(self.pending)} still unconfirmed after {timeout} s (continuing)")
        return not self.pending

    def wait_height(self, target, timeout=3600):
        start = time.time()
        while time.time() - start < timeout:
            h = self.scan()
            if h >= target:
                return True
            time.sleep(4)
        return False


# ------------------------------------------------------------------------------------------------ the test

class Stress:
    def __init__(self, a):
        self.a = a
        self.out = os.path.expanduser(a.out)
        os.makedirs(self.out, mode=0o700, exist_ok=True)
        self.node = Node(a.node, a.rate, a.verbose, a.get_rate)
        self.rng = random.Random(a.seed)
        self.state_path = os.path.join(self.out, "state.json")
        self.state = json.load(open(self.state_path)) if os.path.exists(self.state_path) else {"done": [], "model": {}}
        self.model = self.state["model"]          # what the chain should show afterwards
        self.funder = self.node.s.load_wallet(os.path.expanduser(a.wallet)) if a.wallet else None
        self.wallets, self.hubs = [], []
        self.phase_report = {}

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    # -- configuration
    def params(self):
        p = self.node.get("/assets/params")
        h = dict(DEFAULT_HEIGHTS)
        if isinstance(p, dict):
            h["assets"] = p.get("ASSETS_ACTIVATION_HEIGHT", h["assets"])
            h["names"] = p.get("ARTNAMES_ACTIVATION_HEIGHT", h["names"])
            h["artnft"] = p.get("ARTNFT_TRANSFER_HEIGHT", h["artnft"])
            for k, n in ((3, "ARTNAME_PRICE_3"), (4, "ARTNAME_PRICE_4"), (5, "ARTNAME_PRICE_5"), (6, "ARTNAME_PRICE_6")):
                if n in p:
                    NAME_PRICE[k] = p[n]
        return h

    def roles(self):
        """Disjoint slices of the wallet list, fixed by the order of the wallets file."""
        a, W = self.a, self.wallets
        r, i = {}, 0
        for name, n in (("names", a.names), ("buyers", a.listings + a.names // 10 + 5), ("tokens", a.tokens),
                        ("collections", a.collections), ("vaults", a.vaults * 3)):
            r[name] = W[i:i + n]
            i += n
        r["rest"] = W[i:] or W
        return r

    def budget(self):
        """ART each wallet gets in the fan-out (by role)."""
        a = self.a
        base = int(round(a.amount * ARTOSHI))
        need = {w["address"]: base for w in self.wallets}
        r = self.roles()
        for w in r["names"]:
            need[w["address"]] += NAME_PRICE[6] * 2 + ARTOSHI // 10          # register + renew, 8+ characters
        for w in r["buyers"]:
            need[w["address"]] += int(a.price * ARTOSHI) * 2 + ARTOSHI // 10
        for w in r["vaults"]:
            need[w["address"]] += ARTOSHI // 2
        return need

    def plan(self):
        a = self.a
        need = self.budget() if self.wallets else None
        total = sum(need.values()) if need else None
        est = (a.count // BATCH + 2 + a.transfers + a.names * 3 + a.tokens * (2 + a.token_holders // BATCH)
               + a.token_transfers + a.collections * (2 + a.items // BATCH) + a.nft_transfers + a.allowlist
               + a.listings * 2 + a.vaults * 7)
        print(f"plan: {a.count} wallets, {a.transfers} transfers, {a.names} names, {a.tokens} tokens -> "
              f"{a.token_holders} holders each, {a.token_transfers} token transfers, {a.collections} collections x "
              f"{a.items} items, {a.nft_transfers} item transfers, {a.allowlist} allowlist mints, {a.listings} "
              f"listings, {a.vaults} of each vault kind")
        print(f"      about {est:,} transactions = about {est / a.rate:.0f} minutes at {a.rate}/min")
        if total is not None:
            print(f"      ART sent out by the funder: {art(total)} (+ fees)")

    # -- phases
    def load_wallets(self):
        path = os.path.join(self.out, "wallets.json")
        if os.path.exists(path):
            d = json.load(open(path))
            self.wallets, self.hubs = d["wallets"], d["hubs"]
        return len(self.wallets) >= self.a.count

    def ph_wallets(self):
        from artcoin.wallet.wallet import Wallet
        path = os.path.join(self.out, "wallets.json")
        self.load_wallets()
        n_hubs = (self.a.count + BATCH - 1) // BATCH
        t0 = time.time()
        while len(self.wallets) < self.a.count:
            w = Wallet(f"stress-{len(self.wallets) + 1}")
            self.wallets.append({"address": w.address, "private_key_hex": w.private_key_hex, "public_key_hex": w.public_key_hex})
            if len(self.wallets) % 1000 == 0:
                print(f"    {len(self.wallets)} wallets ({time.time() - t0:.0f} s)")
        while len(self.hubs) < n_hubs:
            w = Wallet(f"stress-hub-{len(self.hubs) + 1}")
            self.hubs.append({"address": w.address, "private_key_hex": w.private_key_hex, "public_key_hex": w.public_key_hex})
        fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"wallets": self.wallets, "hubs": self.hubs}, f)
        os.replace(path + ".tmp", path)
        with open(os.path.join(self.out, "addresses.txt"), "w") as f:
            f.write("\n".join(w["address"] for w in self.wallets) + "\n")
        return f"{len(self.wallets)} wallets + {len(self.hubs)} hubs in {path}"

    def ph_fund(self):
        nd, need = self.node, self.budget()
        groups = [self.wallets[i:i + BATCH] for i in range(0, len(self.wallets), BATCH)]
        hub_txs, hub_amounts = [], []
        for hub, grp in zip(self.hubs, groups):
            outs = [{"to": w["address"], "amount": need[w["address"]]} for w in grp]
            nd.nonce.setdefault(hub["address"], 1)            # a new hub: first nonce 1
            nd.chain_id = nd.chain_id or nd.account(self.funder["address"]).get("chain_id", "")
            tx = nd.build(hub, "art_multisend", {"outputs": outs}, sum(o["amount"] for o in outs))
            hub_txs.append(tx)
            hub_amounts.append(tx["amount"] + tx["fee"])
        total = sum(hub_amounts)
        bal = int(nd.account(self.funder["address"]).get("balance", 0))
        print(f"    funder {self.funder['address'][:16]}... has {art(bal)}, needs {art(total)}")
        if bal < total + ARTOSHI:
            raise SystemExit(f"error: the funder needs at least {art(total + ARTOSHI)}; lower --amount / --count")
        # step 1: funder -> hubs
        for i in range(0, len(self.hubs), BATCH):
            outs = [{"to": h["address"], "amount": a} for h, a in zip(self.hubs[i:i + BATCH], hub_amounts[i:i + BATCH])]
            nd.send(self.funder, "art_multisend", {"outputs": outs}, sum(o["amount"] for o in outs), label="fund hubs")
        nd.wait_all("fund hubs")
        # step 2: hubs -> wallets (the transactions were signed above, with the fees the hubs were given)
        for hub, tx in zip(self.hubs, hub_txs):
            nd.send(hub, "art_multisend", tx=tx, label="fund wallets")
        nd.wait_all("fund wallets")
        for w in self.wallets:
            nd.nonce.setdefault(w["address"], 1)
        sample = self.rng.sample(self.wallets, min(20, len(self.wallets)))
        good = sum(1 for w in sample if int(nd.account(w["address"]).get("balance", 0)) >= need[w["address"]])
        return f"{len(self.wallets)} wallets funded through {len(self.hubs)} hubs; sample of {len(sample)}: {good} have their ART"

    def ph_transfers(self):
        nd, W = self.node, self.roles()["rest"]
        for _ in range(self.a.transfers):
            s, r = self.rng.sample(W, 2)
            nd.send(s, "transfer", None, 100_000, recipient=r["address"], label="transfer")   # 0.001 ART
        nd.wait_all("transfers")
        return f"{nd.confirmed['transfer']} of {self.a.transfers} transfers confirmed"

    def _rand_name(self, n=10):
        first = self.rng.choice(string.ascii_lowercase)
        return first + "".join(self.rng.choice(string.ascii_lowercase + string.digits) for _ in range(n - 1))

    def ph_names(self):
        nd, hs = self.node, self.roles()
        holders, buyers = hs["names"], hs["buyers"]
        names = self.model.setdefault("names", {})                 # name -> owner
        primary = self.model.setdefault("primary", {})             # address -> name
        price = NAME_PRICE[6]
        mine = {}
        for w in holders:
            n = self._rand_name(10)
            if nd.send(w, "name_register", {"name": n, "years": 1}, price, label="name_register"):
                mine[w["address"]] = n
        nd.wait_all("name_register")
        for w in holders:
            n = mine.get(w["address"])
            if n and nd.send(w, "name_set_primary", {"name": n}, label="name_set_primary"):
                names[n] = w["address"]
                primary[w["address"]] = n
        nd.wait_all("name_set_primary")
        for w in holders[: len(holders) // 2]:
            n = mine.get(w["address"])
            if n:
                nd.send(w, "name_renew", {"name": n, "years": 1}, price, label="name_renew")
        # 10 %: transfer to another wallet (its primary disappears from the sender)
        rest = hs["rest"]
        for w in holders[len(holders) // 2: len(holders) // 2 + len(holders) // 10]:
            n, to = mine.get(w["address"]), self.rng.choice(rest)["address"]
            if n and nd.send(w, "name_transfer", {"name": n, "to": to}, label="name_transfer"):
                names[n] = to
                primary.pop(w["address"], None)
        nd.wait_all("renew + transfer")
        # 10 %: list for sale, a buyer buys it
        h = nd.scan()
        sold = 0
        listed = []
        for w in holders[-(len(holders) // 10):] if len(holders) >= 10 else []:
            n = mine.get(w["address"])
            pr = int(self.a.price * ARTOSHI)
            lid = n and nd.send(w, "listing_create", {"kind": "name", "name": n, "price": pr, "expires": h + 2000},
                                label="list name")
            if lid:
                listed.append((lid[:16], n, w["address"], pr))
        nd.wait_all("list names")
        for (lid, n, seller, pr), b in zip(listed, buyers):
            if nd.send(b, "listing_buy", {"listing": lid}, pr, label="buy name"):
                names[n] = b["address"]
                primary.pop(seller, None)
                sold += 1
        nd.wait_all("buy names")
        self.save()
        return (f"{nd.confirmed['name_register']} registered, {nd.confirmed['name_set_primary']} primary, "
                f"{nd.confirmed['name_renew']} renewed, {nd.confirmed['name_transfer']} transferred, {sold} sold")

    def ph_tokens(self):
        nd, hs = self.node, self.roles()
        bal = self.model.setdefault("tokens", {})                 # token -> {address: units}
        made = []
        for i, w in enumerate(hs["tokens"]):
            sym = "S" + "".join(string.ascii_uppercase[(self.state.get("token_seq", 0) + i) // 26 ** k % 26] for k in range(3))
            supply = 1_000_000 * 100                               # 1,000,000.00 (2 decimals)
            tid = nd.send(w, "token_create", {"name": f"Stress Token {sym}", "symbol": sym, "decimals": 2,
                                              "supply": supply, "mintable": False}, label="token_create")
            if tid:
                made.append((tid[:16], w))
                bal[tid[:16]] = {w["address"]: supply}
        self.state["token_seq"] = self.state.get("token_seq", 0) + len(hs["tokens"])
        nd.wait_all("token_create")
        rest = hs["rest"]
        for tok, w in made:
            holders = self.rng.sample(rest, min(self.a.token_holders, len(rest)))
            for i in range(0, len(holders), BATCH):
                outs = [{"to": h["address"], "amount": 1000} for h in holders[i:i + BATCH]]   # 10.00 each
                if nd.send(w, "token_multisend", {"asset": tok, "outputs": outs}, label="token_multisend"):
                    for o in outs:
                        bal[tok][o["to"]] = bal[tok].get(o["to"], 0) + o["amount"]
                    bal[tok][w["address"]] -= 1000 * len(outs)
        nd.wait_all("token_multisend")
        by_addr = {w["address"]: w for w in self.wallets}
        moves = 0
        spendable = {t: dict(b) for t, b in bal.items()}       # confirmed balances: tokens received in this round
        for _ in range(self.a.token_transfers):                 # cannot be sent on before their block
            if not made:
                break
            tok = self.rng.choice(made)[0]
            owners = [a for a, u in spendable[tok].items() if u >= 100 and a in by_addr]
            if not owners:
                continue
            frm, to = self.rng.choice(owners), self.rng.choice(rest)["address"]
            if frm == to:
                continue
            if nd.send(by_addr[frm], "token_transfer", {"asset": tok, "to": to, "amount": 100}, label="token_transfer"):
                spendable[tok][frm] -= 100
                bal[tok][frm] -= 100
                bal[tok][to] = bal[tok].get(to, 0) + 100
                moves += 1
        for tok, w in made:
            if nd.send(w, "token_burn", {"asset": tok, "amount": 500}, label="token_burn"):
                bal[tok][w["address"]] -= 500
        nd.wait_all("token transfers")
        self.save()
        return f"{len(made)} tokens, {nd.confirmed['token_multisend']} airdrops, {moves} transfers, {nd.confirmed['token_burn']} burns"

    def ph_nfts(self):
        nd, hs = self.node, self.roles()
        items = self.model.setdefault("items", {})                # "col:n" -> owner
        rest, by_addr = hs["rest"], {w["address"]: w for w in self.wallets}
        cols = []
        creators = hs["collections"]
        for i, w in enumerate(creators):
            cid = nd.send(w, "collection_create", {"name": f"Stress Art {i + 1}", "symbol": f"SA{i + 1}",
                                                   "max_supply": self.a.items + (self.a.allowlist if i == 0 else 0),
                                                   "royalty_bps": 500, "base_uri": f"ipfs://stress{i + 1}/"},
                          label="collection_create")
            if cid:
                cols.append((cid[:16], w))
        nd.wait_all("collection_create")
        for cid, w in cols:
            n = 0
            for i in range(0, self.a.items, BATCH):
                k = min(BATCH, self.a.items - i)
                to = [self.rng.choice(rest)["address"] for _ in range(k)]
                ents = [{"to": t, "uri": f"ipfs://stress/{cid}/{n + x + 1}.json"} for x, t in enumerate(to)]
                if nd.send(w, "item_mint_batch", {"collection": cid, "items": ents}, label="item_mint_batch"):
                    for x, t in enumerate(to):
                        items[f"{cid}:{n + x + 1}"] = t
                    n += k
        nd.wait_all("item_mint_batch")
        moved = 0
        keys = list(items)
        self.rng.shuffle(keys)
        for key in keys[: self.a.nft_transfers]:               # an item moves once per round (its new owner
            owner = items[key]                                   # cannot send it before the block confirms it)
            to = self.rng.choice(rest)["address"]
            if owner not in by_addr or owner == to:
                continue
            col, tok = key.rsplit(":", 1)
            if nd.send(by_addr[owner], "item_transfer", {"collection": col, "token": int(tok), "to": to},
                       label="item_transfer"):
                items[key] = to
                moved += 1
        nd.wait_all("item_transfer")
        # allowlist public mint on the first collection
        minted_pub = 0
        if cols and self.a.allowlist:
            from artcoin.assets_cli import allowlist_tree
            cid, w = cols[0]
            lst = self.rng.sample(rest, min(self.a.allowlist, len(rest)))
            root, proofs = allowlist_tree([x["address"] for x in lst])
            pr = ARTOSHI // 100
            if nd.send(w, "collection_sale", {"collection": cid, "open": True, "price": pr, "start": 0, "end": 0,
                                              "per_address": 1, "per_tx": 1, "allowlist": root}, label="sale_open"):
                nd.wait_all("sale_open")
                for x in lst:
                    if nd.send(x, "public_mint", {"collection": cid, "qty": 1, "proof": proofs[x["address"]]}, pr,
                               label="allowlist_mint"):
                        minted_pub += 1
                outsider = self.rng.choice([r for r in rest if r not in lst] or rest)
                if nd.send(outsider, "public_mint", {"collection": cid, "qty": 1, "proof": []}, pr,
                           label="mint not on allowlist (must be refused)"):
                    print("    FAIL: a wallet outside the allowlist was allowed to mint")
                nd.wait_all("allowlist mints")
                self.model["allowlist"] = {"collection": cid, "minted": nd.confirmed["allowlist_mint"],
                                           "base": self.a.items}
        self.model["collections"] = [c for c, _ in cols]
        self.save()
        return (f"{len(cols)} collections, {sum(1 for k in items if k.split(':')[0] in dict(cols))} items minted, "
                f"{moved} transferred, {nd.confirmed['allowlist_mint']} allowlist mints")

    def ph_market(self):
        nd, hs = self.node, self.roles()
        items = self.model.get("items", {})
        by_addr = {w["address"]: w for w in self.wallets}
        pr = int(self.a.price * ARTOSHI)
        owned = [(k, o) for k, o in items.items() if o in by_addr]
        self.rng.shuffle(owned)
        seen, listed = set(), []
        for key, owner in owned:
            if len(listed) >= self.a.listings:
                break
            if owner in seen:
                continue
            seen.add(owner)
            col, tok = key.rsplit(":", 1)
            lid = nd.send(by_addr[owner], "listing_create", {"kind": "item", "collection": col, "token": int(tok),
                                                             "price": pr}, label="list item")
            if lid:
                listed.append((lid[:16], key, owner))
        nd.wait_all("list items")
        cancel = listed[: max(1, len(listed) // 10)] if listed else []
        for lid, key, owner in cancel:
            nd.send(by_addr[owner], "listing_cancel", {"listing": lid}, label="cancel listing")
        bought = 0
        for (lid, key, owner), b in zip(listed[len(cancel):], hs["buyers"]):
            if nd.send(b, "listing_buy", {"listing": lid}, pr, label="buy item"):
                items[key] = b["address"]
                bought += 1
        nd.wait_all("buy items")
        if listed[len(cancel):] and hs["buyers"]:
            # buying a listing that is already sold must be refused
            nd.send(hs["buyers"][-1], "listing_buy", {"listing": listed[len(cancel)][0]}, pr,
                    label="buy a sold listing (must be refused)")
        if cancel and hs["buyers"]:
            nd.send(hs["buyers"][-1], "listing_buy", {"listing": cancel[0][0]}, pr,
                    label="buy a cancelled listing (must be refused)")
        nd.wait_all("refusals")
        self.save()
        return f"{len(listed)} listed, {nd.confirmed['cancel listing']} cancelled, {bought} bought"

    def ph_vaults(self):
        nd, hs = self.node, self.roles()
        V = hs["vaults"]
        if len(V) < 3:
            return "skipped (--vaults 0)"
        h = nd.scan()
        amt = ARTOSHI // 100                                         # 0.01 ART
        locks, htlcs, msigs = [], [], []
        secrets = {}
        n = len(V) // 3
        for i in range(n):
            a_, b_, c_ = V[3 * i], V[3 * i + 1], V[3 * i + 2]
            lid = nd.send(a_, "lock_create", {"to": b_["address"], "amount": amt, "start": h + 2, "end": h + 12},
                          amt, label="lock_create")
            if lid:
                locks.append((lid[:16], b_))
            sec = os.urandom(32)
            hid = nd.send(b_, "htlc_create", {"to": c_["address"], "amount": amt, "hash": hashlib.sha256(sec).hexdigest(),
                                              "timeout": h + 500}, amt, label="htlc_create")
            if hid:
                htlcs.append((hid[:16], c_))
                secrets[hid[:16]] = sec.hex()
            mid = nd.send(c_, "msig_create", {"owners": sorted([a_["address"], b_["address"], c_["address"]]),
                                              "threshold": 2}, label="msig_create")
            if mid:
                msigs.append((mid[:16], c_, a_))
        nd.wait_all("vault create")
        for hid, c_ in htlcs:
            nd.send(c_, "htlc_claim", {"htlc": hid, "preimage": "00" * 32}, label="htlc wrong secret (must be refused)")
            nd.send(c_, "htlc_claim", {"htlc": hid, "preimage": secrets[hid]}, label="htlc_claim")
        props = []
        for mid, c_, a_ in msigs:
            nd.send(c_, "msig_deposit", {"msig": mid, "amount": amt * 2}, amt * 2, label="msig_deposit")
        nd.wait_all("htlc claim + msig deposit")
        for mid, c_, a_ in msigs:
            pid = nd.send(c_, "msig_propose", {"msig": mid, "to": c_["address"], "amount": amt}, label="msig_propose")
            if pid:
                props.append((pid[:16], a_))
        nd.wait_all("msig propose")
        for pid, a_ in props:
            nd.send(a_, "msig_approve", {"proposal": pid}, label="msig_approve")
        nd.wait_all("msig approve")
        nd.wait_height(h + 13)
        for lid, b_ in locks:
            nd.send(b_, "lock_claim", {"lock": lid}, label="lock_claim")
        nd.wait_all("lock claim")
        executed = sum(1 for pid, _ in props if isinstance(nd.get(f"/vault/{pid}"), dict) and nd.get(f"/vault/{pid}").get("error"))
        return (f"{nd.confirmed['lock_claim']}/{len(locks)} locks claimed, {nd.confirmed['htlc_claim']}/{len(htlcs)} HTLCs "
                f"claimed, {executed}/{len(props)} multisig payments executed")

    def ph_verify(self):
        nd, out, fails = self.node, {}, []
        rng = self.rng
        names = self.model.get("names", {})
        prim = self.model.get("primary", {})
        sample = rng.sample(sorted(names), min(50, len(names)))
        bad = [n for n in sample if (nd.get(f"/name/{n}") or {}).get("owner") != names[n]]
        out["names_checked"], out["names_wrong_owner"] = len(sample), bad
        ps = rng.sample(sorted(prim), min(50, len(prim)))
        badp = [a for a in ps if str((nd.get(f"/name/primary/{a}") or {}).get("primary") or "").replace(".art", "") != prim[a]]
        out["primary_checked"], out["primary_wrong"] = len(ps), badp
        badr = [n for n in sample if (nd.get(f"/name/resolve/{n}.art") or {}).get("address") != names[n]]
        out["resolve_wrong"] = badr
        toks = self.model.get("tokens", {})
        wrong_bal, checked = [], 0
        for tok, bal in toks.items():
            for addr in rng.sample(sorted(bal), min(10, len(bal))):
                r = nd.get(f"/assets/address/{addr}") or {}
                have = next((int(t["balance"]) for t in r.get("tokens", []) if t.get("asset") == tok), 0)
                checked += 1
                if have != bal[addr]:
                    wrong_bal.append(f"{tok} {addr[:14]}: chain {have}, expected {bal[addr]}")
        out["token_balances_checked"], out["token_balances_wrong"] = checked, wrong_bal[:20]
        items = self.model.get("items", {})
        wrong_items = []
        for key in rng.sample(sorted(items), min(60, len(items))):
            col, tok = key.rsplit(":", 1)
            r = nd.get(f"/item/{col}/{tok}") or {}
            if r.get("owner") != items[key]:
                wrong_items.append(f"{key}: chain {str(r.get('owner'))[:14]}, expected {items[key][:14]}")
        out["items_checked"], out["items_wrong"] = min(60, len(items)), wrong_items[:20]
        al = self.model.get("allowlist")
        if al:
            c = nd.get(f"/collection/{al['collection']}") or {}
            out["allowlist_collection_minted"] = c.get("minted")
            if c.get("minted") != al["base"] + al["minted"]:
                fails.append(f"allowlist collection minted {c.get('minted')}, expected {al['base'] + al['minted']}")
        st = nd.get("/stats") or {}
        out["height"], out["user_tx"], out["total_tx"] = st.get("height"), st.get("user_tx"), st.get("total_tx")
        ast = nd.get("/assets/stats") or {}
        out["asset_counts"] = ast.get("counts")
        txs = [n for _, n in nd.block_txs]
        if txs:
            out["blocks_seen"], out["max_tx_in_block"], out["avg_tx_per_block"] = len(txs), max(txs), round(sum(txs) / len(txs), 1)
        if self.a.compare:
            # a settled block (3 below the lower tip): two miners finding the same height seconds apart is normal and
            # leaves the two tips different for a block or two
            h = min(int(st.get("height", 0)), int(self._get(self.a.compare, "/stats").get("height", 0))) - 3
            a1 = (nd.get(f"/block/{h}") or {}).get("hash")
            a2 = self._get(self.a.compare, f"/block/{h}").get("hash")
            out["compare"] = {"height": h, "same_hash": a1 == a2 and a1 is not None}
            if not out["compare"]["same_hash"]:
                fails.append(f"block {h} differs between {self.a.node} and {self.a.compare}")
            for p in ("/assets/stats",):
                if j(self._get(self.a.compare, p).get("counts")) != j(ast.get("counts")) and \
                        int(self._get(self.a.compare, "/stats").get("height", -1)) == int(st.get("height", -2)):
                    fails.append(f"{p} counts differ at the same height")
        fails += [f"name {n}: wrong owner" for n in bad] + [f"primary of {a[:14]} wrong" for a in badp]
        fails += [f"resolve {n}.art wrong" for n in badr] + wrong_bal + wrong_items
        out["fails"] = fails
        ex = sorted(prim)[:5]
        if ex:
            out["examples_with_primary_name"] = {a: prim[a] + ".art" for a in ex}
        self.phase_report["verify"] = out
        return f"{len(fails)} mismatches" + (": " + "; ".join(fails[:5]) if fails else "")

    def _get(self, base, path):
        try:
            with urllib.request.urlopen(base.rstrip("/") + path, timeout=15) as r:
                return json.loads(r.read().decode())
        except Exception:
            return {}

    # -- driver
    def run(self, phases):
        nd = self.node
        heights = self.params()
        nd.scan()
        need_h = {"names": heights["names"], "tokens": heights["assets"], "nfts": heights["assets"],
                  "market": heights["assets"], "vaults": heights["assets"]}
        self.plan()
        if self.a.plan:
            self.load_wallets()
            if self.wallets:
                self.plan()
            return 0
        if not self.funder and ("fund" in phases):
            raise SystemExit("error: --wallet (the funder) is required")
        for ph in phases:
            if ph in self.state["done"] and ph not in self.a.redo and ph != "verify":
                print(f"== {ph}: already done (--redo {ph} to run it again)")
                continue
            if ph != "wallets" and not self.wallets and not self.load_wallets():
                raise SystemExit("error: run the wallets phase first")
            h = nd.scan()
            if ph in need_h and h + 1 < need_h[ph]:
                print(f"== {ph}: skipped, active from block {need_h[ph]} (now {h})")
                self.phase_report[ph] = f"skipped before block {need_h[ph]}"
                continue
            print(f"== {ph} (height {h})")
            t0 = time.time()
            res = getattr(self, "ph_" + ph)()
            dt = time.time() - t0
            print(f"   {res}  [{dt:.0f} s]")
            self.phase_report.setdefault(ph, res)
            if ph not in self.state["done"]:
                self.state["done"].append(ph)
            self.save()
        rep = {"node": self.a.node, "phases": self.phase_report, "submitted": dict(nd.ok),
               "confirmed": dict(nd.confirmed), "refused": dict(nd.refused), "dropped": dict(nd.dropped),
               "refusal_samples": dict(nd.samples)}
        with open(os.path.join(self.out, "report.json"), "w") as f:
            json.dump(rep, f, indent=1)
        print("\n== summary")
        for label in sorted(set(nd.ok) | set(nd.refused)):
            must = "must be refused" in label
            flag = ("PASS" if nd.ok[label] == 0 else "FAIL") if must else ("PASS" if nd.refused[label] == 0 and nd.dropped[label] == 0 else "WARN")
            print(f"  {flag:<4}  {label:<40} sent {nd.ok[label]:>6}  confirmed {nd.confirmed[label]:>6}  "
                  f"refused {nd.refused[label]:>5}  dropped {nd.dropped[label]:>4}")
            if nd.samples.get(label) and not must:
                print(f"        e.g. {nd.samples[label][0]}")
        v = self.phase_report.get("verify")
        if isinstance(v, dict):
            print(f"  verify: {len(v['fails'])} mismatches; report: {os.path.join(self.out, 'report.json')}")
            for a, n in (v.get("examples_with_primary_name") or {}).items():
                print(f"        {n:<16} {a}")
            return 1 if v["fails"] else 0
        return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", default=os.environ.get("ARTCOIN_NODE", "http://localhost:5001"))
    p.add_argument("--wallet", default=os.environ.get("ARTCOIN_WALLET", ""), help="funder wallet (plain JSON)")
    p.add_argument("--out", default="~/artcoin_stress")
    p.add_argument("--phases", default=",".join(PHASES))
    p.add_argument("--redo", default="", help="comma-separated phases to run again")
    p.add_argument("--compare", default="", help="second node URL checked in verify (e.g. https://seed1.artcoin.network)")
    p.add_argument("--count", type=int, default=2_500)
    p.add_argument("--amount", type=float, default=0.05, help="ART every wallet receives")
    p.add_argument("--transfers", type=int, default=1000)
    p.add_argument("--names", type=int, default=200)
    p.add_argument("--tokens", type=int, default=10)
    p.add_argument("--token-holders", type=int, default=500)
    p.add_argument("--token-transfers", type=int, default=500)
    p.add_argument("--collections", type=int, default=5)
    p.add_argument("--items", type=int, default=400, help="items per collection")
    p.add_argument("--nft-transfers", type=int, default=500)
    p.add_argument("--allowlist", type=int, default=100)
    p.add_argument("--listings", type=int, default=100)
    p.add_argument("--price", type=float, default=0.1, help="ART per listing")
    p.add_argument("--vaults", type=int, default=30)
    p.add_argument("--rate", type=int, default=95, help="POST /tx/receive per minute (node limit 100)")
    p.add_argument("--get-rate", type=int, default=180, help="REST reads per minute (node limit 200)")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--plan", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    a.redo = [x for x in a.redo.split(",") if x]
    phases = [x for x in a.phases.split(",") if x]
    for x in phases:
        if x not in PHASES:
            p.error(f"unknown phase {x}; use {','.join(PHASES)}")
    return Stress(a).run(phases)


if __name__ == "__main__":
    sys.exit(main())
