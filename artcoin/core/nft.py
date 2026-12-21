"""ArtCoin -- ArtNFT: metadata, merge, mining license, deflationary burn"""

import hashlib, time
import sys
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Tuple

from .units import ARTOSHI

RARITY_ORDER = ["Common","Uncommon","Rare","Epic","Legendary","Mythic"]

# Validator boost of one NFT by rarity (percent). A validator locks 10 NFTs, so
# ten Mythic NFTs give the maximum boost of 10 x 50 = +500%; the boost falls with
# every step down the rarity ladder. core/poaw.py's RARITY_TABLE mints with the
# same numbers (test_nft.py checks they agree).
RARITY_BOOST = {"Common": 5, "Uncommon": 15, "Rare": 25,
                "Epic": 35, "Legendary": 40, "Mythic": 50}
MAX_VALIDATOR_BOOST_PCT = 10 * RARITY_BOOST["Mythic"]     # 500

# Merge rule: X source NFTs -> 1 of the next rarity
MERGE_RULES = {
    "Common":    10,
    "Uncommon":  5,
    "Rare":      3,
    "Epic":      2,
    "Legendary": 2,
}

# Fee required to merge (int artoshi -- , used to be float ART)
MERGE_FEE = {
    "Common":    10  * ARTOSHI,
    "Uncommon":  25  * ARTOSHI,
    "Rare":      60  * ARTOSHI,
    "Epic":      150 * ARTOSHI,
    "Legendary": 400 * ARTOSHI,
}


_SLOTS = {"slots": True} if sys.version_info >= (3, 10) else {}    # Python 3.9: plain dataclass


@dataclass(**_SLOTS)          # 60,000 NFTs on testnet: no per-instance __dict__
class ArtNFT:
    nft_id:         str
    block_idx:      int
    block_height:   int             # verifiable on-chain
    miner:          str             # ART1... address -- provenance
    art_score:      float
    art_hash:       str             # pixel art pattern (block hash)
    symmetry_score: float           # unique visual signature
    entropy_score:  float
    era:            int
    rarity:         str
    boost_pct:      int
    owner:          str
    generation:     int   = 0       # 0=mint, 1=1st merge, 2=2nd merge...
    parent_nft_ids: List[str] = field(default_factory=list)
    burned_count:   int   = 0       # count of NFTs burned by merges
    timestamp:      float = field(default_factory=time.time)
    staked_to:      str   = ""
    mint_timestamp: float = field(default_factory=time.time)

    @classmethod
    def create(cls, block_hash: str, block_idx: int, miner: str,
               art_score: float, era: int, rarity: str, boost_pct: int,
               symmetry: float = 0.0, entropy: float = 0.0,
               timestamp: Optional[int] = None, art_hash: Optional[str] = None) -> "ArtNFT":
        """
        `timestamp` (a block's own timestamp) is now an explicit
        argument instead of defaulting to wall-clock time.time(). Every
        node that independently validates the same block must derive the
        exact same NFT record from it -- a wall-clock default meant two
        honest nodes processing the identical block ended up with two
        different NFT.timestamp values, silently diverging their state.
        """
        nft_id = hashlib.sha256(
            f"NFT:{block_hash}:{block_idx}".encode()).hexdigest()
        ts = int(timestamp) if timestamp is not None else int(time.time())
        return cls(
            nft_id=nft_id, block_idx=block_idx, block_height=block_idx,
            miner=miner, art_score=art_score, art_hash=art_hash or block_hash,   # the art seed (rules v14)
            symmetry_score=round(symmetry, 4), entropy_score=round(entropy, 4),
            era=era, rarity=rarity, boost_pct=boost_pct, owner=miner,
            timestamp=ts, mint_timestamp=ts)

    @classmethod
    def create_merged(cls, parent_nfts: List["ArtNFT"],
                      new_rarity: str, new_boost: int,
                      owner: str, seed: Optional[str] = None,
                      timestamp: Optional[int] = None) -> "ArtNFT":
        """Create a new NFT from a merge.

        `seed` (the merge transaction's hash) and `timestamp` (the block's)
        make the result a pure function of the chain: every node that applies
        the same merge creates the identical NFT. Without a seed the old
        random/wall-clock behaviour is kept for stand-alone callers."""
        parent_ids = [n.nft_id for n in parent_nfts]
        combined   = "".join(sorted(parent_ids))
        if seed is not None:
            nft_id = hashlib.sha256(f"MERGE:{combined}:{seed}".encode()).hexdigest()
        else:
            import os as _os
            # adds os.urandom to protect against float-precision collisions
            _salt  = _os.urandom(8).hex()
            nft_id = hashlib.sha256(
                f"MERGE:{combined}:{time.time()}:{_salt}".encode()).hexdigest()
        # Average of the parents' scores + increment generation
        # averages in exact integer ten-thousandths (half-up), not float division
        def _avg(vals):
            q = [int(round(v * 10_000)) for v in vals]
            return ((2 * sum(q) + len(q)) // (2 * len(q))) / 10_000
        avg_score   = _avg([n.art_score for n in parent_nfts])
        avg_sym     = _avg([n.symmetry_score for n in parent_nfts])
        avg_ent     = _avg([n.entropy_score  for n in parent_nfts])
        max_gen     = max(n.generation for n in parent_nfts)
        max_era     = max(n.era for n in parent_nfts)
        total_burned= sum(n.burned_count + 1 for n in parent_nfts)
        # The original miner's name (the oldest parent)
        oldest_miner = min(parent_nfts, key=lambda n: n.block_idx).miner
        oldest_hash  = min(parent_nfts, key=lambda n: n.block_idx).art_hash
        return cls(
            nft_id=nft_id, block_idx=0, block_height=0,
            miner=oldest_miner, art_score=round(avg_score, 4),
            art_hash=oldest_hash,
            symmetry_score=round(avg_sym, 4), entropy_score=round(avg_ent, 4),
            era=max_era, rarity=new_rarity, boost_pct=new_boost,
            owner=owner, generation=max_gen + 1,
            parent_nft_ids=parent_ids, burned_count=total_burned,
            **({"timestamp": int(timestamp), "mint_timestamp": int(timestamp)}
               if timestamp is not None else {}))

    def next_rarity(self) -> Optional[str]:
        if self.rarity not in MERGE_RULES: return None
        idx = RARITY_ORDER.index(self.rarity)
        return RARITY_ORDER[idx + 1] if idx + 1 < len(RARITY_ORDER) else None

    def merge_count_needed(self) -> int:
        return MERGE_RULES.get(self.rarity, 0)

    def merge_fee(self) -> int:
        return MERGE_FEE.get(self.rarity, 0)

    def rarity_color(self) -> str:
        return {"Mythic":"#FF4DFF","Legendary":"#FFD700","Epic":"#9B59B6",
                "Rare":"#3498DB","Uncommon":"#2ECC71","Common":"#95A5A6"
                }.get(self.rarity, "#95A5A6")

    def is_mining_license(self) -> bool:
        """Mining license: any unstaked NFT"""
        return self.staked_to == ""

    def provenance_string(self) -> str:
        """On-chain verifiable provenance"""
        if self.generation == 0:
            return (f"Minted at block #{self.block_height} "
                    f"by {self.miner[:20]}... | "
                    f"Pattern: {self.art_hash[:12]}...")
        return (f"Gen-{self.generation} merge | "
                f"Parents: {len(self.parent_nft_ids)} | "
                f"Burned: {self.burned_count} NFTs | "
                f"Origin miner: {self.miner[:20]}...")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ArtNFT":
        fields = cls.__dataclass_fields__
        kw = {k: d[k] for k in d if k in fields}
        for k in ("owner", "miner", "rarity", "staked_to"):   # a few thousand distinct values over 60,000 records: one copy each
            if isinstance(kw.get(k), str):
                kw[k] = sys.intern(kw[k])
        return cls(**kw)


# -- snapshot form (release64) -----------------------------------------------------------------------------------------
# A snapshot (and every reorg anchor) used to hold one json object per NFT, field names included: 41 MB for 60,000 NFTs
# on testnet. Rows under one field list are about a third smaller. nfts_from_snapshot() reads both forms.

def nfts_to_snapshot(nfts: dict) -> dict:
    fields = list(ArtNFT.__dataclass_fields__)
    return {"_fields": fields, "_rows": [[k] + [getattr(n, f) for f in fields] for k, n in nfts.items()]}


def nfts_from_snapshot(d) -> dict:
    out = {}
    if not d:
        return out
    if "_fields" in d:
        fields = d["_fields"]
        for row in d["_rows"]:
            key = row[0]
            nft = ArtNFT.from_dict(dict(zip(fields, row[1:])))
            if nft.nft_id == key:
                nft.nft_id = key                      # one string for the key and the id
            out[key] = nft
        return out
    for k, v in d.items():
        nft = ArtNFT.from_dict(v)
        if nft.nft_id == k:
            nft.nft_id = k
        out[k] = nft
    return out

