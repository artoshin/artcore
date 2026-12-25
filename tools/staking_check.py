#!/usr/bin/env python3
"""Staking on a live network, checked to the artoshi: a new wallet stakes with --validator over three epochs.

    python tools/staking_check.py --wallet wallets/miner1.json --validator testnet-v2 \
        --node http://localhost:5001 --compare https://seed1.artcoin.network

epoch 1  100 ART arrive in the middle   -> no reward for that epoch
epoch 2  100 ART the whole epoch        -> the reward of 100
epoch 3  60 leave, come back, 60 again  -> the reward of 40, the least that was staked (rules v15)
then     claim, a second claim, everything unstaked. --wallet only pays 200 ART to the new wallet."""
import argparse, json, os, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from artcoin.validator import standalone as S  # noqa: E402
from artcoin.wallet.wallet import Wallet  # noqa: E402

ART, WINDOW, UNBOND = 100_000_000, 3, 10
sat = lambda x: int(round(float(x) * ART))


class Run:
    def __init__(self, a):
        self.a, self.n, self.bad, self.shown = a, a.node.rstrip("/"), 0, 0

    def check(self, name, ok, detail=""):
        self.bad += not ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}  -- {detail}", flush=True)

    def get(self, path, node=None):
        for _ in range(60):
            r = S.api(node or self.n, path)
            if r:
                return r
            time.sleep(self.a.poll)
        sys.exit(f"no answer from {node or self.n}{path}")

    def height(self):
        return int(self.get("/chainlock")["tip"])

    def state(self):
        """(height, validator, the wallet's stake, its reward), all read at one height."""
        while True:
            h = self.height()
            v = next(x for x in self.get("/validators")["validators"] if x["address"] == self.v)
            s = self.get(f"/staker/{self.w['address']}")
            if self.height() == h:
                mine = sum(sat(x["amount"]) for x in s["stakes"] if x["validator"] == self.v)
                return h, v, mine, sat(s["pending_rewards"]["total"])

    def balance(self):
        return int(self.get(f"/address/{self.w['address']}?nft_limit=1")["balance"])

    def wait(self, height, why):
        while True:
            h = self.height()
            if h >= height:
                return h
            if time.time() - self.shown > 300:
                self.shown = time.time()
                print(f"  ... block {h}, waiting for {height}: {why}", flush=True)
            time.sleep(self.a.poll)

    def act(self, kind, w=None, to=None, burn=0, memo=None):
        """Send, wait until it is in a block. Returns (accepted, the node's answer)."""
        w = w or self.w
        info = self.get(f"/address/{w['address']}?nft_limit=1")
        ok, msg = S.submit_action(self.n, w, kind, to, burn, json.dumps(memo) if memo else "")
        while ok and int(self.get(f"/address/{w['address']}?nft_limit=1")["nonce"]) < int(info["next_nonce"]):
            time.sleep(self.a.poll)
        return ok, msg

    def stake(self, kind, art):
        return self.act(kind, memo={"validator": self.v, "amount": sat(art)})

    def epoch_paid(self, epoch, weight, name):
        """Wait for the settlement of `epoch` and compare the wallet's reward with stake `weight` (artoshi)."""
        due = (epoch + 1) * self.E + WINDOW - 1
        self.wait(due - 8, f"the end of epoch {epoch}")
        h, v0, mine, r0 = self.state()
        if h >= due:
            return self.check(name, False, f"epoch {epoch} was paid before it could be watched")
        while h < due:
            before = (v0, mine, r0)
            time.sleep(self.a.poll)
            h, v0, mine, r0 = self.state()
        (b, mine0, rb), v1, got = before, v0, r0 - before[2]
        cut = sat(v1["total_earned"]) - sat(b["total_earned"])
        if cut <= 0 and weight == 0:
            return self.check(name, got == 0, f"epoch {epoch}: got {got / ART:.8f} (the validator itself was under 80 % uptime)")
        if cut <= 0:
            return self.check(name, False, f"epoch {epoch}: the validator earned nothing (under 80 % uptime, or it claimed just now)")
        bps = int(round(v1["commission"] * 10_000))
        pool = cut * (10_000 - bps) // bps                              # what its stakers share
        want = pool * weight // (sat(b["stake"]) - mine0 + weight)
        self.check(name, abs(got - want) <= 10, f"epoch {epoch}: got {got / ART:.8f}, expected {want / ART:.8f} ART "
                                                f"(stakers' part {pool / ART:.4f}, counted stake {weight / ART:g})")

    def main(self):
        self.E = int(self.get("/validator/requirements")["epoch_blocks"])
        vs = self.get("/validators")["validators"]
        self.v = next((x["address"] for x in vs if self.a.validator in (x["name"], x["address"])), None) or sys.exit("no such validator")
        path = os.path.join(self.a.out, "staker.json")
        if not os.path.exists(path):
            os.makedirs(self.a.out, mode=0o700, exist_ok=True)
            Wallet("staking-check").save(path)
        self.w = S.load_wallet(path)
        funder = S.load_wallet(self.a.wallet)
        if self.balance() < 150 * ART:
            ok, msg = self.act("transfer", funder, self.w["address"], 200 * ART)
            ok or sys.exit(f"could not fund the test wallet: {msg}")
        _, v, mine, _ = self.state()
        if mine:                                                        # an earlier run was stopped
            self.stake("unstake", mine / ART)
            self.wait(self.height() + UNBOND + 1, "the stake of an earlier run")
        if self.E - self.height() % self.E < 14:
            self.wait((self.height() // self.E + 1) * self.E + WINDOW, "the next epoch")
        start = sat(self.state()[1]["stake"])

        print("== refused actions")
        for name, kind, art, why in (("stake under the minimum", "stake", 0.5, "inimum"), ("unstake without a stake", "unstake", 5, "Exceeds"),
                                     ("stake more than the balance", "stake", 1_000_000, "nsufficient")):
            ok, msg = self.stake(kind, art)
            self.check(name + " is refused", not ok and why in msg, msg[:90])

        print("== epoch 1: 100 ART arrive during the epoch")
        ok, msg = self.stake("stake", 100)
        h, v, mine, _ = self.state()
        self.check("stake 100", ok and mine == 100 * ART and sat(v["stake"]) == start + 100 * ART, f"validator stake {v['stake']}, {msg[:50]}")
        e = h // self.E
        self.epoch_paid(e, 0, "no reward for the epoch it arrived in")

        print("== epoch 2: 100 ART the whole epoch")
        self.epoch_paid(e + 1, 100 * ART, "reward of 100 ART")

        print("== epoch 3: 60 ART leave and come back")
        ok, msg = self.stake("unstake", 99.5)
        self.check("leaving 0.5 is refused", not ok and "inimum" in msg, msg[:90])
        b0 = self.balance()
        ok, msg = self.stake("unstake", 60)
        h, v, mine, _ = self.state()
        self.check("unstake 60", ok and mine == 40 * ART and v["is_active"], f"40 left, the validator stays active, {msg[:50]}")
        self.check("60 ART are locked while unbonding", self.balance() <= b0, f"{self.balance() / ART:.4f} ART spendable")
        self.wait(h + UNBOND, "unbonding")
        self.check("they are back after 10 blocks", self.balance() > b0 + 59 * ART, f"{self.balance() / ART:.4f} ART spendable")
        self.check("stake 60 again", self.stake("stake", 60)[0] and self.state()[2] == 100 * ART)
        self.epoch_paid(e + 2, 40 * ART, "reward of 40 ART, the least that was staked")

        print("== claim and leave")
        b0, r0 = self.balance(), self.state()[3]
        ok, msg = self.act("claim")
        self.check("claim", ok and self.state()[3] == 0, f"{r0 / ART:.8f} ART, {msg[:50]}")
        ok, msg = self.act("claim")
        self.check("a second claim is refused", not ok and "Nothing" in msg, msg[:50])
        ok, _ = self.stake("unstake", 100)
        h, v, mine, _ = self.state()
        self.check("unstake everything", ok and mine == 0 and sat(v["stake"]) == start and v["is_active"], f"validator stake {v['stake']}")
        self.wait(h + UNBOND, "unbonding")
        mature = self.wait(h + UNBOND + 5, "the claim matures")
        gain = self.balance() - b0 - 100 * ART
        self.check("the wallet has its stake and the reward", 0 <= r0 - gain < ART // 100, f"+{gain / ART:.8f} ART (reward minus fees), block {mature}")
        if self.a.compare:
            time.sleep(self.a.poll * 5)
            q = f"/address/{self.w['address']}?nft_limit=1"
            x, y = self.get(q), self.get(q, self.a.compare.rstrip("/"))
            self.check("the other node agrees", (x["balance"], x["nonce"]) == (y["balance"], y["nonce"]), f"{y['balance'] / ART:.8f} ART")
        print(f"\n{'ALL PASSED' if not self.bad else str(self.bad) + ' FAILED'}", flush=True)
        return self.bad


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--wallet", required=True)
    p.add_argument("--validator", required=True, help="its name or address")
    p.add_argument("--node", default="http://localhost:5001")
    p.add_argument("--compare", default="")
    p.add_argument("--out", default="test-wallets", help="folder of the test wallet")
    p.add_argument("--poll", type=float, default=2.0)
    return Run(p.parse_args(argv)).main()


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
