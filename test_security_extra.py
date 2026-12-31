"""ArtCoin -- security.py coverage gaps: verify_signature, checkpoints,
timestamps, coinbase inflation guard edge cases (Step 5/6).
"""
import sys, os, time, hashlib
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.security import (
    derive_address, verify_signature, validate_timestamp,
    get_last_n_timestamps, CheckpointManager, verify_coinbase_amount,
    detect_selfish_mining,
)
from artcoin.wallet.wallet import Wallet


# -- derive_address ---------------------------------------------------------

def test_derive_address_deterministic():
    w = Wallet("x")
    assert derive_address(w.public_key_hex) == w.address

def test_derive_address_format():
    w = Wallet("x")
    addr = derive_address(w.public_key_hex)
    assert addr.startswith("ART1")
    assert len(addr) == 76

def test_derive_address_different_keys_different_addresses():
    w1, w2 = Wallet("a"), Wallet("b")
    assert derive_address(w1.public_key_hex) != derive_address(w2.public_key_hex)


# -- verify_signature: coincurve (DER) path ----------------------------------

def test_verify_signature_valid_der():
    w = Wallet("signer")
    msg = "hello-artcoin"
    sig = w.sign(msg)
    ok, msg_ = verify_signature(w.public_key_hex, sig, msg)
    assert ok, msg_

def test_verify_signature_wrong_message_fails():
    w = Wallet("signer")
    sig = w.sign("original message")
    ok, _ = verify_signature(w.public_key_hex, sig, "tampered message")
    assert not ok

def test_verify_signature_wrong_pubkey_fails():
    w1, w2 = Wallet("a"), Wallet("b")
    sig = w1.sign("msg")
    ok, _ = verify_signature(w2.public_key_hex, sig, "msg")
    assert not ok

def test_verify_signature_malformed_hex_rejected():
    w = Wallet("a")
    ok, msg = verify_signature(w.public_key_hex, "not-hex-!!!zz", "msg")
    assert not ok

def test_verify_signature_wrong_pubkey_length_rejected():
    ok, msg = verify_signature("aa"*10, "30"+"00"*10, "msg")
    assert not ok
    assert "64 byte" in msg

def test_verify_signature_tampered_der_sig_fails():
    w = Wallet("a")
    sig = w.sign("msg")
    tampered = bytearray(bytes.fromhex(sig))
    tampered[-1] ^= 0xFF
    ok, _ = verify_signature(w.public_key_hex, bytes(tampered).hex(), "msg")
    assert not ok


# -- verify_signature: raw r||s (ecdsa fallback) path -------------------------

def test_verify_signature_raw_ecdsa_path():
    from ecdsa import SigningKey, SECP256k1
    sk = SigningKey.generate(curve=SECP256k1)
    vk = sk.get_verifying_key()
    pub_hex = vk.to_string().hex()
    msg = "raw-format-test"
    sig = sk.sign(msg.encode(), hashfunc=hashlib.sha256)
    # low-S normalize (wallet.sign() does the same)
    n = SECP256k1.order
    r = int.from_bytes(sig[:32], "big"); s = int.from_bytes(sig[32:], "big")
    if s > n // 2: s = n - s
    sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    ok, msg_ = verify_signature(pub_hex, sig.hex(), msg)
    assert ok, msg_

def test_verify_signature_high_s_raw_rejected():
    """BIP-62: for a raw r||s signature, s > n/2 is rejected as malleable."""
    from ecdsa import SigningKey, SECP256k1
    sk = SigningKey.generate(curve=SECP256k1)
    vk = sk.get_verifying_key()
    msg = "malleable-test"
    sig = sk.sign(msg.encode(), hashfunc=hashlib.sha256)
    while sig[0] == 0x30:          # 1 in 256: read as DER, refused with another message
        sig = sk.sign(msg.encode(), hashfunc=hashlib.sha256)
    n = SECP256k1.order
    r = int.from_bytes(sig[:32], "big"); s = int.from_bytes(sig[32:], "big")
    if s <= n // 2: s = n - s   # force it to high-S THIS TIME
    high_s_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    ok, msg_ = verify_signature(vk.to_string().hex(), high_s_sig.hex(), msg)
    assert not ok
    assert "Malleable" in msg_


# -- Timestamp validation ------------------------------------------------------

def test_validate_timestamp_ok():
    now = int(time.time())
    ok, _ = validate_timestamp(now, now - 600, [now - 600*i for i in range(1, 12)])
    assert ok

def test_validate_timestamp_future_rejected():
    now = int(time.time())
    ok, msg = validate_timestamp(now + 100_000, now, [])
    assert not ok

def test_validate_timestamp_no_history_ok():
    now = int(time.time())
    ok, _ = validate_timestamp(now, now - 600, [])
    assert ok

def test_get_last_n_timestamps():
    class FakeBlock:
        def __init__(self, ts): self.timestamp = ts
    chain = [FakeBlock(i) for i in range(20)]
    last5 = get_last_n_timestamps(chain, 5)
    assert last5 == [15, 16, 17, 18, 19]

def test_get_last_n_timestamps_short_chain():
    class FakeBlock:
        def __init__(self, ts): self.timestamp = ts
    chain = [FakeBlock(0), FakeBlock(1)]
    assert get_last_n_timestamps(chain, 11) == [0, 1]


# -- CheckpointManager --------------------------------------------------------

def test_checkpoint_hardcoded_verify():
    cm = CheckpointManager()
    # verify() check at a height with no hardcoded checkpoint (parity test)
    ok, _ = cm.verify(999999, "anything")
    assert ok   # with no checkpoint, it passes unchecked

def test_no_dynamic_checkpoints_any_more():
    cm = CheckpointManager()
    assert not hasattr(cm, "dynamic") and not hasattr(cm, "add")      # release checkpoints only
    assert cm.last_checkpoint() is None


def test_can_reorg_to_no_checkpoints():
    cm = CheckpointManager()
    assert cm.can_reorg_to(0)   # with no checkpoint, a reorg is allowed anywhere


# -- Coinbase inflation guard ---------------------------------------------------

def test_verify_coinbase_no_coinbase_tx_rejected():
    class FakeBlock:
        transactions = []
    ok, msg = verify_coinbase_amount(FakeBlock(), 5_000_000_000, 0)
    assert not ok
    assert "Coinbase" in msg

def test_verify_coinbase_exact_amount_allowed():
    from artcoin.core.models import Transaction
    class FakeBlock:
        transactions = [Transaction(sender="0"*64, recipient="ART1x",
                                    amount=5_000_000_000, fee=0, nonce=0,
                                    tx_type="coinbase")]
    ok, _ = verify_coinbase_amount(FakeBlock(), 5_000_000_000, 0)
    assert ok

def test_verify_coinbase_one_artoshi_over_rejected():
    from artcoin.core.models import Transaction
    class FakeBlock:
        transactions = [Transaction(sender="0"*64, recipient="ART1x",
                                    amount=5_000_000_001, fee=0, nonce=0,
                                    tx_type="coinbase")]
    ok, _ = verify_coinbase_amount(FakeBlock(), 5_000_000_000, 0)
    assert not ok   # even exactly 1 artoshi over is a violation (exact integer check)


# -- Selfish mining heuristic ---------------------------------------------------

def test_detect_selfish_mining_same_miner_repeated():
    class FakeBlock:
        def __init__(self, miner): self.miner = miner
    chain = [FakeBlock("ART1attacker") for _ in range(5)]
    assert detect_selfish_mining(chain, threshold=3) is True

def test_detect_selfish_mining_diverse_miners():
    class FakeBlock:
        def __init__(self, miner): self.miner = miner
    chain = [FakeBlock(f"ART1miner{i}") for i in range(5)]
    assert detect_selfish_mining(chain, threshold=3) is False
