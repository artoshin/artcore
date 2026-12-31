#!/usr/bin/env python3
"""Merge a wallet's ArtNFTs up the rarity ladder until it owns a given number of NFTs of one rarity.

    python tools/nft_merge_up.py --wallet wallets/miner1.json --node http://localhost:5001 --target Mythic --count 10
    python tools/nft_merge_up.py ... --yes          # carry it out (without --yes only the plan is shown)

Merge rules (core/nft.py): 10 Common -> Uncommon, 5 Uncommon -> Rare, 3 Rare -> Epic, 2 Epic -> Legendary,
2 Legendary -> Mythic; each merge burns a fee in ART (10 / 25 / 60 / 150 / 400). NFTs that are locked by a validator
(staked_to) or held by the market are never touched. Within a rarity the NFTs with the lowest art score are merged
first. The plan counts what the wallet already owns at every level, so only the missing part is made.

Merges are sent in rounds: every round sends what can be made from the NFTs owned now (at most 25 unconfirmed
transactions, the mempool limit per sender), waits for them to be mined and reads the wallet again. Run it again
at any time: it starts from what the chain shows.
"""
import argparse
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from artcoin.core.nft import MERGE_RULES, MERGE_FEE, RARITY_ORDER  # noqa: E402

ARTOSHI = 100_000_000
MAX_PENDING = 25


def http(url, data=None, timeout=60):
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(3 + 3 * attempt)
                continue
            try:
                return json.loads(e.read().decode())
            except Exception:
                return {"error": f"HTTP {e.code}"}
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(2 + 2 * attempt)
    return {"error": "node not reachable"}


def free_nfts(info):
    """NFTs this address may merge: owned, not locked by a validator, not in market custody."""
    return [n for n in info.get("nfts", []) if not n.get("staked_to") and not n.get("listed") and not n.get("custody")]


def plan(counts, target, count):
    """counts: {rarity: owned}. Returns ({rarity: merges to make FROM that rarity}, missing_common).
    Top-down: the target rarity lacks max(0, count - owned); each missing NFT of rarity r needs MERGE_RULES[r-1]
    NFTs of rarity r-1, of which the owned ones are used first."""
    ti = RARITY_ORDER.index(target)
    merges = {}
    need = max(0, count - counts.get(target, 0))
    for i in range(ti - 1, -1, -1):
        r = RARITY_ORDER[i]
        merges[r] = need                           # merges from r produce the `need` missing NFTs of rarity r+1
        need = max(0, need * MERGE_RULES[r] - counts.get(r, 0))
    return merges, need                            # need > 0 here: not enough Common NFTs


def fee_of(merges):
    return sum(n * MERGE_FEE[r] for r, n in merges.items())


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--wallet", required=True)
    p.add_argument("--node", default="http://localhost:5001")
    p.add_argument("--target", default="Mythic", choices=RARITY_ORDER[1:])
    p.add_argument("--count", type=int, default=10, help="how many NFTs of the target rarity the wallet should own")
    p.add_argument("--yes", action="store_true", help="send the merges (otherwise only print the plan)")
    p.add_argument("--wait", type=float, default=600, help="seconds to wait for one round to be mined")
    a = p.parse_args(argv)
    node = a.node.rstrip("/")

    from artcoin.wallet.wallet import Wallet
    with open(a.wallet) as f:
        raw = json.load(f)
    if raw.get("encrypted"):
        pw = os.environ.get("ARTCOIN_PASSPHRASE") or getpass.getpass(f"Passphrase for {os.path.basename(a.wallet)}: ")
        w = Wallet.load(a.wallet, pw)
    else:
        w = Wallet.load(a.wallet)
    addr = w.address

    info = http(f"{node}/address/{addr}")
    if "nfts" not in info:
        print(f"cannot read {addr} from {node}: {info.get('error')}")
        return 2
    nfts = free_nfts(info)
    counts = {r: sum(1 for n in nfts if n["rarity"] == r) for r in RARITY_ORDER}
    merges, missing = plan(counts, a.target, a.count)
    fee = fee_of(merges)
    print(f"Wallet  : {addr}")
    print(f"Balance : {info['balance'] / ARTOSHI:,.4f} ART")
    print("Free NFTs: " + ", ".join(f"{r} {counts[r]}" for r in RARITY_ORDER))
    print(f"Goal    : {a.count} x {a.target} (have {counts[a.target]})")
    if counts[a.target] >= a.count:
        print("Nothing to do.")
        return 0
    print("Plan    : " + ", ".join(f"{n} x merge {r}" for r, n in sorted(merges.items(), key=lambda x: RARITY_ORDER.index(x[0])) if n)
          + f"  ({sum(merges.values())} transactions)")
    print(f"Fees    : {fee / ARTOSHI:,.0f} ART burned")
    if missing:
        print(f"NOT POSSIBLE: {missing} more Common NFTs are needed.")
        return 1
    if fee > info["balance"]:
        print("NOT POSSIBLE: the balance does not cover the merge fees.")
        return 1
    if not a.yes:
        print("\nDry run. Add --yes to send the merges.")
        return 0

    chain = SimpleNamespace(chain_id=info.get("chain_id") or http(f"{node}/stats").get("chain_id", ""))
    rounds = 0
    while True:
        info = http(f"{node}/address/{addr}")
        nfts = free_nfts(info)
        counts = {r: sum(1 for n in nfts if n["rarity"] == r) for r in RARITY_ORDER}
        if counts[a.target] >= a.count:
            print(f"\nDone: {counts[a.target]} x {a.target}. Free NFTs: "
                  + ", ".join(f"{r} {counts[r]}" for r in RARITY_ORDER))
            return 0
        merges, missing = plan(counts, a.target, a.count)
        if missing:
            print(f"Stopped: {missing} more Common NFTs are needed.")
            return 1
        by_rar = {r: sorted((n for n in nfts if n["rarity"] == r), key=lambda n: (n.get("art_score", 0), n["nft_id"]))
                  for r in RARITY_ORDER}
        batch = []                                  # [(rarity, [ids])] -- highest level first, so the goal comes sooner
        for r in sorted(merges, key=lambda x: -RARITY_ORDER.index(x)):
            k = min(merges[r], len(by_rar[r]) // MERGE_RULES[r])
            for j in range(k):
                batch.append((r, [n["nft_id"] for n in by_rar[r][j * MERGE_RULES[r]:(j + 1) * MERGE_RULES[r]]]))
        batch = batch[:MAX_PENDING]
        if not batch:
            print("Stopped: nothing can be merged right now.")
            return 1
        rounds += 1
        nonce = int(info.get("next_nonce", int(info.get("nonce", 0)) + 1))   # /address "nonce" = last confirmed one
        sent = 0
        for r, ids in batch:
            tx = w.nft_merge_tx(chain, ids, MERGE_FEE[r], nonce=nonce)
            resp = http(f"{node}/tx/receive", tx.to_dict())
            if resp.get("ok"):
                sent += 1
                nonce += 1
            else:
                print(f"  refused ({r}): {resp.get('msg') or resp.get('error') or resp}")
                break
        print(f"round {rounds}: sent {sent} merges ("
              + ", ".join(f"{sum(1 for x, _ in batch[:sent] if x == r)} {r}" for r in RARITY_ORDER
                          if any(x == r for x, _ in batch[:sent])) + "), waiting for the block...")
        if not sent:
            return 1
        end = time.time() + a.wait
        while time.time() < end:
            time.sleep(2)
            cur = http(f"{node}/address/{addr}")
            if int(cur.get("nonce", -1)) >= nonce - 1:          # the last merge sent is mined
                break
        else:
            print("Stopped: the merges were not mined in time; run the command again later.")
            return 1


if __name__ == "__main__":
    sys.exit(main())
