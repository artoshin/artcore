#!/usr/bin/env python3
"""ArtCoin -- shielded staking pool command line (docs/24-shielded-staking.md).

    python3 -m artcoin.spool_cli --node http://localhost:5001 --wallet w.json <command> ...

Commands
  pools                                    every validator pool: share price, size, boost, notes (the bigger the pool the better the cover)
  deposit VALIDATOR SHARES [--notes FILE]  stake SHARES (1, 10, 100, 1000, 10000) in VALIDATOR's pool at the current price; the secret note is
                                           saved to FILE BEFORE the transaction is sent
  new-key VALIDATOR SHARES [--notes FILE]  make a note key for somebody to send a stake to you (prints the public key to give them)
  notes [--notes FILE]                     your notes, their pool, and whether they are in the pool
  withdraw --index N --to ADDR [--rfee ART]
                                           unstake note N to ADDR (any address, paid at once: principal now, the reward part after
                                           COINBASE_MATURITY blocks). THIS wallet is the relayer (pays the fee, gets --rfee): use a funded
                                           wallet that is not the one you deposited from.
  transfer --index N --to-key PUBKEY       hand note N to whoever made PUBKEY (new-key), inside the pool: nothing is paid out

THE NOTES FILE IS MONEY: anyone who reads a note's secret can unstake it. Back it up, never share it.
"""
import argparse
import json
import os
import sys

from .assets_cli import Client, fmt_art, parse_art
from .core import constants as C
from .core import shield, spool
from .shield_cli import _quantum_gate

ART = 100_000_000


def _load(path):
    if not path or not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)


def _save(path, notes):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(notes, f, indent=1)
    os.replace(tmp, path)


def _shares(text) -> int:
    n = int(text)
    if n not in C.SPOOL_DENOMS:
        raise SystemExit("SHARES must be one of: " + ", ".join(str(x) for x in C.SPOOL_DENOMS))
    return n


def _pks(c: Client, validator: str, denom: int) -> dict:
    out, offset = {}, 0
    while True:
        r = c.get(f"/spool/notes/{validator}/{denom}?offset={offset}&limit=2000")
        for n in r["notes"]:
            out[n["index"]] = n["pk"]
        offset += len(r["notes"])
        if not r["notes"] or offset >= r["total"]:
            return out


def _waiting(c: Client) -> list:
    out = []
    while True:
        r = c.get(f"/spool/waiting?offset={len(out)}&limit=2000")
        out += r["waiting"]
        if not r["waiting"] or len(out) >= r["total"]:
            return out


def run(a) -> int:
    c = Client(a.node, a.wallet or "")
    if a.cmd == "pools":
        rows = c.get("/spool/pools")["pools"]
        if not rows:
            print("  no pools yet")
        for r in sorted(rows, key=lambda x: -x["shares"]):
            live = sum(v["live"] for v in r["notes"].values())
            print(f"  {r['validator']}  shares {r['shares']:>8}  price {fmt_art(r['price'])}  principal {fmt_art(r['principal'])}  "
                  f"notes {live}  boost {r['boost']}  {'open' if r['accepting'] else 'closed to new stake'}")
        return 0
    if a.cmd == "deposit":
        denom = _shares(a.shares)
        _quantum_gate(a.yes)
        pool = [p for p in c.get("/spool/pools")["pools"] if p["validator"] == a.validator]
        prm = c.get("/spool/params")
        price = pool[0]["price"] if pool else prm["initial_price"]
        budget = denom * price
        if prm.get("queued"):                    # rules v16: the price is fixed at the next epoch settlement
            price = pool[0]["entry_price"] if pool else prm["initial_price"]
            budget = denom * price * min(max(100 + a.extra, 100), 100 * prm["budget_max"]) // 100
        note = dict(shield.new_note(denom), validator=a.validator)
        notes = _load(a.notes)
        notes.append(note)
        _save(a.notes, notes)                    # saved BEFORE submitting: a crash can never lose the secret
        print(f"staking {denom} shares at {fmt_art(price)} per share = {fmt_art(denom * price)}")
        if prm.get("queued"):
            print(f"sending a budget of {fmt_art(budget)}: the shares become active at the next epoch settlement, at the price of that "
                  f"block; what is not needed comes back (all of it if the price rose above the budget)")
        return c.tx("spool_deposit", {"validator": a.validator, "denom": denom, "pk": note["pk"]}, amount=budget)
    if a.cmd == "new-key":
        note = dict(shield.new_note(_shares(a.shares)), validator=a.validator)
        notes = _load(a.notes)
        notes.append(note)
        _save(a.notes, notes)
        print(note["pk"])
        return 0
    if a.cmd == "notes":
        queued = {w["pk"]: w["active_at"] for w in _waiting(c)}
        for i, n in enumerate(_load(a.notes)):
            where = [k for k, v in _pks(c, n["validator"], n["denom"]).items() if v == n["pk"]]
            print(f"  [{i}] {n['denom']:>6} shares in {n['validator']}  " + (f"in the pool (note #{where[0]})" if where else
                  f"waiting: joins the pool in block {queued[n['pk']]}" if n["pk"] in queued else "not in the pool"))
        return 0
    if a.cmd in ("withdraw", "transfer"):
        notes = _load(a.notes)
        if not (0 <= a.index < len(notes)):
            raise SystemExit("no such note")
        note = notes[a.index]
        info = c.get(f"/address/{c.w['address']}")
        pks = _pks(c, note["validator"], note["denom"])
        try:
            shield.check_live(c.get(f"/spool/notes/{note['validator']}/{note['denom']}?limit=1").get("live", 0), a.exit_now)
        except shield.SmallRingError as e:
            raise SystemExit(f"refused: {e}\nTo go on anyway, without privacy: add --exit-now")
        if a.cmd == "withdraw":
            if a.to == c.w["address"]:
                print("WARNING: the destination is the wallet that sends this withdrawal. If it also made the deposit, everybody can link the two.", file=sys.stderr)
            payload = spool.build_withdraw(note, note["validator"], pks, info["chain_id"], a.to, parse_art(a.rfee), c.w["address"])
            return c.tx("spool_withdraw", payload, amount=0)
        payload = spool.build_transfer(note, note["validator"], pks, info["chain_id"], a.to_key, c.w["address"])
        return c.tx("spool_transfer", payload, amount=0)
    return 1


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", default="http://localhost:5001")
    p.add_argument("--wallet", default="")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pools")
    d = sub.add_parser("deposit"); d.add_argument("validator"); d.add_argument("shares"); d.add_argument("--notes", default="spool_notes.json")
    d.add_argument("--yes", action="store_true", help="skip the quantum-risk confirmation prompt")
    d.add_argument("--extra", type=int, default=100, help="percent added to the price as a budget (default 100; the rest comes back)")
    d = sub.add_parser("new-key"); d.add_argument("validator"); d.add_argument("shares"); d.add_argument("--notes", default="spool_notes.json")
    d = sub.add_parser("notes"); d.add_argument("--notes", default="spool_notes.json")
    d = sub.add_parser("withdraw"); d.add_argument("--notes", default="spool_notes.json")
    d.add_argument("--exit-now", action="store_true", help="go on even if fewer than 16 notes of this kind are in the pool (no privacy)")
    d.add_argument("--index", type=int, required=True); d.add_argument("--to", required=True); d.add_argument("--rfee", default="0")
    d = sub.add_parser("transfer"); d.add_argument("--notes", default="spool_notes.json")
    d.add_argument("--exit-now", action="store_true", help="go on even if fewer than 16 notes of this kind are in the pool (no privacy)")
    d.add_argument("--index", type=int, required=True); d.add_argument("--to-key", dest="to_key", required=True)
    return p


def main(argv=None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
