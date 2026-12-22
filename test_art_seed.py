"""Rules v14 (issue #2): a block's art is drawn from sha256(block hash). A mined hash starts with as many zero digits as the
difficulty demands; drawn from the hash itself, those zeros made the rare grades many times more common as the difficulty
rose (16 leading zeros: Mythic ~14x). The Rust twin is poaw::art_seed (artcoin-rs/consensus/src/poaw.rs)."""
import collections
import hashlib
import os

from artcoin.core import constants as C
from artcoin.core.blockchain import Blockchain
from artcoin.core.poaw import aesthetic_score, aesthetic_score_q, art_seed, nft_rarity_q
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet

H = "000001a8159fac9667197ec32d8529ff7b9bb555d688dbb9920bffbc4258af73"


def test_seed_is_sha256_of_the_hash_bytes_from_the_activation_height(monkeypatch):
    monkeypatch.setattr(C, "ART_SEED_HEIGHT", 47_000)
    seed = art_seed(H, 47_000)
    assert seed == hashlib.sha256(bytes.fromhex(H)).hexdigest() == "8b9e6ae0aea5e05d798e5132d0e3d24b6eb8fc0c49d12f894edea15287c4ee93"
    assert aesthetic_score_q(seed) == (664, 10000, 9870, 6503, 6474)          # same numbers in the Rust test
    assert art_seed(H, 46_999) == H
    assert art_seed("not hex", 50_000) == "not hex"


def test_testnet_and_mainnet_heights():
    from artcoin.core import consensus_params
    assert "ART_SEED_HEIGHT" in consensus_params.export_dict()
    src = open(os.path.join(os.path.dirname(__file__), "artcoin", "core", "testnet.py")).read()
    assert "ART_SEED_HEIGHT" not in src                       # testnet 4: from the genesis, the mainnet value


def _rarity(z, n):
    c = collections.Counter()
    for _ in range(n):
        h = "0" * z + hashlib.sha256(os.urandom(16)).hexdigest()[z:]
        c[nft_rarity_q(aesthetic_score_q(art_seed(h, 10))[4], 0)[0]] += 1
    return c


def test_rarity_no_longer_drifts_with_the_difficulty(monkeypatch):
    monkeypatch.setattr(C, "ART_SEED_HEIGHT", 0)
    n = 6000
    easy, hard = _rarity(0, n), _rarity(16, n)
    rare = lambda c: (c["Epic"] + c["Legendary"] + c["Mythic"]) / n        # ~6% by the table
    assert abs(rare(easy) - rare(hard)) < 0.02, (easy, hard)
    assert 0.035 < rare(hard) < 0.09
    # the old rule, for the record: the same hard hashes drawn directly are far rarer-heavy
    old = collections.Counter(nft_rarity_q(aesthetic_score_q("0" * 16 + hashlib.sha256(os.urandom(16)).hexdigest()[16:])[4], 0)[0]
                              for _ in range(n))
    assert (old["Epic"] + old["Legendary"] + old["Mythic"]) / n > 0.12


def test_blocks_and_nfts_carry_the_seed():
    RegtestConfig.apply()
    assert C.ART_SEED_HEIGHT == 1
    bc, w = Blockchain(testnet=True), Wallet("seed-miner")
    for _ in range(3):
        b = mine_instant(bc, w.address)
        ok, msg = bc.submit_block(b)
        assert ok, msg
    blk = bc.chain[-1]
    seed = hashlib.sha256(bytes.fromhex(blk.hash)).hexdigest()
    assert blk.art_score["art_hash"] == seed
    assert blk.art_score["total"] == aesthetic_score(seed)["total"]
    if blk.nft:
        assert blk.nft["art_hash"] == seed
        assert bc.nfts[blk.nft["nft_id"]].art_hash == seed
        assert blk.nft["nft_id"] == hashlib.sha256(f"NFT:{blk.hash}:{blk.index}".encode()).hexdigest()   # id unchanged
