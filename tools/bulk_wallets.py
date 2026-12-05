#!/usr/bin/env python3
"""Create N new wallets and fund each of them with a small amount of ART from one existing wallet.

    python3 tools/bulk_wallets.py --node http://localhost:5001 \
        --wallet ~/nodes/node1/testnet_data/miner_wallet.json --count 2000 --amount 0.1 --out ~/bulk_wallets

What it does
  1. Creates `--count` wallets (one JSON file each in `--out`, plus `addresses.txt`). Existing files are kept, so
     re-running never creates duplicates and never overwrites a wallet.
  2. Sends `--amount` ART to every address with ordinary signed transfers, signed locally and submitted with
     POST /tx/receive. A transfer carries ONE recipient, so 2000 wallets are 2000 transactions.
  3. Honours the node's limits: at most MAX_PENDING_PER_SENDER (25) unconfirmed transactions per sender, and the
     /tx/receive rate limit (100 per minute per client; this script stays under `--rate`, default 90).
  4. Is RESUMABLE: progress is stored in `<out>/progress.json` and a transfer is counted as done only after the
     chain has confirmed it. Stop it any time (Ctrl+C) and run the same command again.

Expect about 2000 / 90 per minute = 23 minutes. Do not use the sending wallet for anything else while it runs
(its transaction numbering is tracked sequentially). The wallet files contain PRIVATE KEYS unencrypted: the folder is
created with mode 700 and every file with mode 600. Keep it safe, or delete it when you are done.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from artcoin.core.units import art_to_artoshi, artoshi_to_str          # noqa: E402
from artcoin.wallet.wallet import Wallet                                # noqa: E402


def http(method: str, url: str, body=None):
    """(status, json) -- status 0 means the node cannot be reached."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


# -- 1. create the wallets -----------------------------------------------------------------------------------------

def create_wallets(out: str, count: int) -> list:
    os.makedirs(out, mode=0o700, exist_ok=True)
    os.chmod(out, 0o700)
    have = sorted(f for f in os.listdir(out) if f.startswith("wallet_") and f.endswith(".json"))
    start = time.time()
    for i in range(len(have) + 1, count + 1):
        path = os.path.join(out, f"wallet_{i:04d}.json")
        if os.path.exists(path):
            continue                                            # never overwrite
        w = Wallet(f"bulk-{i:04d}")
        w.save(path)
        os.chmod(path, 0o600)
        if i % 200 == 0:
            print(f"  created {i}/{count} wallets ({time.time() - start:.0f}s)", flush=True)
    addrs = []
    for f in sorted(x for x in os.listdir(out) if x.startswith("wallet_") and x.endswith(".json"))[:count]:
        with open(os.path.join(out, f)) as fh:
            addrs.append(json.load(fh)["address"])
    with open(os.path.join(out, "addresses.txt"), "w") as fh:
        fh.write("\n".join(addrs) + "\n")
    print(f"{len(addrs)} wallets ready in {out} (addresses.txt lists them)")
    return addrs


# -- 2. fund them --------------------------------------------------------------------------------------------------

class Progress:
    def __init__(self, path):
        self.path = path
        self.d = {"done": {}, "inflight": None}
        if os.path.exists(path):
            with open(path) as f:
                self.d = json.load(f)

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.d, f)
        os.replace(tmp, self.path)


class Pacer:
    """Keeps the number of POSTs in any 60 seconds under the node's rate limit."""
    def __init__(self, per_minute):
        self.per_minute, self.stamps = per_minute, deque()

    def wait(self):
        now = time.time()
        while self.stamps and now - self.stamps[0] > 60:
            self.stamps.popleft()
        if len(self.stamps) >= self.per_minute:
            time.sleep(max(0.0, 60 - (now - self.stamps[0])) + 0.2)
        self.stamps.append(time.time())


def address_info(base, addr):
    for _ in range(5):
        st, info = http("GET", f"{base}/address/{addr}")
        if st == 200 and "nonce" in info:
            return info
        time.sleep(2 if st != 429 else 10)
    raise SystemExit(f"Cannot read {addr} from {base}. Is the node running?")


def build_tx(w, info, nonce, to, amount_art):
    chain = SimpleNamespace(account_nonces=defaultdict(int, {w.address: info["nonce"]}),
                            chain_id=info.get("chain_id", ""), next_nonce=lambda _a: nonce)
    tx = w.create_tx(chain, to, amount_art)
    min_fee = tx.calc_min_fee()
    if tx.fee < min_fee:                                        # the wallet's first fee estimate can be a bit low
        tx = w.create_tx(chain, to, amount_art, fee=str((min_fee + 100) / 10 ** 8))
    return tx


def wait_confirmed(base, addr, want_nonce, timeout):
    end = time.time() + timeout
    while time.time() < end:
        info = address_info(base, addr)
        if info["nonce"] >= want_nonce:
            return True
        time.sleep(1.5)
    return False


def settle_inflight(base, w, prog, timeout=180):
    """Count the transfers of the last batch that the chain has confirmed (also after a restart of this script)."""
    inf = prog.d.get("inflight")
    if not inf:
        return
    last = inf["first_nonce"] + len(inf["addrs"]) - 1
    info = address_info(base, w.address)
    if info["nonce"] < last and info.get("next_nonce", info["nonce"] + 1) > info["nonce"] + 1:
        wait_confirmed(base, w.address, last, timeout)          # something is still pending: give it time
        info = address_info(base, w.address)
    confirmed = max(0, min(len(inf["addrs"]), info["nonce"] - inf["first_nonce"] + 1))
    for addr, h in list(zip(inf["addrs"], inf["hashes"]))[:confirmed]:
        prog.d["done"][addr] = h
    prog.d["inflight"] = None
    prog.save()


def fund(base, sender_path, passphrase, addrs, amount_art, out, per_batch, rate):
    w = Wallet.load(sender_path, passphrase or "")
    prog = Progress(os.path.join(out, "progress.json"))
    pacer = Pacer(rate)
    amount = art_to_artoshi(amount_art)
    settle_inflight(base, w, prog)
    todo = [a for a in addrs if a not in prog.d["done"]]
    info = address_info(base, w.address)
    est_fee = 5_000
    need = len(todo) * (amount + est_fee)
    print(f"Sender   : {w.address}\nBalance  : {artoshi_to_str(info.get('balance', 0))} ART spendable\n"
          f"To send  : {len(todo)} x {amount_art} ART (about {artoshi_to_str(need)} ART with fees); "
          f"{len(prog.d['done'])} already done")
    if info.get("balance", 0) < need:
        raise SystemExit("Not enough spendable ART in the sending wallet for the remaining transfers.")
    started = time.time()
    while todo:
        info = address_info(base, w.address)
        pending = max(0, info.get("next_nonce", info["nonce"] + 1) - info["nonce"] - 1)
        room = per_batch - pending
        if room <= 0:
            time.sleep(2)
            continue
        batch, first = todo[:room], info.get("next_nonce", info["nonce"] + 1)
        sent_addrs, hashes = [], []
        prog.d["inflight"] = {"first_nonce": first, "addrs": [], "hashes": []}
        for j, to in enumerate(batch):
            tx = build_tx(w, info, first + j, to, amount_art)
            pacer.wait()
            st, resp = http("POST", f"{base}/tx/receive", tx.to_dict())
            if st == 429:
                time.sleep(15)
                break
            if not resp.get("ok"):
                msg = resp.get("msg") or resp.get("error") or resp
                print(f"  refused: {msg}")
                break
            sent_addrs.append(to)
            hashes.append(tx.tx_hash())
            prog.d["inflight"] = {"first_nonce": first, "addrs": sent_addrs, "hashes": hashes}
        prog.save()
        if not sent_addrs:
            time.sleep(5)
            continue
        wait_confirmed(base, w.address, first + len(sent_addrs) - 1, 180)
        settle_inflight(base, w, prog)
        todo = [a for a in addrs if a not in prog.d["done"]]
        done = len(prog.d["done"])
        rate_now = (done / max(1, time.time() - started)) * 60
        print(f"  confirmed {done}/{len(addrs)}   ({rate_now:.0f} per minute, {len(todo)} left)", flush=True)
    print(f"Done: {len(prog.d['done'])}/{len(addrs)} wallets funded with {amount_art} ART each.")


def main():
    p = argparse.ArgumentParser(description="Create many wallets and fund them from one wallet.")
    p.add_argument("--node", default="http://localhost:5001")
    p.add_argument("--wallet", required=True, help="sending wallet JSON file")
    p.add_argument("--passphrase", default="")
    p.add_argument("--count", type=int, default=2000)
    p.add_argument("--amount", default="0.1", help="ART per wallet")
    p.add_argument("--out", default=os.path.expanduser("~/bulk_wallets"))
    p.add_argument("--per-batch", type=int, default=25, help="unconfirmed transfers at a time (node limit: 25)")
    p.add_argument("--rate", type=int, default=90, help="max submissions per minute (node limit: 100)")
    p.add_argument("--create-only", action="store_true", help="only create the wallets, do not send anything")
    a = p.parse_args()
    addrs = create_wallets(a.out, a.count)
    if not a.create_only:
        fund(a.node.rstrip("/"), os.path.expanduser(a.wallet), a.passphrase, addrs, a.amount, a.out,
             min(a.per_batch, 25), a.rate)


if __name__ == "__main__":
    main()
