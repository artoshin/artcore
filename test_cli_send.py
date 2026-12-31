"""`cli.py send` / `send-nft` talk to the RUNNING node over HTTP (sign locally).

They used to open data/chain.json directly, which (a) no longer exists now that
the node stores its chain in SQLite and (b) required stopping the node first."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
import cli
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.units import art_to_artoshi
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest
from artcoin.wallet.wallet import Wallet

BASE = "http://testnode:5001"


@pytest.fixture
def node(tmp_path, monkeypatch):
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("miner")
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False),
                         {"active": False}, testnet=True)
    app.config["TESTING"] = True
    client = app.test_client()

    def fake_http(method, url, data=None, timeout=15):
        if not url.startswith(BASE):
            return 0, {"error": "connection refused"}
        path = url[len(BASE):]
        r = client.get(path) if method == "GET" else client.post(path, json=data)
        return r.status_code, r.get_json() or {}
    monkeypatch.setattr(cli, "_http_json", fake_http)

    wf = str(tmp_path / "w.json"); w.save(wf)
    return bc, w, wf


def test_send_goes_through_the_node_and_confirms_in_next_block(node, capsys):
    bc, w, wf = node
    bob = Wallet("bob")
    cli.cmd_send(wf, "", bob.address, 1.5, None, "", True, BASE)
    assert "accepted" in capsys.readouterr().out
    assert len(bc.pending_tx) == 1                       # sitting in the node's mempool
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert bc.get_balance(bob.address) == art_to_artoshi(1.5)


def test_send_rejected_by_node_is_reported_not_crashed(node, capsys):
    bc, w, wf = node
    cli.cmd_send(wf, "", Wallet("bob").address, 10_000_000, None, "", True, BASE)   # > balance
    out = capsys.readouterr().out
    assert "rejected" in out and bc.pending_tx == []


def test_send_unreachable_node_gives_clear_error(node, capsys):
    bc, w, wf = node
    cli.cmd_send(wf, "", Wallet("bob").address, 1, None, "", True, "http://nowhere:1")
    assert "Cannot read the node" in capsys.readouterr().out


def test_send_nft_moves_several_nfts_in_one_command(node, capsys):
    bc, w, wf = node
    bob = Wallet("bob")
    ids = [n.nft_id for n in bc.get_nfts(w.address)][:3]
    assert len(ids) == 3
    import threading, time
    stop = threading.Event()
    def miner():                                 # a block every moment, like a live node
        while not stop.is_set():
            time.sleep(0.05)
            if bc.pending_tx:
                bc.submit_block(mine_instant(bc, w.address))
    t = threading.Thread(target=miner); t.start()
    try:
        cli.cmd_send_nft(wf, "", bob.address, ",".join(ids), True, BASE)
    finally:
        stop.set(); t.join()
    assert "3/3 NFT transfers submitted" in capsys.readouterr().out
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert {n.nft_id for n in bc.get_nfts(bob.address)} == set(ids)


def test_send_nft_not_owner_is_rejected(node, capsys):
    bc, w, wf = node
    mallory = Wallet("mallory"); mf = os.path.join(os.path.dirname(wf), "m.json"); mallory.save(mf)
    nid = bc.get_nfts(w.address)[0].nft_id
    cli.cmd_send_nft(mf, "", mallory.address, nid, True, BASE)
    assert "0/1 NFT transfers submitted" in capsys.readouterr().out
    assert bc.nfts[nid].owner == w.address


def test_send_nft_unreachable_node(node, capsys):
    bc, w, wf = node
    cli.cmd_send_nft(wf, "", Wallet("b").address, "x", True, "http://nowhere:1")
    assert "Cannot reach the node" in capsys.readouterr().out
