"""What the nodes and the wallets tell a person about the privacy of a pool (docs/22, docs/24)."""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pytest

import test_shield as ts
from artcoin.core import constants as C
from artcoin.core import ringsig, shield
from artcoin.explorer.server import create_explorer
from artcoin.wallet.wallet import Wallet

HTML = open(os.path.join(HERE, "wallet", "artcoin-wallet.html"), encoding="utf-8").read()


@pytest.fixture
def emptied():
    """20 deposits, all withdrawn, then one new deposit."""
    env = ts.Env()
    d = ts.D1
    old = env.deposit(env.alice, d, 20)
    pks = {i: env.bc.assets.t["shield"][f"n:{d}:{i}"] for i in range(20)}
    payloads = []
    for n in old:
        p = shield.build_withdraw(n, pks, env.bc.chain_id, Wallet("z").address, 0, env.relay.address)
        env.step([env.relay.shield_withdraw_tx(env.bc, p)])
        payloads.append(p)
    env.deposit(env.alice, d, 1)
    return env, create_explorer([env.bc]).test_client(), d, payloads


def test_the_anonymity_set_counts_notes_still_in_the_pool(emptied):
    _, cl, d, _ = emptied
    row = next(r for r in cl.get("/shield/pool").get_json()["denominations"] if r["denom"] == d)
    assert (row["deposited"], row["unspent"], row["anonymity_set"]) == (21, 1, 1)
    assert cl.get(f"/shield/notes/{d}?limit=1").get_json()["live"] == 1
    with pytest.raises(shield.SmallRingError):
        shield.check_live(1, False)
    shield.check_live(1, True)
    shield.check_live(C.SHIELD_RING_SIZE, False)


def test_spent_images_can_be_listed_without_naming_ones_own(emptied):
    env, cl, d, payloads = emptied
    all_, off = [], 0
    while True:
        r = cl.get(f"/shield/spent?offset={off}&limit=7").get_json()
        all_ += r["images"]
        off += len(r["images"])
        if off >= r["total"]:
            break
    assert all_ == [p["image"] for p in payloads]              # in the order they were spent: a wallet only fetches the new ones
    assert cl.get("/spool/spent").get_json() == {"total": 0, "images": []}


def test_the_wallet_never_asks_a_node_about_its_own_key_image():
    assert "/spent/'" not in HTML and "'/spent?offset='" in HTML
    assert not re.search(r"nodeGet\([^)]*(image|keyImage)", HTML)


def test_the_wallet_does_not_silently_pay_the_depositing_address():
    body = HTML[HTML.index("function pvTarget("):].split("\n", 1)[0]
    assert "session" not in body and "Enter the address to pay" in body
    assert HTML.count("+ pvLinks(to, ") == 2                   # both withdrawals show what they give away
