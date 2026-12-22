"""ArtCoin -- miner/standalone.py end-to-end compatibility test (Step 6).

this tool's own hashing algorithm was completely incompatible with
Block.compute_hash() (string concat vs JSON header) and it called REST
endpoints that never existed (/mine/candidate, /balance/<addr>) -- meaning
it could never successfully mine a block against a real node, at all, ever.
This test proves the fixed version actually works end-to-end against a
real Blockchain + REST API (via Flask's test client, standing in for the
real HTTP layer this script normally talks to).
"""
import sys, os, json, importlib.util
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest


def _load_standalone():
    """Import miner/standalone.py as a standalone module
    (this file must work exactly in an environment with no package, so it
    loads directly by path)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "artcoin", "miner", "standalone.py")
    spec = importlib.util.spec_from_file_location("standalone_miner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _ResponseAdapter:
    """Make a Flask TestResponse behave like requests.Response with a `.json()` callable."""
    def __init__(self, resp):
        self._resp = resp
    def json(self):
        return self._resp.get_json()
    def __getattr__(self, name):
        return getattr(self._resp, name)


class _FlaskTestClientAsRequests:
    """Small adapter that replaces standalone.py's `hr.get/hr.post`
    (requests library) calls with Flask's test_client()."""
    def __init__(self, client):
        self.client = client
    def get(self, url, params=None, timeout=None):
        path = url.split("://")[-1].split("/", 1)[-1]
        return _ResponseAdapter(self.client.get("/" + path, query_string=params))
    def post(self, url, json=None, timeout=None):
        path = url.split("://")[-1].split("/", 1)[-1]
        return _ResponseAdapter(self.client.post("/" + path, json=json))


def test_standalone_miner_end_to_end_against_real_node():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    server_w = Wallet("server_side")
    m = ArtMiner(server_w.address, verbose=False)
    app, _ = _build_rest([bc], set(), server_w, m, {"active": False}, testnet=True)
    app.config["TESTING"] = True
    client = app.test_client()

    standalone = _load_standalone()
    standalone.hr = _FlaskTestClientAsRequests(client)   # requests -> test client

    miner_w = Wallet("standalone_miner")

    cand_resp = standalone.get_candidate("http://node", miner_w.address)
    assert "previous_hash" in cand_resp, cand_resp

    result = standalone.mine_block_local(cand_resp, bc.difficulty, max_nonce=2_000_000)
    assert result is not None, "standalone miner blok oldsonguigui (difficulty hetsen huitsan uu?)"

    submit_resp = standalone.submit_block("http://node", result)
    assert submit_resp.get("ok") is True, submit_resp

    assert bc.height == 1
    assert bc.chain[-1].miner == miner_w.address
    assert bc.get_balance(miner_w.address) > 0


def test_standalone_poaw_matches_core_poaw_exactly():
    """
    regression: standalone.py's hash_to_grid/aesthetic_score must
    EXACTLY MATCH core/poaw.py -- it used to be completely different (a
    128-char wraparound grid, Shannon entropy, different weights), so
    local scoring had no relation to the real node at all.
    """
    from artcoin.core.poaw import hash_to_grid as core_grid, aesthetic_score as core_score
    standalone = _load_standalone()
    import hashlib as hl
    for seed in [b"a", b"block-hash-test", b"12345"]:
        h = hl.sha256(seed).hexdigest()
        assert standalone.hash_to_grid(h) == core_grid(h)
        core_s = core_score(h)
        sa_s   = standalone.aesthetic_score(h)
        for key in ("symmetry", "entropy", "balance", "harmony", "total"):
            assert core_s[key] == sa_s[key], f"{key} mismatch for {h[:8]}"


def test_standalone_meets_difficulty_matches_core():
    from artcoin.core.poaw import meets_difficulty as core_meets
    standalone = _load_standalone()
    import hashlib as hl
    for seed in range(20):
        h = hl.sha256(str(seed).encode()).hexdigest()
        for diff in (0, 1, 2, 3, 4, 8, 12):
            assert standalone.meets_difficulty(h, diff) == core_meets(h, diff), \
                f"diff={diff} h={h[:8]} mismatch"


def test_standalone_generated_address_matches_core_derive_address():
    """
    regression: pub_to_address() must exactly match
    core/security.py's derive_address() -- otherwise a wallet created by
    this tool could never send a signed tx.
    """
    from artcoin.core.security import derive_address
    standalone = _load_standalone()
    w = standalone.generate_wallet("test")
    assert w["address"] == derive_address(w["public_key"])
    assert w["address"].startswith("ART1")
    assert len(w["address"]) == 76


def test_standalone_wallet_can_send_a_real_signed_transaction():
    """The final guarantee: beyond the address being correct, verify it can
    actually send a tx that passes validate_tx()."""
    standalone = _load_standalone()
    from artcoin.wallet.wallet import Wallet as CoreWallet

    sa_wallet = standalone.generate_wallet("sender")
    # Restore a core Wallet from standalone's private key to do real sign/verify
    core_w = CoreWallet.from_private_key("restored", sa_wallet["private_key"], sa_wallet["public_key"][128:])
    assert core_w.address == sa_wallet["address"]

    bc = Blockchain(testnet=True)
    recipient = Wallet("recipient")
    tx = core_w.create_tx(bc, recipient.address, 1.0, fee=0.001)
    ok, msg = bc.validate_tx(tx)
    # The balance might be insufficient, but the ADDRESS-BINDING check
    # (public key <-> sender) must pass -- this used to fail here.
    assert "does not match" not in msg


# -- the miner's wallet is the SAME wallet as cli.py / the web wallet --------------------

def test_miner_wallet_seed_phrase_restores_in_the_project_wallet():
    from artcoin.core.security import is_valid_address
    sa = _load_standalone()
    for _ in range(25):
        w = sa.generate_wallet("m")
        assert is_valid_address(w["address"])
        assert Wallet.from_seed_phrase("x", w["seed_phrase"]).address == w["address"]      # cli.py / web wallet
        assert Wallet.from_private_key("x", w["private_key"], w["public_key"][128:]).address == w["address"]
        assert sa.restore_wallet(w["seed_phrase"])["address"] == w["address"]               # --restore round trip


def test_miner_wallet_file_loads_in_the_project_wallet_and_signs_valid_transactions(tmp_path):
    sa = _load_standalone()
    RegtestConfig.apply()
    w = sa.generate_wallet("m")
    path = str(tmp_path / "miner_wallet.json")
    sa.save_wallet(w, path)
    core = Wallet.load(path)                                    # what a node does with testnet_data/miner_wallet.json
    assert core.address == w["address"] and core.seed_phrase == w["seed_phrase"]
    bc = Blockchain(testnet=True)
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, core.address))[0]
    tx = core.create_tx(bc, Wallet("other").address, 1.0)
    assert bc.add_transaction(tx)[0]


def test_phrases_from_old_miner_versions_still_restore_with_legacy_flag():
    sa = _load_standalone()
    from mnemonic import Mnemonic
    import hashlib
    mn = Mnemonic("english")
    phrase = mn.generate(128)                                   # an OLD wallet: key = BIP39 PBKDF2 seed
    old_seed = mn.to_seed(phrase)[:32]
    from ecdsa import SigningKey, SECP256k1
    old_pub = SigningKey.from_string(old_seed, curve=SECP256k1).get_verifying_key().to_string().hex()
    old_pub += sa.rescue_commitment(bytes(mn.to_entropy(phrase))).hex()          # the spend key: + the phrase's rescue commitment
    assert sa.restore_wallet(phrase, legacy=True)["address"] == sa.pub_to_address(old_pub)
    assert Wallet.from_seed_phrase("x", phrase, scheme="v2").address == sa.restore_wallet(phrase, scheme="v2")["address"]
    assert sa.restore_wallet(phrase)["address"] != sa.pub_to_address(old_pub)    # the new default is the project's scheme


def test_reward_is_shown_in_ART_not_artoshi(capsys):
    sa = _load_standalone()
    import inspect
    src = inspect.getsource(sa.standalone_mine)
    assert 'stats["miner_reward"] / ARTOSHI' in src


# -- speed + correctness of the PoW search ------------------------------------------------

def _cand(index=7, nonce_free=True, bits=10):
    from artcoin.core.difficulty import compact_from_bits
    return {"index": index, "previous_hash": "ab" * 32, "merkle_root": "cd" * 32, "timestamp": 1_792_000_000,
            "miner": Wallet("m").address, "difficulty": compact_from_bits(bits), "transactions": []}


def test_fast_header_hash_equals_the_consensus_block_hash():
    import random
    from artcoin.core.models import Block
    sa = _load_standalone()
    rnd = random.Random(3)
    for _ in range(300):
        c = _cand(index=rnd.randrange(1, 10**7), bits=rnd.choice([0, 5, 20, 26]))
        c["timestamp"] = rnd.randrange(1_700_000_000, 1_900_000_000)
        prefix, suffix, ts = sa.header_parts(c, c["difficulty"])
        n = rnd.choice([0, 1, 9, 10, 99, 12345, rnd.randrange(10**9)])
        blk = Block(index=c["index"], transactions=[], previous_hash=c["previous_hash"],
                    merkle_root=c["merkle_root"], timestamp=ts, nonce=n, miner=c["miner"],
                    difficulty=c["difficulty"])
        assert sa._sample_hash(prefix, suffix, n) == blk.compute_hash()


def test_search_matches_brute_force_with_the_node_pow_rule():
    from artcoin.core.models import Block
    from artcoin.core.poaw import meets_difficulty
    sa = _load_standalone()
    for bits in (4, 8, 11):
        c = _cand(bits=bits)
        prefix, suffix, ts = sa.header_parts(c, c["difficulty"])
        got = sa.search_range(prefix, suffix, sa.target_of(c["difficulty"]), 0, 200_000)
        b = Block(index=c["index"], transactions=[], previous_hash=c["previous_hash"],
                  merkle_root=c["merkle_root"], timestamp=ts, nonce=0, miner=c["miner"], difficulty=c["difficulty"])
        want = None
        for n in range(200_000):
            b.nonce = n
            h = b.compute_hash()
            if meets_difficulty(h, c["difficulty"]):
                want = (n, h); break
        assert got == want


def test_strided_workers_together_find_the_same_first_nonce():
    sa = _load_standalone()
    c = _cand(bits=9)
    prefix, suffix, _ = sa.header_parts(c, c["difficulty"])
    t = sa.target_of(c["difficulty"])
    single = sa.search_range(prefix, suffix, t, 0, 100_000)
    parts = [sa.search_range(prefix, suffix, t, k, 100_000, 3) for k in range(3)]
    assert min(p for p in parts if p)[0] == single[0]


def test_hot_loop_does_not_score_every_nonce(monkeypatch):
    sa = _load_standalone()
    calls = []
    real = sa.aesthetic_score
    monkeypatch.setattr(sa, "aesthetic_score", lambda h: (calls.append(1), real(h))[1])
    c = _cand(bits=60)                                  # unreachable: the whole nonce range is searched
    assert sa.mine_block_local(c, c["difficulty"], max_nonce=200_000) is None
    assert len(calls) <= 200_000 // sa.CHUNK + 1       # one cosmetic score per chunk (it used to be 200,000)


def test_miner_is_many_times_faster_than_the_old_per_nonce_scoring():
    import time
    sa = _load_standalone()
    c = _cand(bits=60)
    prefix, suffix, _ = sa.header_parts(c, c["difficulty"])
    t0 = time.time(); sa.search_range(prefix, suffix, sa.target_of(c["difficulty"]), 0, 60_000)
    fast = 60_000 / (time.time() - t0)
    t0 = time.time()
    for n in range(3000):                                   # what the old loop did for every nonce
        h = sa._sample_hash(prefix, suffix, n); sa.aesthetic_score(h)
    old = 3000 / (time.time() - t0)
    assert fast > 8 * old, (fast, old)


def test_mined_block_is_accepted_by_a_node_with_real_pow(monkeypatch):
    import time
    from artcoin.core import constants as Cn
    from artcoin.core.models import Block
    sa = _load_standalone()
    RegtestConfig.apply()
    monkeypatch.setattr(Cn, "INITIAL_DIFFICULTY", 10)        # real proof-of-work, ~1000 hashes per block
    bc = Blockchain(testnet=True)
    w = Wallet("ext")
    time.sleep(1.1)                                           # block timestamps must move on from genesis
    cand = json.loads(json.dumps(bc.create_candidate(w.address).to_dict()))
    res = sa.mine_block_local(cand, cand["difficulty"])
    assert res is not None
    ok, msg = bc.submit_block(Block.from_dict(json.loads(json.dumps(res))))
    assert ok, msg
    assert bc.height == 1 and bc.get_balance(w.address) > 0


def test_multiprocess_miner_finds_a_valid_block():
    from artcoin.core.models import Block
    from artcoin.core.poaw import meets_difficulty
    sa = _load_standalone()
    c = _cand(bits=12)
    res = sa.mine_block_local(c, c["difficulty"], workers=2)
    assert res and meets_difficulty(res["hash"], c["difficulty"])
    blk = Block(index=c["index"], transactions=[], previous_hash=c["previous_hash"], merkle_root=c["merkle_root"],
                timestamp=res["timestamp"], nonce=res["nonce"], miner=c["miner"], difficulty=c["difficulty"])
    assert blk.compute_hash() == res["hash"]


def test_stale_candidate_is_abandoned_when_the_node_tip_moves(monkeypatch):
    import time
    sa = _load_standalone()
    monkeypatch.setattr(sa, "PROGRESS_SECS", 0.0)
    c = _cand(bits=60)                                       # would otherwise grind through all 5M nonces
    t0 = time.time()
    assert sa.mine_block_local(c, c["difficulty"], stale_check=lambda: True) is None
    assert time.time() - t0 < 3


# -- --address: mining with no key on the machine ---------------------------------------------------
def test_address_check_matches_the_node_rule():
    from artcoin.core.security import is_valid_address
    sa = _load_standalone()
    for i in range(20):
        a = Wallet(f"addr{i}").address
        assert sa.valid_address(a) and is_valid_address(a)
        bad = a[:-1] + ("0" if a[-1] != "0" else "1")                 # one wrong checksum digit
        assert not sa.valid_address(bad) and not is_valid_address(bad)
    for junk in ("", "ART1", "art1" + a[4:], a.upper(), a + "0", None):
        assert not sa.valid_address(junk)


def _run_main(sa, monkeypatch, tmp_path, *argv):
    """main() with the given arguments; returns the wallet it would mine to (mining itself is stubbed)."""
    seen = {}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["miner.py", *argv])
    monkeypatch.setattr(sa, "standalone_mine", lambda node, wallet, **k: seen.setdefault("wallet", wallet))
    monkeypatch.setattr(sa, "REQUESTS_OK", False)
    sa.main()
    return seen.get("wallet")


def test_address_mines_to_that_address_and_writes_no_file(monkeypatch, tmp_path, capsys):
    sa = _load_standalone()
    a = Wallet("payout").address
    w = _run_main(sa, monkeypatch, tmp_path, "--address", a, "--node", "http://127.0.0.1:1")
    assert w == {"address": a}
    assert list(tmp_path.iterdir()) == []                              # nothing written: no key, no seed phrase
    assert "no key on this machine" in capsys.readouterr().out
    assert _run_main(sa, monkeypatch, tmp_path, "--payout", a) == {"address": a}   # same option, node CLI's name


def test_address_refuses_a_bad_address_and_mixing_with_a_wallet(monkeypatch, tmp_path):
    import pytest
    sa = _load_standalone()
    a = Wallet("payout2").address
    with pytest.raises(SystemExit):
        _run_main(sa, monkeypatch, tmp_path, "--address", a[:-1] + ("0" if a[-1] != "0" else "1"))
    for extra in (["--wallet", "w.json"], ["--new"], ["--restore"]):
        with pytest.raises(SystemExit):
            _run_main(sa, monkeypatch, tmp_path, "--address", a, *extra)
    assert list(tmp_path.iterdir()) == []


def test_address_works_with_a_pool(monkeypatch, tmp_path):
    sa = _load_standalone()
    a = Wallet("payout3").address
    calls = []

    def fake_pool(host, port, address, rig, workers):
        calls.append((host, port, address))
        raise SystemExit(0)                                             # stop the reconnect loop
    monkeypatch.setattr(sa, "pool_mine", fake_pool)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["miner.py", "--address", a, "--pool", "pool.example:3333"])
    import pytest
    with pytest.raises(SystemExit):
        sa.main()
    assert calls == [("pool.example", 3333, a)]
