#!/usr/bin/env python3
"""Register ArtNames on a live network and check, to the artoshi, where the payment went (docs: 50 % miners of the last 100
blocks, 12 % Community Grants, 38 % validators).

    python tools/name_check.py gallery --years 1 --primary --wallet wallets/miner1.json --node http://localhost:5001

--primary makes the first name the wallet's primary name. Every name is a payment: the total is shown first and asked for."""
import argparse, os, sys, time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from staking_check import ART, Run, S  # noqa: E402


class Names(Run):
    def utxo(self, addr):
        return int(self.get(f"/address/{addr}?nft_limit=1")["breakdown"]["utxo"])

    def block(self, i):
        return self.get(f"/block/{i}")

    def snapshot(self, addrs):
        """(height, {address: artoshi}), all read at one height."""
        while True:
            h = self.height()
            m = {a: self.utxo(a) for a in addrs}
            if self.height() == h:
                return h, m

    def register(self, name, me):
        info = self.get(f"/name/{name}")
        cost = info["yearly_price"] * self.a.years
        print(f"== {name}.art, {self.a.years} year(s), {cost / ART:g} ART")
        h = self.height()
        addrs = {me, self.grants} | {self.block(i)["miner"] for i in range(max(1, h - 105), h + 1)}
        h0, before = self.snapshot(addrs)
        ok, msg = S.submit_action(self.n, self.w, "name_register", None, cost, S._j({"name": name, "years": self.a.years}))
        self.check("registered", ok, msg[:90])
        if not ok:
            return
        while self.get(f"/name/{name}").get("owner") != me:
            time.sleep(self.a.poll)
        h1, after = self.snapshot(addrs)
        rec = self.get(f"/name/{name}")
        n = rec["created"]
        self.check("the wallet owns it", rec["owner"] == me and rec["expires"] == n + self.a.years * 52_560, f"block {n}, until block {rec['expires']}")
        # what else moved in these blocks: the block rewards, and what the wallet paid
        moved, fee = Counter(), 0
        for i in range(h0 + 1, h1 + 1):
            for t in self.block(i)["transactions"]:
                if t["tx_type"] == "coinbase":
                    moved[t["recipient"]] += int(t["amount"])
                elif t["sender"] == me and t["tx_type"] == "name_register":
                    moved[me] -= int(t["amount"]) + int(t["fee"])
                    fee += int(t["amount"])
        self.check("the price", fee == cost, f"{fee / ART:g} ART paid in blocks {h0 + 1} to {h1}")
        share = {a: after[a] - before[a] - moved[a] for a in addrs}
        found = Counter(self.block(i)["miner"] for i in range(max(1, n - 100), n))
        want = {a: cost // 2 * k // sum(found.values()) for a, k in found.items()}
        g = cost * 12 // 100
        self.check("12 % to Community Grants", share[self.grants] - want.get(self.grants, 0) == g, f"{share[self.grants] / ART:.8f} ART to {self.grants[:20]}...")
        for a, k in found.most_common():
            if a != self.grants:
                self.check(f"miner {a[:14]}... found {k} of the last {sum(found.values())} blocks", share[a] == want[a],
                           f"got {share[a] / ART:.8f} ART, expected {want[a] / ART:.8f}")
        rest = cost - g - sum(want.values())
        print(f"         the other {rest / ART:.8f} ART (38 %) join the validators' pool of epoch {n // self.E}")

    def main(self):
        self.w = S.load_wallet(self.a.wallet)
        me = self.w["address"]
        self.E = int(self.get("/validator/requirements")["epoch_blocks"])
        self.grants = self.get("/assets/params")["GRANTS_ADDRESS"]
        names = [x.lower().removesuffix(".art") for x in self.a.names]
        total = 0
        for x in names:
            i = self.get(f"/name/{x}")
            if not i.get("available"):
                sys.exit(f"{x}.art cannot be registered: {i.get('error') or i.get('status')}")
            total += i["yearly_price"] * self.a.years
            print(f"  {x}.art  {i['yearly_price'] * self.a.years / ART:g} ART")
        if not self.a.yes and input(f"Pay {total / ART:g} ART from {me[:20]}...? [y/n]: ").strip().lower() != "y":
            sys.exit("nothing was sent")
        for x in names:
            self.register(x, me)
        if self.a.primary and not self.bad:
            ok, msg = self.act("name_set_primary", memo={"name": names[0]})
            p = self.get(f"/name/primary/{me}").get("primary") or ""
            self.check("primary name", ok and p.removesuffix(".art") == names[0], f"{me[:20]}... is {p} {msg[:40]}")
            self.check("a payment to the name reaches the wallet", self.get(f"/name/resolve/{names[0]}").get("address") == me)
        print(f"\n{'ALL PASSED' if not self.bad else str(self.bad) + ' FAILED'}", flush=True)
        return self.bad


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("names", nargs="+", help="with or without .art")
    p.add_argument("--wallet", required=True)
    p.add_argument("--years", type=int, default=1)
    p.add_argument("--primary", action="store_true")
    p.add_argument("--yes", action="store_true", help="do not ask before paying")
    p.add_argument("--node", default="http://localhost:5001")
    p.add_argument("--poll", type=float, default=2.0)
    return Names(p.parse_args(argv)).main()


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
