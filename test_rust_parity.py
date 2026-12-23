"""Differential tests: the Rust core (artcoin_core) must agree with the Python reference
on every input. Skipped when the extension is not installed:

    cd artcoin-rs/py && maturin develop --release       # or: pip install the built wheel
"""
import copy
import time
import hashlib
import json
import os
import random
import time
from types import SimpleNamespace

import pytest
from hypothesis import given, settings, strategies as st

rc = pytest.importorskip("artcoin_core")

from artcoin.core import constants as C
from artcoin.core import difficulty as D
from artcoin.core import poaw as P
from artcoin.core import security as S
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, Transaction, merkle_root, FEE_TYPES
from artcoin.core.fixed import to_sat, from_sat
from artcoin.core.state_hash import state_view
from artcoin.core.utxo import UTXOSet
from artcoin.validator.registry import ValidatorInfo, ValidatorRegistry

SETTINGS = settings(max_examples=250, deadline=None)
HEX = "0123456789abcdef"
ROOT = os.path.dirname(os.path.abspath(__file__))


def tx_tuple(t: Transaction):
    return (t.sender, t.recipient, t.amount, t.fee, t.nonce, t.timestamp,
            t.tx_type, t.memo, t.signature, t.public_key, t.chain_id)


def block_tuple(b: Block):
    return (b.index, b.previous_hash, b.timestamp, b.nonce, b.miner, b.difficulty,
            b.merkle_root, b.hash, [tx_tuple(t) for t in b.transactions])


# lone surrogates cannot be hashed (Transaction.text_problem rejects them first)
text = st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40)


# ---------------------------------------------------------------- crypto
@SETTINGS
@given(st.binary(max_size=300))
def test_sha256(data):
    assert rc.sha256_hex(data) == hashlib.sha256(data).hexdigest()


@SETTINGS
@given(st.text(alphabet="0123456789abcdefABCDEFxg \t\n\r\x0b\x0c\u00e9\u0661", max_size=24))
def test_fromhex_matches_cpython(s):
    try:
        want = bytes.fromhex(s)
    except ValueError:
        want = None
    got = rc.py_fromhex(s)
    assert (None if got is None else bytes(got)) == want


@SETTINGS
@given(st.binary(min_size=96, max_size=96), st.booleans())
def test_derive_address(pk, spaced):
    h = pk.hex()
    if spaced:
        h = " ".join(h[i:i + 2] for i in range(0, len(h), 2))
    assert rc.derive_address(h) == S.derive_address(h)


def test_derive_address_rejects_what_python_rejects():
    for bad in ("zz", "abc", "a bcd", "11" * 64, "11" * 95, "11" * 97):      # not hex, or not a 96-byte spend key
        with pytest.raises(ValueError):
            S.derive_address(bad)
        assert rc.derive_address(bad) is None


@SETTINGS
@given(st.binary(min_size=96, max_size=96), st.integers(0, 75), st.sampled_from(HEX + "XG"))
def test_is_valid_address(pk, pos, ch):
    a = S.derive_address(pk.hex())
    assert rc.is_valid_address(a) is S.is_valid_address(a) is True
    mutated = a[:pos] + ch + a[pos + 1:]
    assert rc.is_valid_address(mutated) == S.is_valid_address(mutated)
    for variant in (a.upper(), a[:-1], a + "0", ""):
        assert rc.is_valid_address(variant) == S.is_valid_address(variant)


def _der(r, s):
    def enc(x):
        b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
        if b[0] & 0x80:
            b = b"\x00" + b
        return b"\x02" + bytes([len(b)]) + b
    body = enc(r) + enc(s)
    return b"\x30" + bytes([len(body)]) + body


def _parse_der(d):
    rl = d[3]
    r = int.from_bytes(d[4:4 + rl], "big")
    i = 4 + rl
    sl = d[i + 1]
    return r, int.from_bytes(d[i + 2:i + 2 + sl], "big")


N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


def _cmp_sig(pub_hex, sig_hex, msg):
    assert rc.verify_signature(pub_hex, sig_hex, msg) == S.verify_signature(pub_hex, sig_hex, msg), \
        (pub_hex[:16], sig_hex[:16], msg)


def test_signatures_agree_valid_and_mutated():
    from coincurve import PrivateKey
    rnd = random.Random(7)
    for _ in range(60):
        sk = PrivateKey(rnd.randbytes(32))
        pub = sk.public_key.format(compressed=False)[1:].hex()
        msg = hashlib.sha256(rnd.randbytes(8)).hexdigest()      # tx-hash-like text
        der = sk.sign(msg.encode())                              # coincurve hashes with sha256
        _cmp_sig(pub, der.hex(), msg)
        assert rc.verify_signature(pub, der.hex(), msg) == (True, "ok")
        r, s = _parse_der(der)
        _cmp_sig(pub, _der(r, N - s).hex(), msg)                 # high-S DER
        raw_low = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        raw_high = r.to_bytes(32, "big") + (N - s).to_bytes(32, "big")
        _cmp_sig(pub, raw_low.hex(), msg)                        # raw r||s, low-S
        _cmp_sig(pub, raw_high.hex(), msg)                       # raw high-S -> BIP-62 error
        _cmp_sig(pub, der.hex(), msg + "x")                      # wrong message
        other = PrivateKey(rnd.randbytes(32)).public_key.format(compressed=False)[1:].hex()
        _cmp_sig(other, der.hex(), msg)                          # wrong key
        # with whitespace between bytes (CPython accepts it)
        _cmp_sig(" ".join(pub[i:i + 2] for i in range(0, 128, 2)), der.hex(), msg)
        # truncated / flipped / garbage
        _cmp_sig(pub, der.hex()[:-2], msg)
        flipped = bytearray(der)
        flipped[rnd.randrange(len(flipped))] ^= 0x01
        _cmp_sig(pub, bytes(flipped).hex(), msg)
        _cmp_sig(pub, "", msg)
        _cmp_sig(pub[:-2], der.hex(), msg)
        _cmp_sig("zz", der.hex(), msg)
        _cmp_sig(pub, "30" * 30, msg)
        _cmp_sig("00" * 64, der.hex(), msg)                      # not on the curve
        _cmp_sig(pub, ("00" * 32) + ("00" * 32), msg)            # r = s = 0


def test_high_s_der_is_rejected_by_the_installed_coincurve():
    """Consensus fact pinned: a high-S DER signature is NOT valid. Older coincurve versions
    normalised it and would accept it; if this ever fails, pin coincurve."""
    from coincurve import PrivateKey
    sk = PrivateKey(b"\x01" * 32)
    pub = sk.public_key.format(compressed=False)[1:].hex()
    msg = "ab" * 32
    r, s = _parse_der(sk.sign(msg.encode()))
    ok, _ = S.verify_signature(pub, _der(r, N - s).hex(), msg)
    assert ok is False


# ---------------------------------------------------------------- models
tx_fields = dict(
    sender=text, recipient=text, amount=st.integers(0, 2**60), fee=st.integers(0, 2**60),
    nonce=st.integers(0, 2**60), timestamp=st.integers(0, 2**60), tx_type=text, memo=text,
    chain_id=text)


@SETTINGS
@given(**tx_fields)
def test_tx_hash_and_payload(sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id):
    t = Transaction(sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id=chain_id)
    assert t.text_problem() is None
    args = (sender, recipient, amount, fee, nonce, timestamp, tx_type, memo, chain_id)
    assert rc.tx_signing_payload(*args) == t.signing_payload().decode("utf-8")
    assert rc.tx_hash(*args) == t.tx_hash()


@SETTINGS
@given(text, st.text(alphabet=HEX + "\u00e9", max_size=140), st.text(alphabet=HEX + "\u00e9", max_size=140))
def test_tx_size(memo, sig, pk):
    t = Transaction("a", "b", 1, 1, 1, 1, memo=memo, signature=sig, public_key=pk)
    assert rc.tx_size_bytes(memo, sig, pk) == t.size_bytes()


def test_tx_hash_vectors_from_the_spec():
    for v in json.load(open(os.path.join(ROOT, "docs", "tx_hash_vectors.json")))["vectors"]:
        t = v["tx"]
        args = (t["sender"], t["recipient"], t["amount"], t["fee"], t["nonce"], t["timestamp"],
                t["tx_type"], t["memo"], t["chain_id"])
        assert rc.tx_signing_payload(*args) == v["payload"]
        assert rc.tx_hash(*args) == v["hash"]


@SETTINGS
@given(st.integers(0, 2**40), text, st.text(alphabet=HEX, max_size=64), st.integers(0, 2**40),
       st.integers(0, 2**40), text, st.integers(0, 2**40))
def test_block_hash(index, prev, mroot, ts, nonce, miner, diff):
    b = Block(index, [], prev, ts, nonce, miner, diff, mroot)
    assert rc.block_hash(index, prev, mroot, ts, nonce, miner, diff) == b.compute_hash()


@SETTINGS
@given(st.lists(st.text(alphabet=HEX, min_size=64, max_size=64), max_size=40))
def test_merkle(hashes):
    assert rc.merkle_root(hashes) == merkle_root(hashes)


# ------------------------------------------------------------------ poaw
def test_poaw_vectors_and_random_hashes():
    vec = json.load(open(os.path.join(ROOT, "docs", "poaw_vectors.json")))
    for h, *want in vec["hash_cases"]:
        assert list(rc.aesthetic_score_q(h)) == want
    for total, era, rarity, boost in vec["rarity_boundary_cases"]:
        assert rc.nft_rarity_q(total, era) == (rarity, boost)
    rnd = random.Random(99)
    for _ in range(500):
        h = "".join(rnd.choice(HEX) for _ in range(64))
        s = P.aesthetic_score_q(h)
        assert list(rc.aesthetic_score_q(h)) == list(s)


@SETTINGS
@given(st.integers(0, 10_000), st.integers(0, 40))
def test_rarity(total, era):
    assert rc.nft_rarity_q(total, era) == tuple(P.nft_rarity_q(total, era))


# ------------------------------------------------------------ difficulty
@SETTINGS
@given(st.integers(1, 2**256 - 1))
def test_compact_roundtrip(target):
    c = D.target_to_compact(target)
    assert rc.target_to_compact(target) == c
    assert rc.compact_to_target(c) == D.compact_to_target(c)


@SETTINGS
@given(st.integers(0, 2**32 - 1))
def test_compact_to_target_any_u32(c):
    assert rc.compact_to_target(c) == D.compact_to_target(c)
    assert rc.block_work(c) == D.block_work(c)


@SETTINGS
@given(st.integers(1, 2**255), st.integers(-(2**24), 2**24))
def test_scale_target(target, exp):
    mx = D.max_target()
    assert rc.scale_target(target, exp, mx) == D.scale_target(target, exp, mx)


@pytest.mark.parametrize("bits", range(1, 64))
def test_bits_to_target(bits):
    assert rc.bits_to_target(bits) == D.bits_to_target(bits)


@SETTINGS
@given(st.integers(1, 40), st.integers(0, 10**9), st.integers(1, 10**6), st.integers(0, 10**9))
def test_asert(bits, anchor_time, prev_height, prev_time):
    anchor = D.bits_to_target(bits)
    want = D.asert_target(anchor, anchor_time, prev_height, prev_time)
    got = rc.asert_target(anchor, anchor_time, prev_height, prev_time,
                          int(C.BLOCK_TIME), int(C.ASERT_HALFLIFE), int(C.MIN_DIFFICULTY_BITS))
    assert got == want


@SETTINGS
@given(st.integers(1, 40), st.integers(-10**6, 10**7))
def test_stall(bits, gap):
    base = D.bits_to_target(bits)
    want = D.stall_eased_target(base, gap)
    got = rc.stall_eased_target(base, gap, int(C.STALL_THRESHOLD), int(C.STALL_STEP),
                                int(C.MIN_DIFFICULTY_BITS))
    assert got == want


@SETTINGS
@given(st.text(alphabet=HEX, min_size=64, max_size=64), st.integers(-5, 2**32 - 1))
def test_meets_difficulty(h, diff):
    assert rc.meets_difficulty(h, diff) == P.meets_difficulty(h, diff)


@SETTINGS
@given(st.integers(0, 10**10), st.integers(0, 10**10), st.lists(st.integers(0, 10**10), max_size=11),
       st.integers(0, 10**10))
def test_timestamp_rules(block_ts, prev_ts, last, now):
    drift = int(C.MAX_FUTURE_DRIFT)
    real = time.time
    S.time.time = lambda: float(now)
    try:
        want_ok, want_msg = S.validate_timestamp(block_ts, prev_ts, last)
    finally:
        S.time.time = real
    got_ok, got_msg = rc.validate_timestamp(block_ts, prev_ts, last, now, drift)
    assert got_ok == want_ok
    if not want_ok:
        key = {"TooFarInFuture": "future", "WentBackwards": "backwards", "MedianTimePast": "MTP"}[got_msg]
        assert key in want_msg


# --------------------------------------------------------------- rewards
@SETTINGS
@given(st.integers(0, 210_000 * 70))
def test_block_reward_and_nft_schedule(idx):
    bc = Blockchain()
    assert rc.block_reward(idx, int(C.BLOCK_REWARD), int(C.HALVING_INTERVAL)) == bc.block_reward(idx)
    era = bc.era(idx)
    assert rc.nft_should_mint(idx, era, int(C.HALVING_INTERVAL)) == bc._nft_should_mint(idx, era)
    assert rc.validator_pool_amount(idx, int(C.BLOCK_REWARD), int(C.HALVING_INTERVAL), 5000) == \
        bc.validator_pool_amount(idx)


# -------------------------------------------------------------- registry
def _mk_registry(vals, dels, rewards0):
    reg = ValidatorRegistry()
    for a, (stake, boost, ema, rep_pm, comm_bps, earned) in vals.items():
        reg.validators[a] = ValidatorInfo(
            address=a, stake=from_sat(stake), nft_boost=boost, ema_bond=from_sat(ema),
            reputation=rep_pm / 1000, commission=comm_bps / 10_000, total_earned=from_sat(earned))
    for v, d in dels.items():
        for s, amt in d.items():
            reg.staker_balances[v][s] = from_sat(amt)
    for s, amt in rewards0.items():
        reg.staker_rewards[s] = from_sat(amt)
    return reg


val_tuple = st.tuples(st.integers(1, 10**13), st.integers(0, 500), st.integers(0, 10**13),
                      st.integers(0, 100_000), st.integers(0, 5_000), st.integers(0, 10**12))


@SETTINGS
@given(st.dictionaries(st.text(alphabet=HEX, min_size=1, max_size=6), val_tuple, min_size=1, max_size=6),
       st.integers(0, 10**13), st.data())
def test_validator_weight_and_pay_int(vals, pool, data):
    # delegations: each validator may have external stakers whose total is <= its stake
    dels = {}
    for a, (stake, *_rest) in vals.items():
        n = data.draw(st.integers(0, 3))
        cuts = [data.draw(st.integers(0, stake // 4)) for _ in range(n)]
        if sum(cuts) <= stake and n:
            dels[a] = {f"s{i}": c for i, c in enumerate(cuts) if c > 0}
    rewards0 = {"s0": data.draw(st.integers(0, 10**9))}
    only = data.draw(st.one_of(st.none(), st.lists(st.sampled_from(sorted(vals)), unique=True)))

    reg = _mk_registry(vals, dels, rewards0)
    weights = {a: v.weight_int() for a, v in reg.validators.items()}
    for a, (_s, boost, ema, rep, _c, _e) in vals.items():
        assert rc.validator_weight(boost, ema, rep) == weights[a]
    total_w = sum(weights.values()) or 1
    want_paid = reg._pay_int(pool, weights, total_w, None if only is None else set(only))

    got_paid, got_vals, got_rewards = rc.pay_int(pool, weights, total_w, vals, dels, rewards0, only)
    assert got_paid == want_paid
    for a, v in reg.validators.items():
        assert got_vals[a][5] == to_sat(v.total_earned)
    want_rewards = {s: to_sat(x) for s, x in reg.staker_rewards.items() if to_sat(x)}
    assert {s: x for s, x in got_rewards.items() if x} == want_rewards


@SETTINGS
@given(st.lists(st.integers(1, 10**13), min_size=1, max_size=12), st.data())
def test_stake_room(stakes, data):
    i = data.draw(st.integers(0, len(stakes) - 1))
    reg = ValidatorRegistry()
    for j, s in enumerate(stakes):
        reg.validators[f"v{j}"] = ValidatorInfo(address=f"v{j}", stake=from_sat(s))
    want = reg._stake_room_sat(f"v{i}")
    got = rc.stake_room(stakes, stakes[i], int(round(C.STAKE_CAP_PCT * 10_000)),
                        int(C.STAKE_CAP_MIN_VALIDATORS))
    assert got == want


@SETTINGS
@given(st.integers(0, 10**13), st.integers(0, 10**13), st.integers(0, 10_000))
def test_yuma_ema(ema, stake, score_q):
    reg = ValidatorRegistry()
    reg.validators["v"] = ValidatorInfo(address="v", stake=from_sat(stake), ema_bond=from_sat(ema),
                                        registered_at=0)
    reg.yuma_check("h", score_q / 10_000, 10**6)
    assert rc.yuma_ema(ema, stake, score_q) == to_sat(reg.validators["v"].ema_bond)


@SETTINGS
@given(st.integers(0, 10**6))
def test_epoch_need(heights):
    bps = int(round(C.UPTIME_THRESHOLD * 10_000))
    assert rc.epoch_attest_needed(heights, bps) == -(-heights * bps // 10_000)


# ------------------------------------------------------------------ utxo
@settings(max_examples=120, deadline=None)
@given(st.data())
def test_utxo_random_blocks_match(data):
    owners = ["alice", "bob", "carol", "ART1" + "0" * 72]
    py, rs = UTXOSet(), rc.UtxoSet()
    nonce = 0
    for height in range(1, data.draw(st.integers(1, 12))):
        txs = [Transaction("0" * 64, data.draw(st.sampled_from(owners)), data.draw(st.integers(0, 10**9)),
                           0, height, height, tx_type="coinbase")]
        for _ in range(data.draw(st.integers(0, 6))):
            nonce += 1
            txs.append(Transaction(data.draw(st.sampled_from(owners)), data.draw(st.sampled_from(owners + ["0" * 64])),
                                   data.draw(st.integers(0, 10**9)), data.draw(st.integers(0, 10**6)),
                                   nonce, nonce, tx_type=data.draw(st.sampled_from(["transfer", "stake", "claim"]))))
        py.process_block(SimpleNamespace(index=height, transactions=txs))
        rs.process_block(height, [tx_tuple(t) for t in txs])
        assert rs.unspent_sorted() == [tuple(r) for r in sorted(
            [u.tx_hash, u.out_idx, u.owner, u.amount, u.block_idx] for u in py._utxos.values() if not u.spent)]
        assert rs.total_supply() == py.total_supply()
        for o in owners:
            assert rs.balance(o) == py.get_balance(o)


# ------------------------------------------------------- real chain replay
def _mine(bc, miner_addr, gap=None):
    cand = bc.create_candidate(miner_addr)
    if gap is not None:
        cand.timestamp = bc.last_block.timestamp + gap
        cand.difficulty = bc.required_difficulty(cand.timestamp)
    for n in range(5_000_000):
        cand.nonce = n
        h = cand.compute_hash()
        if P.meets_difficulty(h, cand.difficulty):
            cand.hash = h
            return cand
    raise AssertionError("no nonce found")


def _checker(bc):
    g = bc.chain[0]
    return rc.HeaderChecker(int(C.BLOCK_TIME), int(C.ASERT_HALFLIFE), int(C.STALL_THRESHOLD),
                            int(C.STALL_STEP), int(C.MIN_DIFFICULTY_BITS), int(C.MAX_FUTURE_DRIFT),
                            bc.anchor_target, g.timestamp, g.hash, bc.difficulty, int(C.LAUNCH_TIMESTAMP))


def test_pow_chain_replays_through_rust_headers_utxo_and_difficulty():
    from artcoin.wallet.wallet import Wallet
    C.MAX_FUTURE_DRIFT = 10**9                      # let the test jump forward in time
    C.LAUNCH_TIMESTAMP = 0                          # block 1 carries a synthetic timestamp
    rnd = random.Random(5)
    bc = Blockchain()
    w, other = Wallet("rs-a"), Wallet("rs-b")
    hc, ut = _checker(bc), rc.UtxoSet()
    gaps = [30, 30, 9000, 60, 20000, 1, 5, 7300, 100, 2, 40, 600, 3000, 90]
    for i, gap in enumerate(gaps):
        if i == 4:                                   # a real signed transfer in a block
            ok, msg = bc.add_transaction(w.create_tx(bc, other.address, 1.5, fee=0.001))
            assert ok, msg
        b = _mine(bc, w.address, gap)
        expected = bc.miner_base_reward(b.index)
        assert hc.required_difficulty(b.timestamp) == bc.required_difficulty(b.timestamp)
        assert hc.check(block_tuple(b), expected, b.timestamp) is None, (i, gap)
        ok, msg = bc.submit_block(b)
        assert ok, msg
        hc.accept(b.index, b.timestamp, b.hash)
        assert hc.difficulty() == bc.difficulty, i                      # ASERT agrees
        ut.process_block(b.index, [tx_tuple(t) for t in b.transactions])
        assert [list(x) for x in ut.unspent_in_order()] == state_view(bc)["utxo"], i
        # signatures of every user transaction verify identically
        for t in b.transactions:
            if t.signature:
                assert rc.verify_signature(t.public_key, t.signature, t.tx_hash()) == (True, "ok")
                assert rc.derive_address(t.public_key) == t.sender
    assert hc.anchor_time() == bc.anchor_time


def test_rust_rejects_what_python_rejects():
    from artcoin.wallet.wallet import Wallet
    C.MAX_FUTURE_DRIFT = 10**9
    C.LAUNCH_TIMESTAMP = 0
    bc = Blockchain()
    w = Wallet("rs-rej")
    for gap in (30, 30, 30):
        b = _mine(bc, w.address, gap)
        assert bc.submit_block(b)[0]
    hc = _checker(bc)
    # bring the checker to the same tip by replaying
    hc = _checker(Blockchain())
    replay = Blockchain()
    hc = _checker(replay)
    for blk in bc.chain[1:]:
        assert hc.check(block_tuple(blk), replay.miner_base_reward(blk.index), blk.timestamp) is None
        assert replay.submit_block(copy.deepcopy(blk))[0]
        hc.accept(blk.index, blk.timestamp, blk.hash)

    base = _mine(replay, w.address, 30)
    reward = replay.miner_base_reward(base.index)

    def variant(**changes):
        v = copy.deepcopy(base)
        for k, val in changes.items():
            setattr(v, k, val)
        v.hash = v.compute_hash()
        return v

    cb = copy.deepcopy(base.transactions[0])
    cb.amount += 1
    fat = copy.deepcopy(base)
    fat.transactions[0] = cb
    fat.merkle_root = fat.expected = merkle_root([t.tx_hash() for t in fat.transactions])
    fat.hash = fat.compute_hash()

    cases = {
        "bad_index": variant(index=base.index + 1),
        "bad_merkle": variant(merkle_root="f" * 64),
        "bad_difficulty": variant(difficulty=base.difficulty + 1),
        "backwards": variant(timestamp=replay.last_block.timestamp - 1),
        "inflation": fat,
        "bad_hash": SimpleNamespace(**{**base.__dict__, "hash": "0" * 64}),
    }
    for name, blk in cases.items():
        blk_obj = blk if isinstance(blk, Block) else Block.from_dict({**base.to_dict(), "hash": "0" * 64})
        # Python's own verdict (the candidate is invalid, so the chain does not change)
        py_ok, _ = replay.submit_block(copy.deepcopy(blk_obj))
        rs_err = hc.check(block_tuple(blk_obj), reward, blk_obj.timestamp)
        assert py_ok is False, name
        assert rs_err is not None, name
    # and the untouched candidate is accepted by both
    assert hc.check(block_tuple(base), reward, base.timestamp) is None
    assert replay.submit_block(base)[0]


# --------------------------------------------- whole-chain differential fuzz
def _rust_replay(out):
    """Feed a Python-made chain (+ invalid variants) to the Rust Chain; compare everything."""
    def tup(bd):
        txs = [(t["sender"], t["recipient"], t["amount"], t["fee"], t["nonce"], t["timestamp"], t["tx_type"],
                t["memo"], t["signature"], t["public_key"], t["chain_id"]) for t in bd["transactions"]]
        return (bd["index"], bd["previous_hash"], bd["timestamp"], bd["nonce"], bd["miner"], bd["difficulty"],
                bd["merkle_root"], bd["hash"], txs)

    ch = rc.Chain(out["params"], out["testnet"])
    assert ch.chain_id() == out["chain_id"]
    for n, rec in enumerate(out["blocks"], start=1):
        before = ch.state_hash()
        for r in (r for r in out["rejects"] if r["before_block"] == n):
            err = ch.submit_block(tup(r["block"]), 1000, r["now"])
            assert err is not None and not err.startswith("Unsupported"), (r["name"], err, r["py_error"])
            assert ch.state_hash() == before, r["name"]
        err = ch.submit_block(tup(rec["block"]), 1000, rec["now"])
        assert err is None, (n, err)
        assert ch.state_hash() == rec["state_hash"], n
    assert ch.state_json() == __import__("artcoin.core.state_hash", fromlist=["x"]).canonical_json(
        out["final_state_view"]).decode()


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5, 20260301])
def test_random_chains_replay_identically_in_rust(seed):
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen_golden_chain", os.path.join(ROOT, "tools", "gen_golden_chain.py"))
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    out = json.loads(json.dumps(gen.main(seed=seed, n_blocks=130, write=False)))
    assert out["rejects"], "the generator must produce invalid variants"
    _rust_replay(out)


def test_committed_golden_chains_replay_in_rust():
    for name in ("golden_chain_a.json", "golden_chain_cap.json", "golden_chain_attest.json",
                 "golden_chain_claim_cap_reject.json", "golden_chain_claim_cap_accept.json", "golden_chain_ilock.json",
                 "golden_chain_ilock_proof.json", "golden_chain_ilock_v17.json"):
        _rust_replay(json.load(open(os.path.join(ROOT, "docs", name))))


# ------------------------------------------------------------ json.loads parity
def _py_sig(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return "F"
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ",".join(_py_sig(x) for x in v) + "]"
    return "{" + ",".join(f"{json.dumps(k)}:{_py_sig(v[k])}" for k in sorted(v)) + "}"


def _depth(v):
    if isinstance(v, list):
        return 1 + max((_depth(x) for x in v), default=0)
    if isinstance(v, dict):
        return 1 + max((_depth(x) for x in v.values()), default=0)
    return 0


def _has_surrogate(v):
    if isinstance(v, str):
        return any("\ud800" <= c <= "\udfff" for c in v)
    if isinstance(v, list):
        return any(_has_surrogate(x) for x in v)
    if isinstance(v, dict):
        return any(_has_surrogate(k) or _has_surrogate(x) for k, x in v.items())
    return False


def _expected_pyjson(text):
    """What Rust must answer for `text`: CPython's verdict, with the two documented consensus rules."""
    try:
        v = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if _depth(v) > 16 or _has_surrogate(v):
        return None
    return _py_sig(v)


JSON_ATOMS = st.deferred(lambda: st.one_of(
    st.none(), st.booleans(), st.integers(-10**40, 10**40), st.floats(allow_nan=True, allow_infinity=True),
    st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=12),
    st.lists(JSON_ATOMS, max_size=4), st.dictionaries(st.text(max_size=6), JSON_ATOMS, max_size=4)))
NOISE = list('{}[]",:\\ \t\n\r0123456789-+.eEnNtfIaulsrbxXu/\u00e9\x00\x1f') + ["NaN", "Infinity", "-Infinity", "true", "null", "\\u00e9", "\\ud83d\\ude00", "\\ud800"]


@settings(max_examples=1500, deadline=None)
@given(JSON_ATOMS, st.lists(st.tuples(st.sampled_from(["ins", "del", "rep"]), st.integers(0, 400), st.sampled_from(NOISE)), max_size=3))
def test_pyjson_matches_json_loads(value, edits):
    text = json.dumps(value, allow_nan=True, ensure_ascii=bool(len(edits) % 2))
    for kind, pos, tok in edits:
        pos = pos % (len(text) + 1)
        if kind == "ins":
            text = text[:pos] + tok + text[pos:]
        elif kind == "del":
            text = text[:pos] + text[pos + 1:]
        else:
            text = text[:pos] + tok + text[pos + 1:]
    want = _expected_pyjson(text)
    got = rc.pyjson_signature(text)
    assert got == want, repr(text)


@pytest.mark.parametrize("text", [
    "", " ", "null", "NaN", "-NaN", "Infinity", "-Infinity", "[NaN]", '{"a":NaN}', "01", "-0", "-01", "1.0", "1e5", "1E+5",
    "1e", "1.e5", "[1,2,]", '{"a":1,"a":2}', '{"a":1}x', "[]]", "\ufeff[]", "\u00a0[]", "[1]\u2028", '"\\u0000"',
    '"\\ud83d\\ude00"', '"\\ud83d"', '"\\ude00"', '"a\tb"', '"\\/"', "tru", "True", "nan", "[" * 17 + "]" * 17,
    "[" * 16 + "]" * 16, "9" * 4301, "9" * 4300, "-" + "9" * 40, '{"a":{"b":[1,{"c":[]}]}}', "\t\n\r [ ] ",
])
def test_pyjson_fixed_corpus(text):
    assert rc.pyjson_signature(text) == _expected_pyjson(text)


@pytest.mark.parametrize("raw", ["Acme Corp", "  Acme   Corp ", "Монгол Банк", "Өнөр Үйлдвэр", "Ёлка", "G\u043e\u043egle", "ArtCoin",
                                 "art1fake", "ab", "x" * 33, "a\u00a0b\u00a0c", "a\u2003b", "a\x1cb c", "-ab-", "A&B Co.", "Іa", "Αθήνα",
                                 "中文银行", "Acme\u0301", "ＡＢＣ", "o\u2028k ok", "Fleet 2.0", "Admin", "TEAM", "tеam"])
def test_validator_name_rules_agree(raw):
    from artcoin.validator.registry import validate_validator_name, _name_key
    ok, val = validate_validator_name(raw)
    got = rc.validate_name(raw)
    assert got == (val if ok else None), (raw, ok, val, got)
    if ok:
        assert rc.name_key(val) == _name_key(val)


@settings(max_examples=1500, deadline=None)
@given(st.text(alphabet=list("abcXYZ019 -_.&'") + ["\u0410", "\u044f", "\u0401", "\u0451", "\u04e8", "\u04e9", "\u04ae", "\u04af",
                                                   "\u00a0", "\u2003", "\x1c", "\t", "\u0301", "\u3000", "\u0430", "\u0391", "\u4e2d", "!"], max_size=40))
def test_validator_name_rules_fuzz(raw):
    from artcoin.validator.registry import validate_validator_name
    ok, val = validate_validator_name(raw)
    assert rc.validate_name(raw) == (val if ok else None), raw


def test_py_isspace_table_matches_for_every_code_point():
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        assert rc.py_isspace(chr(cp)) == chr(cp).isspace(), hex(cp)


# ----------------------------------------------------- fork choice / reorg fuzz
def _fork_replay(sc):
    def tup(bd):
        txs = [(t["sender"], t["recipient"], t["amount"], t["fee"], t["nonce"], t["timestamp"], t["tx_type"],
                t["memo"], t["signature"], t["public_key"], t["chain_id"]) for t in bd["transactions"]]
        return (bd["index"], bd["previous_hash"], bd["timestamp"], bd["nonce"], bd["miner"], bd["difficulty"],
                bd["merkle_root"], bd["hash"], txs)
    fc = rc.ForkChain(sc["params"], True)
    reorgs = 0
    for n, st in enumerate(sc["steps"]):
        kind = fc.submit_block(tup(st["block"]), st["bytes"], st["now"])
        reorgs += kind == "reorg"
        where = f'{sc["name"]} step {n} ({st["note"]}): python {st["py"]}'
        assert kind == st["py"]["kind"], where
        assert (fc.height(), fc.tip_hash(), fc.state_hash()) == (st["height"], st["tip"], st["state_hash"]), where
        assert (fc.side_len(), fc.orphan_len()) == (st["side"], st["orphans"]), where
    return reorgs


def _gen_forks():
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen_fork_scenarios", os.path.join(ROOT, "tools", "gen_fork_scenarios.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_committed_fork_scenarios_replay_in_rust():
    data = json.load(open(os.path.join(ROOT, "docs", "golden_forks.json")))
    assert sum(_fork_replay(sc) for sc in data["scenarios"]) >= 4


@pytest.mark.parametrize("seed", list(range(1, 13)))
def test_random_fork_histories_agree(seed):
    sc = json.loads(json.dumps(_gen_forks().random_scenario(seed)))
    _fork_replay(sc)


# ------------------------------------------------------------- storage
def test_rust_opens_a_database_written_by_the_python_node(tmp_path):
    """The migration path: a Python node's SQLite file (blocks + its own float snapshot) is opened by the Rust code,
    every block is validated again and the resulting state is the one the Python node has."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("gen_golden_chain", os.path.join(ROOT, "tools", "gen_golden_chain.py"))
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    out = json.loads(json.dumps(gen.main(seed=3, n_blocks=60, write=False)))      # also patches the constants
    path = str(tmp_path / "python-node.db")
    bc = Blockchain(testnet=True, db_path=path)
    for rec in out["blocks"]:
        ok, msg = bc.submit_block(Block.from_dict(copy.deepcopy(rec["block"])))
        assert ok, msg
    py_hash = state_view_hash = None
    from artcoin.core.state_hash import state_hash as py_state_hash
    py_hash = py_state_hash(bc)
    assert py_hash == out["final_state_hash"]
    bc.close()
    height, tip, rust_hash, replayed, snap, why = rc.open_chain(path, out["params"], True, 20, 1_800_000_000)
    assert (height, rust_hash) == (60, py_hash)
    assert replayed == 60 and snap == -1                 # no Rust snapshot yet: everything was validated again
    # the second open uses the snapshot the first one wrote
    height2, _, hash2, replayed2, snap2, _ = rc.open_chain(path, out["params"], True, 20, 1_800_000_000)
    assert (height2, hash2) == (60, py_hash)
    assert (snap2, replayed2) == (60, 0)


# ------------------------------------------------------------------ mining
from artcoin.miner import fastpow


@SETTINGS
@given(st.integers(0, 10**6), st.text(alphabet=HEX, min_size=64, max_size=64), st.text(alphabet=HEX, min_size=64, max_size=64),
       st.integers(0, 2**40), text, st.integers(-3, 2**32 - 1))
def test_header_parts_equal(index, prev, mroot, ts, miner, diff):
    assert tuple(rc.header_parts(index, prev, mroot, ts, miner, diff)) == fastpow.header_parts(index, prev, mroot, ts, miner, diff)


@settings(max_examples=60, deadline=None)
@given(st.integers(1, 12), st.integers(0, 2**32), st.integers(0, 50), st.integers(1, 7), st.sampled_from([1, 2, 3, 4, 8]))
def test_nonce_search_is_identical(bits, seed, start, step, threads):
    from artcoin.core.difficulty import bits_to_target
    prefix, suffix = fastpow.header_parts(seed % 1000, "a" * 64, "b" * 64, 1_700_000_000 + seed % 997, "ART1xyz", 0)
    target = bits_to_target(bits)
    stop = start + 60_000
    want = fastpow.search_range(prefix, suffix, target, start, stop, step)
    assert rc.search_range(prefix, suffix, target, start, stop, step) == want
    if step == 1:
        assert rc.search_parallel(prefix, suffix, target, start, stop, threads) == want


def test_nonce_search_edge_cases():
    prefix, suffix = fastpow.header_parts(1, "a" * 64, "b" * 64, 5, "m", 0)
    assert rc.search_range(prefix, suffix, None, 7, 10, 1)[0] == 7                         # PoW disabled
    assert rc.search_range(prefix, suffix, 0, 0, 3000, 1) is None                         # impossible target
    assert rc.search_range(prefix, suffix, 2**300, 0, 10, 1) == fastpow.search_range(prefix, suffix, 2**300, 0, 10, 1)
    assert rc.search_parallel(prefix, suffix, None, 5, 5, 4) is None                       # empty range
    for th in (1, 2, 8):                                                                   # more than one CHUNK, hit in a late chunk
        t = 2**256 // 90_000
        assert rc.search_parallel(prefix, suffix, t, 0, 400_000, th) == fastpow.search_range(prefix, suffix, t, 0, 400_000)


def test_the_miner_mines_a_block_the_node_accepts_with_and_without_rust(monkeypatch):
    from artcoin.miner.miner import ArtMiner
    from artcoin.wallet.wallet import Wallet
    results = []
    C.LAUNCH_TIMESTAMP = 0
    for use_rust in (False, True):
        monkeypatch.setattr(fastpow, "HAVE_RUST", use_rust)
        bc = Blockchain(testnet=True)
        w = Wallet("rust-miner", _entropy=b"\x01" * 16)
        cand = bc.create_candidate(w.address)
        cand.timestamp = bc.last_block.timestamp + 40
        cand.transactions[0].timestamp = cand.timestamp
        cand.merkle_root = merkle_root([t.tx_hash() for t in cand.transactions])
        cand.difficulty = bc.required_difficulty(cand.timestamp)
        got = ArtMiner(w.address, verbose=False).mine(cand, max_nonce=5_000_000)
        assert got is not None and bc.submit_block(got)[0]
        results.append((got.nonce, got.hash))
    assert results[0] == results[1]          # the same first nonce, whichever search ran


def test_rust_search_is_faster():
    prefix, suffix = fastpow.header_parts(1, "a" * 64, "b" * 64, 5, "m", 0)
    t = 2**256 // 10**12                                    # unreachable: measure raw speed over a fixed range
    n = 400_000
    t0 = time.perf_counter(); fastpow.search_range(prefix, suffix, t, 0, n); py = time.perf_counter() - t0
    t0 = time.perf_counter(); rc.search_range(prefix, suffix, t, 0, n, 1); one = time.perf_counter() - t0
    cores = os.cpu_count() or 1
    big = 8_000_000
    t0 = time.perf_counter(); rc.search_parallel(prefix, suffix, t, 0, big, cores); par = time.perf_counter() - t0
    print(f"python {n / py:,.0f} H/s | rust 1 thread {n / one:,.0f} H/s | rust {cores} threads {big / par:,.0f} H/s")
    assert one < py                                          # even a single Rust thread beats hashlib in a Python loop
    if cores >= 2:
        assert big / par > 1.3 * (n / one)                  # and the threads add up

def test_verify_sender_agrees_with_python():
    """The scheme dispatch (sigscheme.verify_sender): same (ok, kind, detail) in Rust and Python for every kind of failure."""
    from artcoin.core import sigscheme as SS
    from coincurve import PrivateKey
    rnd = random.Random(11)
    for _ in range(40):
        sk = PrivateKey(rnd.randbytes(32))
        pub = sk.public_key.format(compressed=False)[1:].hex() + rnd.randbytes(32).hex()      # spend key
        addr = S.derive_address(pub)
        msg = hashlib.sha256(rnd.randbytes(8)).hexdigest()
        der = sk.sign(msg.encode()).hex()
        other = PrivateKey(rnd.randbytes(32)).public_key.format(compressed=False)[1:].hex() + pub[128:]
        for sender, pk, sig, m in [
            (addr, pub, der, msg), (addr, pub, der, msg + "x"), (addr, other, der, msg), (addr, "zz", der, msg),
            (addr, pub, "", msg), (addr, pub, der[:-2], msg), ("ART2" + addr[4:], pub, der, msg), ("ART2", pub, der, msg),
            ("bob", pub, der, msg), ("bob", "zz", der, msg), ("", pub, der, msg), ("art1" + addr[4:], pub, der, msg),
        ]:
            assert rc.verify_sender(sender, pk, sig, m) == SS.verify_sender(sender, pk, sig, m), (sender[:8], pk[:8], sig[:8])


def test_rescue_commitment_and_lmots_agree():
    from artcoin.core import rescue as R
    rnd = random.Random(29)
    for i in range(6):
        ent = rnd.randbytes(16 if i % 2 else 32)
        acct = rnd.choice([0, 1, 2 ** 32 - 1])
        m = R.master_secret(ent, acct)
        assert bytes(rc.rescue_commitment(ent, acct)) == R.commitment(ent, acct)
        msg = rnd.randbytes(40)
        sig = R.sign(m, msg)
        assert rc.rescue_verify(R.public_key(m), msg, sig) is R.verify(R.public_key(m), msg, sig) is True
        assert rc.rescue_verify(R.public_key(m), msg + b"x", sig) is R.verify(R.public_key(m), msg + b"x", sig) is False
