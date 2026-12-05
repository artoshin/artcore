"""ArtCoin — Unit tests: NFT merge, mining license, fee market, finality"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.core.nft import ArtNFT, MERGE_RULES, MERGE_FEE, RARITY_ORDER
from artcoin.core.nft_ops import validate_merge, execute_merge, \
    check_mining_license, get_merge_options
from artcoin.core.fee_market import FeeMarket
from artcoin.core.finality import confirm_status, get_confirmation_level
from artcoin.core.blockchain import Blockchain
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.core.units import ARTOSHI, art_to_artoshi


def make_nfts(rarity, count, owner="ART1test"):
    return [ArtNFT.create(f"hash{i}", i, owner, 0.5, 0, rarity, 5)
            for i in range(count)]


# ── NFT metadata ──────────────────────────────────────────────────
def test_nft_has_block_height():
    nft = ArtNFT.create("abc"*21+"d", 42, "ART1miner", 0.7, 0, "Rare", 25,
                         symmetry=0.8, entropy=0.6)
    assert nft.block_height == 42
    assert nft.miner == "ART1miner"
    assert nft.symmetry_score == 0.8
    assert nft.entropy_score  == 0.6
    assert nft.generation == 0
    assert nft.burned_count == 0

def test_nft_provenance_string():
    nft = ArtNFT.create("a"*64, 100, "ART1miner", 0.6, 0, "Common", 5)
    prov = nft.provenance_string()
    assert "block #100" in prov
    assert "ART1miner" in prov

def test_nft_to_from_dict():
    nft = ArtNFT.create("a"*64, 1, "ART1m", 0.75, 2, "Epic", 35,
                         symmetry=0.9, entropy=0.7)
    d    = nft.to_dict()
    nft2 = ArtNFT.from_dict(d)
    assert nft.nft_id        == nft2.nft_id
    assert nft.symmetry_score== nft2.symmetry_score
    assert nft.block_height  == nft2.block_height
    assert nft.generation    == nft2.generation


# ── NFT merge validation ──────────────────────────────────────────
def test_merge_correct_count():
    nfts = make_nfts("Common", 10)
    ok, msg = validate_merge(nfts, "ART1test", balance=art_to_artoshi(100))
    assert ok, msg

def test_merge_wrong_count():
    nfts = make_nfts("Common", 5)  # 10 needed
    ok, msg = validate_merge(nfts, "ART1test", balance=art_to_artoshi(100))
    assert not ok
    assert "10" in msg

def test_merge_mixed_rarity():
    nfts = make_nfts("Common", 5) + make_nfts("Uncommon", 5)
    ok, msg = validate_merge(nfts, "ART1test", balance=art_to_artoshi(100))
    assert not ok
    assert "rarity" in msg.lower()

def test_merge_insufficient_balance():
    nfts = make_nfts("Common", 10)
    ok, msg = validate_merge(nfts, "ART1test", balance=0)
    assert not ok
    assert "ART" in msg

def test_merge_wrong_owner():
    nfts = make_nfts("Common", 10, owner="ART1other")
    ok, msg = validate_merge(nfts, "ART1test", balance=art_to_artoshi(100))
    assert not ok

def test_merge_staked_nft():
    nfts = make_nfts("Common", 10)
    nfts[0].staked_to = "ART1validator"
    ok, msg = validate_merge(nfts, "ART1test", balance=art_to_artoshi(100))
    assert not ok
    assert "stake" in msg.lower()

def test_merge_mythic_blocked():
    nfts = make_nfts("Mythic", 1)
    ok, msg = validate_merge(nfts, "ART1test", balance=art_to_artoshi(9999))
    assert not ok  # Mythic cannot be merged


# ── NFT merge execution ───────────────────────────────────────────
def test_merge_executes_correctly():
    store = {}
    nfts  = make_nfts("Common", 10)
    for n in nfts: store[n.nft_id] = n

    ok, msg, merged = execute_merge(nfts, "ART1test", store)
    assert ok
    assert merged.rarity == "Uncommon"
    assert merged.generation == 1
    assert merged.burned_count == 10
    assert len(merged.parent_nft_ids) == 10
    # The source NFTs are destroyed
    for n in nfts:
        assert n.nft_id not in store
    # The new NFT is in the store
    assert merged.nft_id in store

def test_merge_provenance_chain():
    store = {}
    nfts  = make_nfts("Common", 10)
    for n in nfts: store[n.nft_id] = n
    _, _, unc = execute_merge(nfts, "ART1test", store)
    assert unc.generation == 1
    assert len(unc.parent_nft_ids) == 10
    assert "Gen-1" in unc.provenance_string()
    assert "Burned: 10" in unc.provenance_string()

def test_merge_rare_from_uncommons():
    store = {}
    uncs  = []
    for _ in range(5):
        commons = make_nfts("Common", 10)
        for n in commons: store[n.nft_id] = n
        _, _, unc = execute_merge(commons, "ART1test", store)
        uncs.append(unc)
    # 5 Uncommon → 1 Rare
    ok, msg, rare = execute_merge(uncs, "ART1test", store)
    assert ok
    assert rare.rarity == "Rare"
    assert rare.generation == 2


# ── Mining license ────────────────────────────────────────────────
def test_mining_license_with_nft():
    store = {}
    nft   = ArtNFT.create("a"*64, 1, "ART1miner", 0.5, 0, "Common", 5)
    nft.owner = "ART1miner"
    store[nft.nft_id] = nft
    ok, msg = check_mining_license("ART1miner", store)
    assert ok

def test_mining_license_without_nft():
    store = {}
    ok, msg = check_mining_license("ART1poor", store)
    assert not ok
    assert "license" in msg.lower()

def test_mining_license_staked_nft_not_valid():
    store = {}
    nft   = ArtNFT.create("a"*64, 1, "ART1miner", 0.5, 0, "Common", 5)
    nft.owner     = "ART1miner"
    nft.staked_to = "ART1validator"  # staked -> not a license
    store[nft.nft_id] = nft
    ok, _ = check_mining_license("ART1miner", store)
    assert not ok


# ── Merge options ─────────────────────────────────────────────────
def test_merge_options_shows_eligible():
    store = {}
    for i in range(12):
        n = ArtNFT.create(f"h{i}"*10+"aa", i, "ART1u", 0.4, 0, "Common", 5)
        n.owner = "ART1u"
        store[n.nft_id] = n
    opts = get_merge_options("ART1u", store)
    assert len(opts) == 1
    assert opts[0]["from_rarity"] == "Common"
    assert opts[0]["can_merge"] == 1  # 12//10 = 1

def test_merge_options_empty_when_insufficient():
    store = {}
    for i in range(3):
        n = ArtNFT.create(f"x{i}"*10+"aa", i, "ART1u", 0.4, 0, "Common", 5)
        n.owner = "ART1u"
        store[n.nft_id] = n
    opts = get_merge_options("ART1u", store)
    assert len(opts) == 0  # 3 < 10 needed


# ── Fee market ────────────────────────────────────────────────────
def test_fee_market_empty_mempool():
    fm  = FeeMarket()
    rec = fm.recommend(mempool_size=0)
    assert rec["slow"]   > 0
    assert rec["normal"] >= rec["slow"]
    assert rec["fast"]   >= rec["normal"]

def test_fee_market_full_mempool_higher():
    fm   = FeeMarket()
    low  = fm.recommend(mempool_size=100,  max_mempool=5000)
    high = fm.recommend(mempool_size=4900, max_mempool=5000)
    assert high["normal"] > low["normal"]

def test_fee_market_updates_with_history():
    fm = FeeMarket()
    fm.update([(art_to_artoshi(0.001), 250), (art_to_artoshi(0.002), 250), (art_to_artoshi(0.003), 250)])
    rec = fm.recommend(0)
    assert rec["base_fee"] > 0

def test_fee_market_priority_tiers_ordered():
    """mempool.space-style tiers: no < low < medium < high, both by rate and total_fee."""
    fm  = FeeMarket()
    rec = fm.recommend(mempool_size=100, max_mempool=5000, tx_size_bytes=250)
    assert rec["unit"] == "artoshi/vB"
    assert rec["tx_size_bytes"] == 250
    tiers = ["no_priority", "low_priority", "medium_priority", "high_priority"]
    for t in tiers:
        assert rec[t]["rate"] > 0
        assert rec[t]["total_fee"] == rec[t]["rate"] * 250
    assert rec["no_priority"]["rate"] <= rec["low_priority"]["rate"]
    assert rec["low_priority"]["rate"] <= rec["medium_priority"]["rate"]
    assert rec["medium_priority"]["rate"] <= rec["high_priority"]["rate"]

def test_fee_market_eviction():
    fm = FeeMarket()
    from artcoin.core.models import Transaction
    txs = [Transaction(sender="A", recipient="B", amount=art_to_artoshi(1.0),
                       fee=art_to_artoshi(0.000001), nonce=i, tx_type="transfer")
           for i in range(4800)]
    kept = fm.evict_low_fee_txs(txs, max_mempool=5000)
    # 4800 > 5000*0.95=4750, so eviction occurs
    assert len(kept) < len(txs)


# ── Finality ──────────────────────────────────────────────────────
def test_finality_small_amount():
    level, needed = get_confirmation_level(art_to_artoshi(50))
    assert level  == "low"
    assert needed == 1

def test_finality_large_amount():
    level, needed = get_confirmation_level(art_to_artoshi(50_000))
    assert level  == "high"
    assert needed == 12

def test_confirm_status_confirmed():
    st = confirm_status(block_height=100, current_height=106, amount=art_to_artoshi(50))
    assert st["confirmations"] == 7
    assert st["finalized"]     == True

def test_confirm_status_not_yet():
    st = confirm_status(block_height=100, current_height=102, amount=art_to_artoshi(10_000))
    assert st["confirmations"] == 3
    assert st["finalized"]     == False  # 12 needed

def test_immutable_after_100():
    st = confirm_status(block_height=0, current_height=150, amount=art_to_artoshi(1))
    assert st["immutable"] == True


# ── P2P protocol ─────────────────────────────────────────────────
def test_p2p_encode_decode():
    from artcoin.network.p2p import encode_msg, decode_msg
    payload = {"version": 2, "height": 100, "test": "data"}
    encoded = encode_msg("version", payload)
    result  = decode_msg(encoded)
    assert result is not None
    cmd, data = result
    assert cmd  == "version"
    assert data == payload

def test_p2p_magic_check():
    from artcoin.network.p2p import encode_msg, decode_msg, MAGIC
    encoded = encode_msg("ping", {"nonce": 42})
    # Change the magic
    bad = b"FAKE" + encoded[4:]
    assert decode_msg(bad) is None

def test_p2p_checksum():
    from artcoin.network.p2p import encode_msg, decode_msg
    encoded = bytearray(encode_msg("ping", {"nonce": 1}))
    # Change the payload
    encoded[-1] ^= 0xFF
    assert decode_msg(bytes(encoded)) is None


if __name__ == "__main__":
    import subprocess
    subprocess.run(["python", "-m", "pytest", __file__, "-v"])
