"""Regression tests for audit findings."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from artcoin.core import constants as C
from artcoin.core import difficulty as D
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet


def test_audit1_block_timestamp_cannot_precede_launch():
    RegtestConfig.apply()
    old = C.LAUNCH_TIMESTAMP
    try:
        C.LAUNCH_TIMESTAMP = int(time.time()) - 1000
        bc = Blockchain(testnet=True)
        blk = mine_instant(bc, Wallet("m").address)
        blk.timestamp = 1                                   # the attack: stamp block 1 with ts=1
        blk.hash = blk.compute_hash()
        ok, msg = bc.submit_block(blk)
        assert not ok and "before launch" in msg
        good = mine_instant(bc, Wallet("m").address)        # an honest timestamp is fine
        assert bc.submit_block(good)[0]
    finally:
        C.LAUNCH_TIMESTAMP = old


def test_audit1_the_attack_is_real_without_the_floor():
    import math
    t0 = D.bits_to_target(26)
    now = int(time.time())
    honest = D.asert_target(t0, now - 600, 1, now)
    attack = D.asert_target(t0, 1, 1, now)
    assert 256 - math.log2(honest) > 25 and 256 - math.log2(attack) < 2


def test_audit6_internal_error_restores_the_state(monkeypatch):
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    m = Wallet("m")
    for _ in range(5):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    from artcoin.core.state_hash import state_hash
    h = state_hash(bc)
    blk = mine_instant(bc, m.address)
    orig = bc.registry.process_unbonding

    def boom(*a, **k):                                   # fails AFTER the UTXO set was already updated
        raise ZeroDivisionError("simulated bug")
    monkeypatch.setattr(bc.registry, "process_unbonding", boom)
    ok, msg = bc.submit_block(blk)
    assert not ok and "state restored" in msg
    assert state_hash(bc) == h and bc.height == 5
    assert bc.submit_block(mine_instant(bc, m.address))[0]       # the node keeps working (the patch lived on the old registry)


def test_audit12_pool_ignores_member_weight_and_duplicate_shares():
    from artcoin.pool.mining_pool import MiningPool
    p = MiningPool("ART1pool")
    p.join("a")
    h = "ab" * 32
    assert p.submit_share("a", h, weight=1e18)[0]
    assert p.members["a"]["weight"] == 1.0
    assert not p.submit_share("a", h)[0]                       # duplicate
    assert not p.submit_share("a", "zz")[0]                     # not a hash
    for bad in (float("nan"), -1.0, 0.5, True):
        with pytest.raises(ValueError):
            MiningPool("ART1pool", fee_pct=bad)


def test_audit5_utxo_supply_counter_and_pruned_owner_lists():
    from artcoin.core.utxo import UTXOSet
    u = UTXOSet()
    for i in range(50):
        u.add(f"t{i}", 0, "a", 10, i)
    u.add("x", 0, "b", 5, 1)
    assert u.total_supply() == 505
    u._deduct("a", 255, 60, ref="r1")           # spends 26 outputs (260) -> change 5
    assert u.total_supply() == 505 - 255
    assert u.get_balance("a") == 500 - 255
    assert len(u._by_owner["a"]) == 24 + 1      # only unspent outputs (+ change) stay in the owner's list
    u.spend("x", 0)
    assert u.total_supply() == 505 - 255 - 5
    assert u.total_supply() == sum(x.amount for x in u._utxos.values() if not x.spent)
    assert UTXOSet.from_dict(u.to_dict()).total_supply() == u.total_supply()
    # many spends from one address stay fast: 4000 outputs, 3999 one-output spends
    v = UTXOSet()
    for i in range(4000):
        v.add(f"t{i}", 0, "a", 1, i)
    t0 = time.time()
    for i in range(3999):
        v._deduct("a", 1, i, ref=str(i))
    assert time.time() - t0 < 2.0 and v.get_balance("a") == 1


def test_audit13_restored_wallet_has_no_made_up_seed_phrase():
    w = Wallet("a")
    r = Wallet.from_private_key("a", w.private_key_hex, w.rescue_commitment_hex)
    assert r.address == w.address and r.seed_phrase == ""
    assert Wallet.from_seed_phrase("a", w.seed_phrase).address == w.address


def test_audit12_pool_is_off_by_default():
    from artcoin.core import constants as K
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    old = K.MINING_POOL_ENABLED
    try:
        K.MINING_POOL_ENABLED = False
        ok, msg = bc.start_mining_pool("ART1pool")
        assert not ok and "disabled" in msg
    finally:
        K.MINING_POOL_ENABLED = old


def test_v28_audit_corrupted_copy_of_a_side_block_does_not_poison_the_honest_one():
    import copy
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    m, r = Wallet("m"), Wallet("r")
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    tx = m.create_tx(bc, r.address, 1.0, fee=0.001)
    assert bc.add_transaction(tx)[0]
    side = mine_instant(bc, Wallet("rival").address)                 # the rival block (same parent as the next main block)
    assert any(t.tx_hash() == tx.tx_hash() for t in side.transactions)
    main = mine_instant(bc, m.address)
    assert bc.submit_block(main)[0]                                   # we follow `main`; `side` now competes with it
    bad = copy.deepcopy(side)
    bad.transactions[1].signature = bad.transactions[1].signature[:-2] + ("00" if not bad.transactions[1].signature.endswith("00") else "11")
    assert bad.hash == side.hash                                      # same hash, broken witness
    ok, msg = bc.submit_block(bad)
    assert not ok and "signature" in msg.lower()
    assert side.hash not in bc.__dict__.get("_bad_blocks", set()) and side.hash not in bc.side_blocks
    ok, msg = bc.submit_block(side)                                    # the honest copy is still welcome
    assert "Bad signature" not in msg and "failed validation" not in msg
    assert side.hash in bc.side_blocks                                 # stored as a competing branch ("Orphan block" = kept)


def test_v28_audit_p2p_pre_handshake_and_eclipse_limits():
    import socket
    from artcoin.network.p2p import P2PNetwork, PeerConnection
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[bc], testnet=True, max_peers=20)
    seen = []
    net._handlers["block"] = lambda peer, data: seen.append(data)

    class P:                                    # a peer that has not completed version / verack
        handshaked = False
        addr = ("8.8.8.8", 1)
        def send(self, *a, **k):
            return True
    net._penalize = lambda *a, **k: None
    net._on_message(P(), "block", {"x": 1})
    assert seen == []                           # ignored before the handshake
    P.handshaked = True
    net._on_message(P(), "block", {"x": 1})
    assert seen == [{"x": 1}]

    socks = []
    def conn(ip):
        a, b = socket.socketpair()
        socks.extend([a, b])
        return net._add_peer(a, (ip, 40000 + len(socks)))
    got = [conn("8.8.8.8") for _ in range(5)]
    assert sum(1 for p in got if p) == net.MAX_INBOUND_PER_IP        # one public IP cannot fill the node
    assert all(conn(f"127.0.0.{i}") for i in range(2, 6))            # local networks (tests, LANs) are not limited
    for p in list(net.peers.values()):
        p.force_close()
    for s in socks:
        s.close()


def test_v28_audit_side_cache_has_a_transaction_budget():
    import types
    C.MAX_SIDE_BLOCK_TXS = 100
    from test_hardening import _fake
    def blk(name, work_bits, ntx):
        b = _fake(name, work_bits)
        b.transactions = [None] * ntx
        return b
    from artcoin.core.blockchain import Blockchain as B
    cache = {}
    assert B._cache_put(cache, 1000, blk("a", 5, 60))
    assert B._cache_put(cache, 1000, blk("b", 5, 30))
    assert not B._cache_put(cache, 1000, blk("c", 5, 30))        # 120 txs > 100 and not better than the worst -> refused
    assert B._cache_put(cache, 1000, blk("d", 9, 30))            # better work: evicts until it fits
    assert sum(len(b.transactions) for b in cache.values()) <= 100


def test_v28_audit_block_packing_uses_the_real_serialised_size():
    """A candidate filled to the limit must be accepted by the node's own size check (it was ~1.7x too big)."""
    import json
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    m, r = Wallet("m"), Wallet("r")
    for _ in range(5):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    tx = m.create_tx(bc, r.address, 0.0, fee=0.001)
    assert tx.size_bytes() < tx.wire_size() * 0.7                     # the estimate really is far too small
    assert tx.wire_size() == len(json.dumps(tx.to_dict()).encode()) + 2
    C.MAX_BLOCK_BYTES = C.BLOCK_BASE_BYTES + 40 * tx.wire_size()      # room for ~40 of them
    wallets = [Wallet(f"w{i}") for i in range(60)]
    for w in wallets[:3]:
        pass
    # 60 senders with one transaction each (needs funds): fund them first
    for w in wallets:
        assert bc.add_transaction(m.create_tx(bc, w.address, 5.0, fee=0.001))[0]
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    for w in wallets:
        assert bc.add_transaction(w.create_tx(bc, r.address, 0.1, fee=0.001))[0]
    blk = mine_instant(bc, m.address)
    assert len(blk.transactions) - 1 <= 40
    ok, msg = bc.submit_block(blk)
    assert ok, msg


def test_v28_1_admin_routes_refuse_cross_site_and_rebinding_requests():
    from artcoin.network.node import create_node
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    miner = Wallet("m")
    out = create_node([bc], set(), miner, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    c = app.test_client()
    ok = lambda **h: c.post("/node/mine/stop", headers=h, environ_base={"REMOTE_ADDR": "127.0.0.1"})
    assert ok().status_code == 200                                              # curl / the CLI
    assert ok(Origin="http://localhost:5001").status_code == 200                # the node's own page
    assert ok(Origin="http://evil.example", **{"Content-Type": "text/plain"}).status_code == 403   # cross-site form
    assert ok(**{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert ok(Host="evil.example").status_code == 403                           # DNS rebinding
    assert c.post("/node/mine/stop", environ_base={"REMOTE_ADDR": "10.0.0.5"}).status_code == 403


def test_v28_1_per_ip_limit_counts_an_ipv6_48_as_one_host():
    from artcoin.network.p2p import P2PNetwork
    k = P2PNetwork._ip_key
    assert k("2001:db8:1:2::1") == k("2001:db8:1:2:ffff::9") == k("2001:db8:1:3::1") != k("2001:db8:2:2::1")      # one /48 = one host
    assert k("::ffff:8.8.8.8") == k("8.8.8.8") == "8.8.8.8"


def _db_chain(tmp_path, n=6):
    RegtestConfig.apply()
    path = str(tmp_path / "chain.db")
    bc = Blockchain.open_db(path, testnet=True)
    m = Wallet("m")
    for _ in range(n):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    bc.flush_state()
    bc.store.close()
    return path, m


def test_v28_2_edited_snapshot_is_detected_and_rebuilt_from_the_blocks(tmp_path):
    import json
    import sqlite3
    from artcoin.core.state_hash import state_hash
    path, m = _db_chain(tmp_path)
    good = Blockchain.open_db(path, testnet=True)
    want = state_hash(good)
    supply = good.utxo.total_supply()
    good.store.close()
    con = sqlite3.connect(path)
    state = json.loads(con.execute("SELECT value FROM meta WHERE key='chainstate'").fetchone()[0])
    first = next(iter(state["utxo"]["utxos"].values())) if isinstance(state["utxo"].get("utxos"), dict) else None
    # an attacker (or a bad disk) adds money to the UTXO set inside the snapshot, without touching the digest
    orig = json.dumps(state)
    text = orig.replace('"amount": ', '"amount": 9', 1)
    assert text != orig, "the test must really change the snapshot"
    con.execute("UPDATE meta SET value=? WHERE key='chainstate'", (text,))
    con.commit()
    con.close()
    bc = Blockchain.open_db(path, testnet=True)
    assert state_hash(bc) == want and bc.utxo.total_supply() == supply
    bc.store.close()


def test_v28_2_snapshot_without_its_mac_is_not_trusted(tmp_path):
    """Deleting the authentication row (or the whole digest) must not switch the check off."""
    import json
    import sqlite3
    from artcoin.core.state_hash import state_hash
    path, m = _db_chain(tmp_path)
    good = Blockchain.open_db(path, testnet=True)
    want, supply = state_hash(good), good.utxo.total_supply()
    good.store.close()
    con = sqlite3.connect(path)
    state = json.loads(con.execute("SELECT value FROM meta WHERE key='chainstate'").fetchone()[0])
    orig = json.dumps(state)
    forged = orig.replace('"amount": ', '"amount": 9', 1)
    assert forged != orig
    con.execute("UPDATE meta SET value=? WHERE key='chainstate'", (forged,))
    con.execute("DELETE FROM meta WHERE key LIKE 'chainstate_%' AND key != 'chainstate_height'")
    con.commit()
    con.close()
    bc = Blockchain.open_db(path, testnet=True)
    assert state_hash(bc) == want and bc.utxo.total_supply() == supply
    bc.store.close()


def test_v28_2_a_forged_mac_needs_the_key_file_and_the_tip_is_checked_too(tmp_path):
    import hashlib
    import hmac
    import json
    import sqlite3
    from artcoin.core.state_hash import state_hash
    path, m = _db_chain(tmp_path)
    key = open(path + ".key", "rb").read()
    assert len(key) == 32 and (os.stat(path + ".key").st_mode & 0o077) == 0       # secret, mode 600
    con = sqlite3.connect(path)
    state = json.loads(con.execute("SELECT value FROM meta WHERE key='chainstate'").fetchone()[0])
    height = int(con.execute("SELECT value FROM meta WHERE key='chainstate_height'").fetchone()[0])
    state["tip_hash"] = "00" * 32                    # an attacker WITH the key still cannot make the snapshot match the blocks
    text = json.dumps(state)
    mac = hmac.new(key, f"{height}|".encode() + text.encode(), hashlib.sha256).hexdigest()
    con.execute("UPDATE meta SET value=? WHERE key='chainstate'", (text,))
    con.execute("UPDATE meta SET value=? WHERE key='chainstate_mac'", (mac,))
    con.commit()
    con.close()
    bc = Blockchain.open_db(path, testnet=True)                 # tip mismatch -> replay
    assert bc.chain[-1].hash != "00" * 32 and bc.height == 6
    h = state_hash(bc)
    bc.flush_state()
    bc.store.close()
    again = Blockchain.open_db(path, testnet=True, verify=True)   # ARTCOIN_VERIFY_DB=1 always replays
    assert state_hash(again) == h
    again.store.close()
    os.remove(path + ".key")                                     # a database copied without its key is rebuilt, not trusted
    third = Blockchain.open_db(path, testnet=True)
    assert state_hash(third) == h
    third.store.close()


def test_v28_2_failed_replay_keeps_a_backup_instead_of_destroying_the_chain(tmp_path):
    import glob
    import json
    import sqlite3
    path, m = _db_chain(tmp_path)
    con = sqlite3.connect(path)
    row = con.execute("SELECT data FROM blocks WHERE height=3").fetchone()
    d = json.loads(row[0])
    d["merkle_root"] = "ab" * 32                                  # block 3 no longer validates
    con.execute("UPDATE blocks SET data=? WHERE height=3", (json.dumps(d),))
    con.execute("DELETE FROM meta WHERE key='chainstate_mac'")    # force a replay
    con.commit()
    con.close()
    bc = Blockchain.open_db(path, testnet=True)
    assert bc.height == 2                                         # cut at the bad block ...
    backups = glob.glob(path + ".bad-*")
    assert len(backups) == 1                                      # ... but the full original database is kept
    saved = sqlite3.connect(backups[0])
    assert saved.execute("SELECT COUNT(*) FROM blocks").fetchone()[0] == 7      # genesis + 6
    saved.close()
    bc.store.close()


def test_v28_2_resync_pages_with_the_servers_page_size_and_is_bounded(monkeypatch):
    """The server returns at most 100 blocks per /chain request: resync must ask for 100, not 500, and must stop when a peer
    keeps sending more data than any real chain has."""
    import re
    import types
    total = 250
    served = {"max_size": 0}

    def fake_get(url, timeout=10):
        size = int(re.search(r"size=(\d+)", url).group(1))
        off = int((re.search(r"offset=(\d+)", url) or [0, 0])[1])
        served["max_size"] = max(served["max_size"], size)
        size = min(size, 100)                                             # what the real server does
        blocks = [{"index": i} for i in range(off, min(off + size, total))]
        content = b"x" * 10
        return types.SimpleNamespace(content=content, json=lambda: {"length": total, "blocks": blocks})
    import requests
    monkeypatch.setattr(requests, "get", fake_get)
    got = Blockchain.resync(["node:1"])
    assert [b["index"] for b in got] == list(range(total)) and served["max_size"] <= 100

    C.MAX_RESYNC_BYTES = 25                                              # a tiny budget: the peer's pages exceed it
    assert Blockchain.resync(["node:1"]) is None


def test_v28_2_resync_ignores_a_peer_announcing_an_impossible_chain(monkeypatch):
    import types
    import requests
    C.LAUNCH_TIMESTAMP = int(time.time()) - 86_400 * 10               # launched ten days ago
    cap = Blockchain._max_plausible_length()
    assert 10_000 < cap < 10 * 86_400 * 20 // C.BLOCK_TIME + 20_000
    calls = []

    def fake_get(url, timeout=10):
        calls.append(url)
        return types.SimpleNamespace(content=b"x", json=lambda: {"length": 10 ** 12, "blocks": [{"index": 0}]})
    monkeypatch.setattr(requests, "get", fake_get)
    assert Blockchain.resync(["liar:1"]) is None
    assert len(calls) == 1                                           # it never even started downloading
    C.LAUNCH_TIMESTAMP = 0
    assert Blockchain._max_plausible_length() > 10 ** 15             # no launch time: only the byte budget applies


def test_v28_2_asert_is_anchored_at_the_launch_time_not_at_block_1s_timestamp():
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
    from gen_golden_chain import mine
    C.INITIAL_DIFFICULTY = 4
    C.MAX_FUTURE_DRIFT = 10 ** 9
    T0 = 1_700_000_000
    C.LAUNCH_TIMESTAMP = T0
    anchors = []
    for stamp in (T0 + 5, T0 + C.LAUNCH_WINDOW):          # block 1 stamped right at launch / at the very end of the window
        bc = Blockchain(testnet=True)
        w = Wallet("m")
        cand = bc.create_candidate(w.address)
        cand.timestamp = stamp
        cand.transactions[0].timestamp = stamp
        cand.difficulty = bc.required_difficulty(stamp)
        assert bc.submit_block(mine(cand))[0]
        anchors.append(bc.anchor_time)
    assert anchors == [T0, T0]                              # the miner of block 1 cannot move the schedule
    # a missed launch is an explicit error, not a silent difficulty discount for whoever mines block 1 first
    for late in (T0 + C.LAUNCH_WINDOW + 1, T0 + 604_800):
        bc = Blockchain(testnet=True)
        cand = bc.create_candidate(Wallet("m").address)
        cand.timestamp = late
        cand.transactions[0].timestamp = late
        cand.difficulty = bc.required_difficulty(late)
        ok, msg = bc.submit_block(mine(cand))
        assert not ok and "start was missed" in msg
    C.LAUNCH_TIMESTAMP = 0                                  # networks without a launch time keep the old anchor
    bc = Blockchain(testnet=True)
    cand = bc.create_candidate(Wallet("m").address)
    cand.timestamp = T0 + 77
    cand.transactions[0].timestamp = T0 + 77
    cand.difficulty = bc.required_difficulty(T0 + 77)
    assert bc.submit_block(mine(cand))[0] and bc.anchor_time == T0 + 77


def test_v28_2_wallet_files_record_their_kdf_and_old_files_still_open(tmp_path):
    import json
    w = Wallet("kdf")
    path = str(tmp_path / "w.json")
    w.save(path, "correct horse")
    data = json.load(open(path))
    assert data["version"] == 2 and data["kdf"] == {"name": "scrypt", "n": 65536, "r": 8, "p": 1}
    back = Wallet.load(path, "correct horse")
    assert back.address == w.address and back.seed_phrase == w.seed_phrase
    # a file written by an older release: no "kdf" field, n=2**14
    old = dict(data)
    old.pop("kdf"), old.pop("version")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    import base64
    def enc(text):
        salt, nonce = os.urandom(32), os.urandom(12)
        key = Scrypt(salt=salt, length=32, n=2 ** 14, r=8, p=1).derive(b"old pass")
        return base64.b64encode(salt + nonce + AESGCM(key).encrypt(nonce, text.encode(), None)).decode()
    old["enc_private_key"], old["enc_seed_phrase"] = enc(w.private_key_hex), enc(w.seed_phrase)
    opath = str(tmp_path / "old.json")
    json.dump(old, open(opath, "w"))
    assert Wallet.load(opath, "old pass").address == w.address
    # a hostile file cannot ask for gigabytes of memory
    for i, kp in enumerate(({"n": 2 ** 30, "r": 8, "p": 1}, {"n": 2 ** 20, "r": 8, "p": 1}, {"n": 2 ** 17, "r": 16, "p": 1},
                            {"n": 2 ** 16, "r": 8, "p": 4}, {"n": 2 ** 18, "r": 8, "p": 1})):
        evil = dict(data, kdf=dict(kp, name="scrypt"))
        epath = str(tmp_path / f"evil{i}.json")
        json.dump(evil, open(epath, "w"))
        with pytest.raises(ValueError):                               # more than 128 MiB or more than one lane
            Wallet.load(epath, "correct horse")
    assert Wallet._check_kdf({"name": "scrypt", "n": 2 ** 17, "r": 8, "p": 1})["n"] == 2 ** 17       # the limit itself is fine


def test_v28_3_consensus_parameters_are_part_of_the_handshake():
    from artcoin.core.consensus_params import canonical_text, consensus_params, params_hash
    from artcoin.network.p2p import P2PNetwork
    h = params_hash()
    assert len(h) == 16 and h == params_hash()
    assert "MAX_SIDE_BLOCKS" not in canonical_text(consensus_params())              # node-local policy is not consensus
    C.LAUNCH_TIMESTAMP += 1                                                          # another launch time = another consensus
    assert params_hash() != h
    C.LAUNCH_TIMESTAMP -= 1
    C.SHIELD_ACTIVATION_HEIGHT += 1
    assert params_hash() != h
    C.SHIELD_ACTIVATION_HEIGHT -= 1
    C.MAX_SIDE_BLOCKS += 1
    assert params_hash() == h
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    net = P2PNetwork("127.0.0.1", 0, chain_ref=[bc], testnet=True)
    sent = []

    class P:
        def send(self, cmd, data):
            sent.append((cmd, data))
        def force_close(self):
            pass
    net._drop = lambda peer: None
    assert bc.params_hash == params_hash()
    mine = {"chain_id": bc.chain_id, "params_hash": params_hash()}
    assert net._same_chain(P(), mine)
    assert not net._same_chain(P(), {"chain_id": bc.chain_id, "params_hash": "0" * 16})      # other parameters
    assert not net._same_chain(P(), {"chain_id": bc.chain_id})                                 # software that sends none
    assert sent and all(c == "reject" for c, _ in sent)


def test_v28_3_key_file_permissions_are_repaired_and_a_failed_backup_never_cuts_the_chain(tmp_path, monkeypatch):
    import sqlite3
    path, m = _db_chain(tmp_path)
    old_key = open(path + ".key", "rb").read()
    os.chmod(path + ".key", 0o644)
    bc = Blockchain.open_db(path, testnet=True)                     # an exposed key is replaced, never trusted again
    assert (os.stat(path + ".key").st_mode & 0o077) == 0
    assert open(path + ".key", "rb").read() != old_key
    # the backup cannot be written (disk full): the chain must not be cut
    real = sqlite3.Connection
    store = bc.store

    class Boom:
        def __init__(self, conn):
            self.conn = conn
        def __getattr__(self, name):
            return getattr(self.conn, name)
        def backup(self, *a, **k):
            raise sqlite3.OperationalError("database or disk is full")
    count = store.block_count()
    store.conn = Boom(store.conn)
    with pytest.raises(RuntimeError, match="cannot back up"):
        store.quarantine_from(3)
    store.conn = store.conn.conn
    assert store.block_count() == count
    # old .bad-* copies are pruned, but the LARGEST one (the complete chain) is never deleted
    for i in range(6):
        with open(f"{path}.bad-{1000 + i}", "wb") as f:
            f.write(b"x" * (5000 if i == 1 else 10 + i))            # copy #1 is the big, complete one
    store._prune_backups(keep=3)
    import glob
    assert sorted(glob.glob(path + ".bad-*")) == [f"{path}.bad-{1001}", f"{path}.bad-{1004}", f"{path}.bad-{1005}"]
    store.close()
