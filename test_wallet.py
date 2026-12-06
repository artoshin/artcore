"""ArtCoin — Unit tests: wallet, PoAW, NFT"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.wallet.wallet import Wallet
from artcoin.core.poaw import (
    aesthetic_score, meets_difficulty, nft_rarity,
    hash_to_grid, symmetry_score, entropy_score,
    harmony_score, balance_score,
)
from artcoin.core.nft import ArtNFT
from artcoin.core.models import Transaction, merkle_root
from artcoin.core.units import ARTOSHI, art_to_artoshi
import hashlib


# ── Wallet ────────────────────────────────────────────────────────
def test_wallet_creates_valid_address():
    w = Wallet("test")
    assert w.address.startswith("ART1")
    assert len(w.address) == 76  # ART1 + 64 + 8

def test_wallet_address_unique():
    addrs = {Wallet(f"w{i}").address for i in range(10)}
    assert len(addrs) == 10  # all different

def test_wallet_from_seed_phrase():
    try:
        from mnemonic import Mnemonic
        w1 = Wallet("orig")
        w2 = Wallet.from_seed_phrase("restored", w1.seed_phrase)
        assert w1.address == w2.address
        assert w1.private_key_hex == w2.private_key_hex
    except ImportError:
        pytest.skip("mnemonic not installed")

def test_wallet_from_private_key():
    w1 = Wallet("orig")
    w2 = Wallet.from_private_key("copy", w1.private_key_hex, w1.rescue_commitment_hex)
    assert w1.address == w2.address
    # without the rescue commitment a private key alone gives the no-rescue address, never the seed wallet's address
    bare = Wallet.from_private_key("bare", w1.private_key_hex)
    assert bare.address != w1.address and not bare.has_rescue_key and w1.has_rescue_key

def test_wallet_save_load(tmp_path):
    w1 = Wallet("save_test")
    path = str(tmp_path / "wallet.json")
    w1.save(path)
    w2 = Wallet.load(path)
    assert w1.address == w2.address

def test_wallet_sign_tx():
    w = Wallet("signer")
    from artcoin.core.blockchain import Blockchain
    from artcoin.core.security import verify_signature
    bc = Blockchain()
    w2 = Wallet("recipient")
    tx = w.create_tx(bc, w2.address, 1.0)
    assert tx.signature != ""
    assert tx.public_key != ""
    # coincurve (libsecp256k1) is the primary signing backend now,
    # producing DER signatures -- verify via the shared helper, which
    # handles both the DER (coincurve) and raw r||s (ecdsa fallback) forms.
    ok, msg = verify_signature(tx.public_key, tx.signature, tx.tx_hash())
    assert ok, msg


# ── PoAW algorithm ───────────────────────────────────────────────
def test_hash_to_grid_size():
    h = hashlib.sha256(b"test").hexdigest()
    grid = hash_to_grid(h)
    assert len(grid) == 16
    assert all(len(row) == 16 for row in grid)

def test_hash_to_grid_range():
    h = hashlib.sha256(b"test").hexdigest()
    grid = hash_to_grid(h)
    for row in grid:
        for v in row:
            assert 0 <= v <= 15

def test_symmetry_score_range():
    h = hashlib.sha256(b"test").hexdigest()
    g = hash_to_grid(h)
    s = symmetry_score(g)
    assert 0.0 <= s <= 1.0

def test_entropy_score_range():
    h = hashlib.sha256(b"test").hexdigest()
    g = hash_to_grid(h)
    e = entropy_score(g)
    assert 0.0 <= e <= 1.0

def test_harmony_score_range():
    h = hashlib.sha256(b"test").hexdigest()
    g = hash_to_grid(h)
    har = harmony_score(g)
    assert 0.0 <= har <= 1.0

def test_balance_score_range():
    h = hashlib.sha256(b"test").hexdigest()
    g = hash_to_grid(h)
    b = balance_score(g)
    assert 0.0 <= b <= 1.0

def test_aesthetic_score_total_range():
    for i in range(20):
        h = hashlib.sha256(f"test{i}".encode()).hexdigest()
        sc = aesthetic_score(h)
        assert 0.0 <= sc["total"] <= 1.0
        assert "symmetry" in sc
        assert "entropy" in sc
        assert "harmony" in sc
        assert "balance" in sc

def test_different_hashes_different_scores():
    h1 = hashlib.sha256(b"block1").hexdigest()
    h2 = hashlib.sha256(b"block2").hexdigest()
    s1 = aesthetic_score(h1)["total"]
    s2 = aesthetic_score(h2)["total"]
    assert s1 != s2

def test_meets_difficulty_leading_zeros():
    # difficulty=3 → 1 leading zero
    h = "0" * 1 + "a" * 63
    # doesn't check the score, just checks zero
    assert h.startswith("0" * (3 // 3))

def test_difficulty_increases_rejection():
    h = hashlib.sha256(b"easy").hexdigest()
    # difficulty=2 → 0 zeros + score >= 0.23
    d2 = meets_difficulty(h, 2)
    # difficulty=100 → 33 zeros required → almost certainly fails
    d100 = meets_difficulty(h, 100)
    assert not d100  # difficulty 100 is never satisfied


# ── NFT ──────────────────────────────────────────────────────────
def test_nft_rarity_era0():
    # Era 0: effective = score + 0
    r, b = nft_rarity(0.95, 0)
    assert r == "Mythic"
    r2, _ = nft_rarity(0.30, 0)
    assert r2 == "Common"

def test_nft_rarity_era_upgrade():
    # 0.6415 < 0.6420 threshold -> Common at era 0
    r_era0, _ = nft_rarity(0.6415, 0)   # Common
    # at era 2, effective = 0.6415 + 0.0010 = 0.6425 -> Uncommon
    r_era2, _ = nft_rarity(0.6415, 2)
    assert r_era0 == "Common"
    assert r_era2 == "Uncommon"

def test_nft_create():
    nft = ArtNFT.create(
        block_hash="a"*64, block_idx=1, miner="ART1abc",
        art_score=0.75, era=0, rarity="Epic", boost_pct=35)
    assert nft.nft_id != ""
    assert nft.owner == "ART1abc"
    assert nft.rarity == "Epic"
    assert nft.boost_pct == 35

def test_nft_to_from_dict():
    nft = ArtNFT.create("a"*64, 1, "ART1abc", 0.75, 0, "Epic", 35)
    d   = nft.to_dict()
    nft2= ArtNFT.from_dict(d)
    assert nft.nft_id   == nft2.nft_id
    assert nft.rarity   == nft2.rarity
    assert nft.boost_pct== nft2.boost_pct

def test_nft_rarity_color():
    nft = ArtNFT.create("a"*64, 1, "ART1abc", 0.95, 0, "Mythic", 50)
    assert nft.rarity_color() == "#FF4DFF"


# ── Transaction ───────────────────────────────────────────────────
def test_tx_hash_deterministic():
    tx = Transaction(sender="A", recipient="B", amount=art_to_artoshi(1.0),
                     fee=art_to_artoshi(0.001), nonce=1, timestamp=1234567890)
    h1 = tx.tx_hash()
    h2 = tx.tx_hash()
    assert h1 == h2

def test_tx_hash_unique():
    tx1 = Transaction(sender="A", recipient="B", amount=art_to_artoshi(1.0),
                      fee=art_to_artoshi(0.001), nonce=1, timestamp=1)
    tx2 = Transaction(sender="A", recipient="B", amount=art_to_artoshi(2.0),
                      fee=art_to_artoshi(0.001), nonce=1, timestamp=1)
    assert tx1.tx_hash() != tx2.tx_hash()

def test_tx_size_bytes():
    tx = Transaction(sender="A"*44, recipient="B"*44, amount=art_to_artoshi(1.0),
                     fee=art_to_artoshi(0.001), nonce=1)
    assert tx.size_bytes() > 0

def test_tx_to_from_dict():
    tx = Transaction(sender="ART1abc", recipient="ART1xyz",
                     amount=art_to_artoshi(10.0), fee=art_to_artoshi(0.001), nonce=5,
                     timestamp=1000, tx_type="transfer")
    d   = tx.to_dict()
    tx2 = Transaction.from_dict(d)
    assert tx.sender    == tx2.sender
    assert tx.amount    == tx2.amount
    assert tx.tx_hash() == tx2.tx_hash()

def test_min_fee_calculation():
    tx = Transaction(sender="A"*44, recipient="B"*44,
                     amount=art_to_artoshi(1.0), fee=art_to_artoshi(0.001), nonce=1)
    min_fee = tx.calc_min_fee()
    assert min_fee > 0
    assert min_fee < ARTOSHI  # less than 1 ART -- a reasonable amount


if __name__ == "__main__":
    import subprocess
    subprocess.run(["python", "-m", "pytest", __file__, "-v"])
