#!/usr/bin/env python3
"""ArtCoin -- shield pool + stealth address command line (docs/22-shield-pool.md).

    python3 -m artcoin.shield_cli --node http://localhost:5001 --wallet w.json <command> ...

Commands
  pool                          deposits / withdrawals per denomination (no wallet needed)
  deposit DENOM [--notes FILE]  lock DENOM ART (1, 10, 100, 1000, 10000) and save the secret note to FILE
  deposit-amount AMOUNT         split AMOUNT (whole ART) into notes of the pool denominations and deposit each
  notes --notes FILE            show saved notes and whether they are confirmed / spent
  withdraw --notes FILE --index N --to ADDR [--rfee ART] [--exit-now]
                                withdraw note N to ADDR; THIS wallet is the relayer (pays the network fee and gets
                                --rfee). Use a different, funded wallet than the one that deposited.
  stealth-address               print your stealth meta-address (give it to people who want to pay you privately)
  stealth-send META AMOUNT      pay a meta-address (one-time address, ordinary transfer)
  stealth-scan [--blocks N]     find payments to you in the last N blocks and write their spend keys

THE NOTES FILE IS MONEY: anyone who reads a note's secret can withdraw it. Back it up, never share it.
"""
import argparse
import json
import os
import sys

from .assets_cli import Client, fmt_art, parse_art
from .core import constants as C
from .core import shield
from .wallet import stealth

ARTOSHI = 100_000_000


def _load_notes(path):
    if not path or not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)


def _save_notes(path, notes):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(notes, f, indent=1)
    os.replace(tmp, path)


def _denom(text) -> int:
    d = parse_art(text)
    if d not in C.SHIELD_DENOMS:
        raise SystemExit("denomination must be one of: " + ", ".join(str(x) for x in C.SHIELD_DENOMS_ART) + " ART")
    return d


QUANTUM_WARNING = """\
==================== QUANTUM-COMPUTER WARNING ====================
Shield notes are protected by secp256k1 cryptography only. The key of every
note is PUBLIC on the blockchain from the moment you deposit. If a large
quantum computer is ever built, its owner could spend every note still in the
pool and trace who made each past withdrawal. No such computer exists today,
but blockchain data is permanent.

  * keep in the pool only what you could afford to lose
  * withdraw as soon as you no longer need the privacy
  * never keep savings here (an ordinary address that has never sent a
    transaction is safer)

Details: docs/25-post-quantum.md
==================================================================
"""


def _quantum_gate(accepted: bool) -> None:
    """Print the warning before every deposit; a person at a terminal must type I UNDERSTAND (or pass --yes).
    Scripts (no terminal) are only warned, so automation keeps working."""
    print(QUANTUM_WARNING, file=sys.stderr)
    if accepted or not sys.stdin.isatty():
        return
    if input("Type I UNDERSTAND to continue: ").strip() != "I UNDERSTAND":
        raise SystemExit("cancelled: nothing was deposited")


def _deposit(c: Client, denom: int, notes_path: str) -> int:
    notes = _load_notes(notes_path)
    note = shield.new_note(denom)
    notes.append(note)
    _save_notes(notes_path, notes)                  # saved BEFORE submitting: a crash can never lose the secret
    return c.tx("shield_deposit", shield.deposit_payload(note), amount=denom)


def _wait_confirmed(c: Client, timeout: int = 7200) -> None:
    """A node accepts one pending action per sender at a time: wait until the previous one is in a block."""
    import time
    end = time.time() + timeout
    while time.time() < end:
        info = c.get(f"/address/{c.w['address']}")
        if int(info.get("next_nonce", info["nonce"] + 1)) == int(info["nonce"]) + 1:
            return
        time.sleep(2)
    raise SystemExit("timed out waiting for the previous deposit to confirm")


def _pk_index(c: Client, denom: int) -> dict:
    out, offset = {}, 0
    while True:
        r = c.get(f"/shield/notes/{denom}?offset={offset}&limit=2000")
        for n in r["notes"]:
            out[n["index"]] = n["pk"]
        offset += len(r["notes"])
        if not r["notes"] or offset >= r["total"]:
            return out


def run(a) -> int:
    c = Client(a.node, a.wallet or "")
    if a.cmd == "pool":
        r = c.get("/shield/pool")
        print(f"ring size up to {C.SHIELD_RING_SIZE}; custody {fmt_art(r['custody_art'])}")
        for row in r["denominations"]:
            print(f"  {fmt_art(row['denom']):>16}  deposited {row['deposited']:>5}  withdrawn {row['withdrawn']:>5}"
                  f"  {('private (ring %d)' % row['anonymity_set']) if row['anonymity_set'] >= C.SHIELD_RING_SIZE else ('exit only, anonymity set %d' % row['anonymity_set']) if row['can_withdraw'] else 'empty'}")
        return 0
    if a.cmd == "deposit":
        _quantum_gate(a.yes)
        return _deposit(c, _denom(a.denom), a.notes)
    if a.cmd == "deposit-amount":
        _quantum_gate(a.yes)
        try:
            parts = shield.split_amount(parse_art(a.amount))
        except ValueError as e:
            raise SystemExit(f"error: {e}")
        print(f"{len(parts)} notes: " + ", ".join(fmt_art(p) for p in parts))
        rc = 0
        for k, p in enumerate(parts):
            if k:
                _wait_confirmed(c)
            rc |= _deposit(c, p, a.notes)
        return rc
    if a.cmd == "notes":
        notes = _load_notes(a.notes)
        index = {d: _pk_index(c, d) for d in {n["denom"] for n in notes}}
        for i, n in enumerate(notes):
            where = [k for k, v in index[n["denom"]].items() if v == n["pk"]]
            print(f"  [{i}] {fmt_art(n['denom']):>14}  " + ("confirmed in pool (note #%d)" % where[0] if where else "not in pool"))
        return 0
    if a.cmd == "withdraw":
        notes = _load_notes(a.notes)
        if not (0 <= a.index < len(notes)):
            raise SystemExit("no such note")
        note = notes[a.index]
        info = c.get(f"/address/{c.w['address']}")
        rfee = parse_art(a.rfee)
        if a.to == c.w["address"]:
            print("WARNING: the destination is the wallet that sends this withdrawal. If it also made the deposit, everybody can link the two.", file=sys.stderr)
        try:
            shield.check_live(c.get(f"/shield/notes/{note['denom']}?limit=1").get("live", 0), a.exit_now)
            payload = shield.build_withdraw(note, _pk_index(c, note["denom"]), info["chain_id"], a.to, rfee, c.w["address"],
                                            allow_small_ring=a.exit_now)
        except shield.SmallRingError as e:
            raise SystemExit(f"refused: {e}\nTo leave anyway, without privacy: add --exit-now")
        return c.tx("shield_withdraw", payload, amount=0)
    if a.cmd == "stealth-address":
        print(stealth.StealthKeys.from_private_key_hex(c.w["private_key_hex"]).meta_address())
        return 0
    if a.cmd == "stealth-send":
        pay = stealth.derive_payment(a.meta)
        ok, msg = c.s.submit_action(c.node, c.w, "transfer", pay["address"], parse_art(a.amount), pay["memo"])
        print(("submitted to " if ok else "REFUSED: ") + (pay["address"] if ok else msg))
        return 0 if ok else 1
    if a.cmd == "stealth-scan":
        keys = stealth.StealthKeys.from_private_key_hex(c.w["private_key_hex"])
        height = c.get("/stats")["height"]
        found, start = [], max(0, height - a.blocks)
        for i in range(start, height + 1):
            blk = c.get(f"/block/{i}")
            found += stealth.scan(keys, blk["transactions"])
        for f in found:
            print(f"  {f['address']}  {fmt_art(f['amount'])}  spend key: {f['private_key_hex']}")
        if not found:
            print("  nothing found")
        return 0
    return 1


def build_parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--node", default="http://localhost:5001")
    p.add_argument("--wallet", default="")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pool")
    d = sub.add_parser("deposit"); d.add_argument("denom"); d.add_argument("--notes", default="shield_notes.json"); d.add_argument("--yes", action="store_true", help="skip the quantum-risk confirmation prompt")
    d = sub.add_parser("deposit-amount"); d.add_argument("amount"); d.add_argument("--notes", default="shield_notes.json"); d.add_argument("--yes", action="store_true", help="skip the quantum-risk confirmation prompt")
    d = sub.add_parser("notes"); d.add_argument("--notes", default="shield_notes.json")
    d = sub.add_parser("withdraw"); d.add_argument("--notes", default="shield_notes.json")
    d.add_argument("--exit-now", action="store_true", help="withdraw even if the pool is too small for a private ring: the withdrawal "
                   "will be linked to your deposit (anonymity set = the notes in the pool)")
    d.add_argument("--index", type=int, required=True); d.add_argument("--to", required=True); d.add_argument("--rfee", default="0")
    sub.add_parser("stealth-address")
    d = sub.add_parser("stealth-send"); d.add_argument("meta"); d.add_argument("amount")
    d = sub.add_parser("stealth-scan"); d.add_argument("--blocks", type=int, default=1000)
    return p


def main(argv=None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
