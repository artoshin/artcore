#!/usr/bin/env python3
"""The shield pool, stealth payments and private staking on a live network, checked to the artoshi.

    python tools/privacy_check.py --wallet wallets/miner1.json --validator testnet-v2 --tests shield,stealth,spool \
        --node http://localhost:5001 --compare https://seed1.artcoin.network

shield   17 notes of 1 ART; one leaves through another wallet to a new address; redirecting it, another sender and spending
         it twice are refused
stealth  a payment only its receiver finds, and spends
spool    (rules v16) 17 notes of 100 shares wait for the settlement, the change comes back; a whole epoch's reward; one note
         leaves, one is handed on; the same refusals
--wallet only pays the test wallets in --out. The notes files there are money: they hold the secrets."""
import argparse, json, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from staking_check import ART, WINDOW, Run, S, Wallet, sat  # noqa: E402
from artcoin.core import shield, spool  # noqa: E402
from artcoin.wallet import stealth  # noqa: E402

N = 17                      # one more than a full ring
RFEE = ART // 100


class Privacy(Run):
    def wallet(self, name):
        path = os.path.join(self.a.out, name + ".json")
        if not os.path.exists(path):
            os.makedirs(self.a.out, mode=0o700, exist_ok=True)
            Wallet(name).save(path)
        return S.load_wallet(path)

    def info(self, w):
        return self.get(f"/address/{w['address']}?nft_limit=1")

    def money(self, w):
        """Everything the address owns, also what is not spendable yet."""
        return int(self.info(w)["breakdown"]["utxo"])

    def send(self, w, kind, memo, burn=0):
        return S.submit_action(self.n, w, kind, None, burn, S._j(memo))

    def mined(self, w):
        while True:
            i = self.info(w)
            if int(i["next_nonce"]) == int(i["nonce"]) + 1:
                return self.height()
            time.sleep(self.a.poll)

    def do(self, w, kind, memo, burn=0):
        ok, msg = self.send(w, kind, memo, burn)
        self.mined(w)
        return ok, msg

    def refused(self, name, answer, why):
        ok, msg = answer
        self.check(name + " is refused", not ok and why.lower() in msg.lower(), msg[:90])

    def fund(self, w, art):
        if int(self.info(w)["balance"]) < art * ART:
            ok, msg = self.act("transfer", self.funder, w["address"], art * ART)
            ok or sys.exit(f"could not fund a test wallet: {msg}")

    def new_notes(self, file, denom, n, **more):
        path = os.path.join(self.a.out, file)
        old = json.load(open(path)) if os.path.exists(path) else []
        fresh = [dict(shield.new_note(denom), **more) for _ in range(n)]
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:                                   # before anything is sent
            json.dump(old + fresh, f, indent=1)
        return fresh

    def pks(self, path):
        return {x["index"]: x["pk"] for x in self.get(f"{path}?limit=2000")["notes"]}

    def same_on(self, path, name):
        if self.a.compare:
            time.sleep(self.a.poll * 5)
            for _ in range(20):
                x, y = self.get(path), self.get(path, self.a.compare.rstrip("/"))
                if x == y:
                    break
                time.sleep(self.a.poll)
            self.check(name, x == y, "same answer from both nodes" if x == y else "different answers")

    # ------------------------------------------------------------------------------------------------------------------
    def shield(self):
        print("== shield pool")
        p = self.get("/shield/params")
        if not p["deposits_open"]:
            return self.check("the shield pool is switched on", False, p["why"])
        path, live = f"/shield/notes/{ART}", lambda: self.get(f"/shield/notes/{ART}?limit=1")["live"]
        row = lambda: next(x for x in self.get("/shield/pool")["denominations"] if x["denom"] == ART)
        self.fund(self.A, 40)
        self.fund(self.R, 5)
        five = shield.new_note(ART)
        self.refused("a note of 5 ART", self.send(self.A, "shield_deposit", {**shield.deposit_payload(five), "denom": 5 * ART}, 5 * ART), "")
        self.refused("a 1 ART note paid with 2", self.send(self.A, "shield_deposit", shield.deposit_payload(five), 2 * ART), "")
        live0, before = live(), self.money(self.A)
        notes = self.new_notes("shield_notes.json", ART, N)
        bad = [m for ok, m in (self.send(self.A, "shield_deposit", shield.deposit_payload(x), ART) for x in notes) if not ok]
        self.mined(self.A)
        paid = before - self.money(self.A)
        self.check(f"{N} notes of 1 ART", not bad and live() == live0 + N and N * ART < paid < N * ART + ART // 10,
                   f"{live()} notes in the pool, paid {paid / ART:.8f} ART with fees {bad[:1] or ''}")
        self.refused("the same note key again", self.send(self.A, "shield_deposit", shield.deposit_payload(notes[0]), ART), "already")

        chain, dest, other = self.info(self.A)["chain_id"], Wallet("dest").address, Wallet("other").address
        build = lambda note, to, w: shield.build_withdraw(note, self.pks(path), chain, to, RFEE, w["address"])
        w = build(notes[0], dest, self.R)
        self.refused("a withdrawal redirected to another address", self.send(self.R, "shield_withdraw", {**w, "to": other}), "ignature")
        self.refused("a higher relayer fee", self.send(self.R, "shield_withdraw", {**w, "rfee": RFEE * 2}), "ignature")
        self.refused("the withdrawal sent by another wallet", self.send(self.A, "shield_withdraw", w), "ignature")
        ok, msg = self.do(self.R, "shield_withdraw", w)
        h, d = self.height(), {"address": dest}
        self.check("a withdrawal through another wallet", ok and self.money(d) == ART - RFEE and live() == live0 + N - 1,
                   f"ring of {len(w['ring'])}, the new address has {self.money(d) / ART:.8f} ART, {msg[:40]}")
        self.check("it is not spendable at once", int(self.info(d)["balance"]) == 0, f"block {h}")
        self.wait(h + p["unshield_delay"], "the withdrawn ART")
        self.check(f"spendable after {p['unshield_delay']} blocks", int(self.info(d)["balance"]) == ART - RFEE)
        self.refused("the same note a second time", self.send(self.R, "shield_withdraw", build(notes[0], other, self.R)), "spent")
        r = row()
        self.check("the pool adds up", r["unspent"] == live() == r["deposited"] - r["withdrawn"], f"{r['deposited']} in, {r['withdrawn']} out")
        self.same_on("/shield/pool", "the other node has the same pool")

    # ------------------------------------------------------------------------------------------------------------------
    def stealth(self):
        print("== stealth payment")
        self.fund(self.A, 10)
        keys = stealth.StealthKeys.from_private_key_hex(self.R["private_key_hex"])
        stranger = stealth.StealthKeys.from_private_key_hex(self.A["private_key_hex"])
        pay = stealth.derive_payment(keys.meta_address())
        h0 = self.height()
        ok, msg = S.submit_action(self.n, self.A, "transfer", pay["address"], 2 * ART, pay["memo"])
        h1 = self.mined(self.A)
        txs = [t for i in range(h0 + 1, h1 + 1) for t in self.get(f"/block/{i}")["transactions"]]
        hit = stealth.scan(keys, txs)
        self.check("the receiver finds it", ok and [x["amount"] for x in hit] == [2 * ART], f"{len(txs)} transactions scanned, {msg[:40]}")
        self.check("nobody else does", stealth.scan(stranger, txs) == [])
        if hit:
            one = Wallet.from_private_key("one-time", hit[0]["private_key_hex"])
            w = {"address": one.address, "private_key_hex": one.private_key_hex, "public_key_hex": one.public_key_hex}
            to = {"address": Wallet("to").address}
            ok, msg = self.act("transfer", w, to["address"], ART)
            self.check("the receiver spends it", one.address == pay["address"] and ok and self.money(to) == ART, msg[:60])

    # ------------------------------------------------------------------------------------------------------------------
    def pool(self):
        r = self.get("/spool/pools")
        return next((x for x in r["pools"] if x["validator"] == self.v), {"shares": 0, "principal": 0, "reserve": 0, "streaming": 0, "waiting_art": 0,
                                                                         "price": 0, "entry_price": 0})

    def spool(self):
        print("== private staking")
        p, D = self.get("/spool/params"), 100
        if not p["deposits_open"] or not p["queued"]:
            return self.check("private staking is switched on, with rules v16", False, p["why"] or "wait for rules v16 (testnet 4: block 8,000)")
        path = f"/spool/notes/{self.v}/{D}"
        self.fund(self.A, 60)
        self.fund(self.R, 5)
        if self.E - self.height() % self.E < 14:
            self.wait((self.height() // self.E + 1) * self.E + WINDOW, "the next epoch")
        p0 = self.pool()
        price = p0["entry_price"] or p["initial_price"]
        pay = lambda note, d=D, v=self.v: {"validator": v, "denom": d, "pk": note["pk"]}
        x = shield.new_note(D)
        self.refused("a note of 7 shares", self.send(self.A, "spool_deposit", pay(x, 7), 7 * price), "")
        self.refused("an unknown validator", self.send(self.A, "spool_deposit", pay(x, v=self.R["address"]), D * p["initial_price"]), "not available")
        self.refused("less than the price", self.send(self.A, "spool_deposit", pay(x), D * price - 1), "must carry")
        self.refused("more than ten times the price", self.send(self.A, "spool_deposit", pay(x), D * price * 10 + 1), "must carry")

        before = self.money(self.A)
        notes = self.new_notes("spool_notes.json", D, N, validator=self.v)
        bad = [m for ok, m in (self.send(self.A, "spool_deposit", pay(x), 2 * D * price) for x in notes) if not ok]
        self.mined(self.A)
        q = self.pool()
        self.check(f"{N} deposits of {D} shares wait", not bad and q["shares"] == p0["shares"] and q["waiting_art"] == p0["waiting_art"] + 2 * N * D * price,
                   f"{q['waiting_art'] / ART:g} ART waiting until block {q.get('active_at')} {bad[:1] or ''}")
        e = self.height() // self.E
        self.wait((e + 1) * self.E + WINDOW, "the settlement that lets the deposits in")
        q = self.pool()
        got = q["principal"] - p0["principal"]
        paid = before - self.money(self.A)
        self.check("they joined and the change came back", q["shares"] == p0["shares"] + N * D and got <= paid < got + ART // 10,
                   f"{q['shares']} shares, {got / ART:.8f} ART staked, {paid / ART:.8f} paid with fees")

        e, vinfo = e + 1, lambda: next(x for x in self.get("/validators")["validators"] if x["address"] == self.v)
        base = p0["shares"] == 0
        due = (e + 1) * self.E + WINDOW - 1
        self.wait(due - 8, f"the reward of epoch {e}")
        v0, q0, h = vinfo(), self.pool(), self.height()
        while h < due:
            keep = (v0, q0)
            time.sleep(self.a.poll)
            while True:
                h, v0, q0 = self.height(), vinfo(), self.pool()
                if self.height() == h:
                    break
        (va, qa), cut = keep, sat(v0["total_earned"]) - sat(keep[0]["total_earned"])
        gain = q0["reserve"] + q0["streaming"] - qa["reserve"] - qa["streaming"]
        bps = int(round(v0["commission"] * 10_000))
        weight = qa["shares"] * p["initial_price"]                      # a pool that was empty starts the epoch at the initial price
        want = cut * (10_000 - bps) // bps * weight // (sat(va["stake"]) + weight)
        self.check("its part of the epoch's reward", cut > 0 and gain > 0 and (not base or abs(gain - want) <= 10),
                   f"epoch {e}: {gain / ART:.8f} ART" + (f", expected {want / ART:.8f}" if base else ""))
        h = self.wait(due + 20, "part of the reward streams in")
        self.check("it streams in block by block", 0 < self.pool()["reserve"] and 0 < self.pool()["streaming"] < q0["streaming"],
                   f"{self.pool()['reserve'] / ART:.8f} ART in, {self.pool()['streaming'] / ART:.8f} to come")

        chain, dest, other = self.info(self.A)["chain_id"], Wallet("dest").address, Wallet("other").address
        w = spool.build_withdraw(notes[0], self.v, self.pks(path), chain, dest, RFEE, self.R["address"])
        self.refused("a withdrawal redirected to another address", self.send(self.R, "spool_withdraw", {**w, "to": other}), "ignature")
        self.refused("the withdrawal sent by another wallet", self.send(self.A, "spool_withdraw", w), "ignature")
        q0 = self.pool()
        ok, msg = self.do(self.R, "spool_withdraw", w)
        q1, got = self.pool(), self.money({"address": dest})
        floor = D * q0["principal"] // q0["shares"]
        top = D * q1["price"] + D
        self.check("a withdrawal through another wallet", ok and q1["shares"] == q0["shares"] - D and floor < got + RFEE <= top,
                   f"ring of {len(w['ring'])}, {floor / ART:.8f} staked, {(got + RFEE) / ART:.8f} ART paid out, {msg[:40]}")
        self.refused("the same note a second time", self.send(self.R, "spool_withdraw",
                     spool.build_withdraw(notes[0], self.v, self.pks(path), chain, other, RFEE, self.R["address"])), "spent")
        heir = self.new_notes("spool_notes.json", D, 1, validator=self.v)[0]
        ok, msg = self.do(self.R, "spool_transfer", spool.build_transfer(notes[1], self.v, self.pks(path), chain, heir["pk"], self.R["address"]))
        self.check("a note handed to someone else", ok and heir["pk"] in self.pks(path).values() and self.pool()["shares"] == q1["shares"], msg[:60])
        self.refused("the old owner", self.send(self.R, "spool_withdraw",
                     spool.build_withdraw(notes[1], self.v, self.pks(path), chain, other, RFEE, self.R["address"])), "spent")
        to = {"address": Wallet("heir").address}
        ok, msg = self.do(self.R, "spool_withdraw", spool.build_withdraw(heir, self.v, self.pks(path), chain, to["address"], RFEE, self.R["address"]))
        self.check("the new owner withdraws", ok and self.money(to) > floor - RFEE, f"{self.money(to) / ART:.8f} ART {msg[:40]}")
        self.same_on(f"/spool/notes/{self.v}/{D}?limit=2000", "the other node has the same pool")

    def main(self):
        tests = [t for t in self.a.tests.split(",") if t]
        all(t in ("shield", "stealth", "spool") for t in tests) or sys.exit("--tests: shield, stealth, spool")
        self.E = int(self.get("/validator/requirements")["epoch_blocks"])
        self.v = next((x["address"] for x in self.get("/validators")["validators"] if self.a.validator in (x["name"], x["address"])), None) \
            or sys.exit("no such validator")
        self.funder = S.load_wallet(self.a.wallet)
        self.A, self.R = self.wallet("privacy-a"), self.wallet("privacy-b")
        for t in tests:
            getattr(self, t)()
        print(f"\n{'ALL PASSED' if not self.bad else str(self.bad) + ' FAILED'}", flush=True)
        return self.bad


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--wallet", required=True)
    p.add_argument("--validator", required=True, help="its name or address")
    p.add_argument("--node", default="http://localhost:5001")
    p.add_argument("--compare", default="")
    p.add_argument("--tests", default="shield,stealth,spool")
    p.add_argument("--out", default="test-wallets", help="folder of the test wallets and their notes")
    p.add_argument("--poll", type=float, default=2.0)
    return Privacy(p.parse_args(argv)).main()


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
