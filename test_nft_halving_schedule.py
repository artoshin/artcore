"""ArtCoin -- NFT halving-based mint interval tests.

New tokenomics: NFT mint rate halves (interval doubles) each halving era,
giving early network participants a proportionally larger share of the
total NFT supply -- era0: every block, era1: every 8 blocks, era2: every
16, era3: every 32, ... (general formula: 8 * 2^(era-1) for era>=1).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core import constants as C
from artcoin.wallet.wallet import Wallet


# -- Pure interval-formula unit tests -------------------------------------------

def test_nft_mint_interval_era0_is_one():
    bc = Blockchain(testnet=True)
    assert bc.nft_mint_interval(0) == 1

def test_nft_mint_interval_doubles_each_era():
    bc = Blockchain(testnet=True)
    assert bc.nft_mint_interval(1) == 8
    assert bc.nft_mint_interval(2) == 16
    assert bc.nft_mint_interval(3) == 32
    assert bc.nft_mint_interval(4) == 64
    assert bc.nft_mint_interval(5) == 128

def test_should_mint_era0_every_block():
    bc = Blockchain(testnet=True)
    for h in range(0, 50):
        assert bc._nft_should_mint(h, 0), f"era0 block {h} mint hiigdeh yostoi"

def test_should_mint_era1_every_eighth_block_from_era_start():
    bc = Blockchain(testnet=True)
    era1_start = C.HALVING_INTERVAL
    # an era's first block always mints
    assert bc._nft_should_mint(era1_start, 1)
    assert bc._nft_should_mint(era1_start + 8, 1)
    assert bc._nft_should_mint(era1_start + 16, 1)
    # blocks in between don't mint
    for off in (1, 2, 3, 4, 5, 6, 7, 9, 15):
        assert not bc._nft_should_mint(era1_start + off, 1), f"offset {off}"

def test_should_mint_era2_every_16th_block():
    bc = Blockchain(testnet=True)
    era2_start = 2 * C.HALVING_INTERVAL
    assert bc._nft_should_mint(era2_start, 2)
    assert bc._nft_should_mint(era2_start + 16, 2)
    assert not bc._nft_should_mint(era2_start + 8, 2)

def test_should_mint_era3_every_32nd_block():
    bc = Blockchain(testnet=True)
    era3_start = 3 * C.HALVING_INTERVAL
    assert bc._nft_should_mint(era3_start, 3)
    assert bc._nft_should_mint(era3_start + 32, 3)
    assert not bc._nft_should_mint(era3_start + 16, 3)


# -- Integration test with a shrunk HALVING_INTERVAL (real mining) -------------

def test_nft_mint_rate_actually_slows_across_eras():
    """
    Temporarily (for the duration of the test) shrinks HALVING_INTERVAL,
    mines real blocks, and verifies against the chain's real state that
    the NFT mint frequency actually slows down each era.
    """
    RegtestConfig.apply()
    C.HALVING_INTERVAL = 20   # each era is only 20 blocks (speeds up the test)
    try:
        bc = Blockchain(testnet=True)
        w  = Wallet("miner")

        nft_counts_by_era = {0: 0, 1: 0, 2: 0}
        for _ in range(70):   # era0: 0-19, era1: 20-39, era2: 40-59, ...
            before = len(bc.nfts)
            blk = mine_instant(bc, w.address)
            ok, msg = bc.submit_block(blk)
            assert ok, msg
            era = bc.era(blk.index)
            if len(bc.nfts) > before:
                nft_counts_by_era[era] = nft_counts_by_era.get(era, 0) + 1

        # era0 (interval=1): genesis (index 0) doesn't mint in this cycle,
        # so blocks index 1-19 (19 blocks) mint.
        assert nft_counts_by_era[0] == 19
        # era1 (interval=8): mints roughly 20/8 ~ 2-3 times across 20 blocks
        assert 2 <= nft_counts_by_era[1] <= 3
        # era2 (interval=16): mints only 1-2 times across 20 blocks
        assert 1 <= nft_counts_by_era[2] <= 2
        # The critical guarantee: mint frequency DECREASES as the era advances
        assert nft_counts_by_era[0] > nft_counts_by_era[1] > nft_counts_by_era[2]
    finally:
        C.HALVING_INTERVAL = 210_000   # restore so other tests aren't affected
                                        # (conftest.py's autouse fixture also
                                        # restores it -- this is a redundant safeguard)


def test_block_nft_field_is_none_on_non_mint_blocks():
    RegtestConfig.apply()
    C.HALVING_INTERVAL = 10
    try:
        bc = Blockchain(testnet=True)
        w  = Wallet("miner")
        for _ in range(9):
            bc.submit_block(mine_instant(bc, w.address))
        # era0 (interval=1) is still in effect, so everything mints for now.
        # Moving into era1, interval=8 (not >10 -- with HALVING=10, era1's
        # interval works out to 8, which is less than 10, so some blocks
        # get skipped)
        blk10 = mine_instant(bc, w.address)   # index=10 -> era1 starts, mints
        bc.submit_block(blk10)
        assert blk10.nft is not None

        blk11 = mine_instant(bc, w.address)   # index=11, era1 offset=1 -> doesn't mint
        bc.submit_block(blk11)
        assert blk11.nft is None
    finally:
        C.HALVING_INTERVAL = 210_000
