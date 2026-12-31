"""Double spends raced over two real nodes (REST + P2P sockets), both mining, two validators at each: tools/ilock_check.py
--tests race passes against them. On testnet 4 (25 December) this stopped every miner."""
import argparse
import os
import random
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))

import pytest
from werkzeug.serving import make_server

import ilock_check as I
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import mine_instant
from artcoin.network.node import create_node, run_attest_loop, run_ilock_loop
from artcoin.validator.guard import AttestGuard
from artcoin.wallet.wallet import Wallet
from test_chainlock import _anchor_now, _cfg, _validators  # noqa: F401  (autouse config fixture)
from test_multinode_convergence import relay


def _wait(cond, secs=20):
    end = time.time() + secs
    while time.time() < end and not cond():
        time.sleep(0.1)
    return cond()


@pytest.fixture
def two(tmp_path):
    """(n1, n2, their URLs, the funder's wallet file): two nodes over sockets, both mining, four validators."""
    n1, n2, funder = Blockchain(testnet=True), Blockchain(testnet=True), Wallet("f")
    for _ in range(8):
        b = mine_instant(n1, funder.address)
        n1.submit_block(b)
        relay(n1, n2, b)
    vs = _validators(n1, n2, n=4)
    for bc in (n1, n2):
        _anchor_now(bc)
    base = random.randint(21000, 28000)
    stop, state, servers, nets = threading.Event(), {"active": True}, [], []
    for i, bc in enumerate((n1, n2)):
        peers = {f"127.0.0.1:{base}"} if i else set()
        app, net, *_ = create_node([bc], peers, funder, None, {"active": False}, testnet=True, port=base + i)
        for lim in list(app.extensions.get("limiter", [])):
            lim.enabled = False
        net.start_server()
        net.start_maintenance()
        nets.append(net)
        app.config["TX_RELAY"] = lambda tx, net=net: threading.Timer(0.3, net.broadcast_tx, [tx]).start()   # a slow link
        srv = make_server("127.0.0.1", 0, app, threaded=True)
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    nets[1].connect("127.0.0.1", base + 1000)
    assert _wait(lambda: all(any(p.handshaked for p in n.peers.values()) for n in nets)), "the nodes did not connect"
    # three validators that read now one node, now the other (standalone --node / --extra-node), and one at the second node:
    # either side of a race can get its lock, so both nodes come to hold losing transactions
    ref, guard = [n1], AttestGuard()

    def switch():
        while not stop.is_set():
            time.sleep(0.4)
            ref[0] = random.choice((n1, n2))
    threading.Thread(target=switch, daemon=True).start()

    def both(kind):                                        # an ilock / attestation reaches both nodes
        return (lambda m: [bc.add_ilock(dict(m)) for bc in (n1, n2)]) if kind else (lambda m: [bc.add_attestation(m) for bc in (n1, n2)])
    for r, w, g in ((ref, vs[:3], guard), ([n2], vs[3:], AttestGuard())):
        threading.Thread(target=run_ilock_loop, args=(r, w, state, 0.05), kwargs={"relay": both(1), "guard": g}, daemon=True).start()
        threading.Thread(target=run_attest_loop, args=(r, w, state, 0.3), kwargs={"relay": both(0), "guard": g}, daemon=True).start()

    def miner(bc, net, w):
        while not stop.is_set():
            time.sleep(random.uniform(1.0, 2.5))
            blk = mine_instant(bc, w.address)
            if bc.submit_block(blk)[0]:
                net.broadcast_block(blk)
    for bc, net in zip((n1, n2), nets):
        threading.Thread(target=miner, args=(bc, net, Wallet("m")), daemon=True).start()
    path = str(tmp_path / "funder.json")
    funder.save(path)
    url = [f"http://127.0.0.1:{s.server_port}" for s in servers]
    yield n1, n2, url, path
    stop.set()
    state["active"] = False
    for s in servers:
        s.shutdown()
    for n in nets:
        n.stop_server()


def test_races_over_two_mining_nodes(two):
    _, _, url, path = two
    c = I.Checks(argparse.Namespace(wallet=path, node=url[0], compare=url[1], tests="race", count=30, interval=0.05, jitter=0.05))
    real = I.Checks.race
    c.race = lambda p: real(c, p, wallets=10, stall=25)
    c.run()
    assert all(ok for _, ok, _ in c.results), c.results


def test_spam_on_a_full_mempool_leaves_no_locked_payment_behind(two, monkeypatch, tmp_path):
    """tools/stress_spam.py on a mempool of 60: ordinary payments get in, and every payment that got a lock is mined (on
    testnet 4 the full mempool dropped payments while the validators were locking them)."""
    import json
    import stress_spam as S
    from artcoin.core import constants as C
    monkeypatch.setattr(C, "MAX_MEMPOOL_SIZE", 60)
    n1, n2, url, path = two
    out = tmp_path / "spam"
    S.main(["--node", url[0], "--spam-nodes", ",".join(url), "--wallet", path, "--out", str(out), "--count", "60", "--amount", "0.5",
            "--minutes", "0.7", "--drain-minutes", "1", "--settle-minutes", "0.2", "--threads", "6", "--user-every", "2", "--yes"])
    rep = json.load(open(out / "report.json"))
    print(rep["answers"])
    print("REFUSED", [ln for ln in (out / "report.md").read_text().splitlines() if ln.startswith("* t=")])
    res = {c["name"]: (c["ok"], c["detail"]) for c in rep["checks"]}
    assert _wait(lambda: not n1.pending_tx and not n2.pending_tx, 60)
    lost = [k for bc in (n1, n2) for k in bc.ilocks.locked if k[1] > bc.account_nonces.get(k[0], 0)]
    print("locked, never mined:", len(lost))
    assert not lost
    # one of a few ordinary payments may be answered "Conflicts with an InstantLock": the wallet was told that the one before
    # it was dropped, it sends the nonce again, and the first one got its lock after all (and is mined)
    ok, detail = res.pop("an ordinary payment at the quoted fee got in during the spam")
    got, sent = map(int, detail.split()[0].split("/"))
    assert got >= 0.7 * sent, detail
    assert all(ok for ok, _ in res.values()), res
