"""ArtCoin -- NFT operations: merge, burn, mining license check"""

import threading
from typing import List, Tuple, Dict
from .nft import ArtNFT, MERGE_RULES, MERGE_FEE, RARITY_ORDER, RARITY_BOOST
from .units import artoshi_to_str

# Thread-safe merge lock -- reentrancy protection
_merge_lock = threading.Lock()


def validate_merge(nfts: List[ArtNFT], owner: str,
                   balance: int) -> Tuple[bool, str]:
    """Check whether a merge is possible"""
    if not nfts:
        return False, "No NFTs"

    rarity = nfts[0].rarity
    if not all(n.rarity == rarity for n in nfts):
        return False, "All NFTs must be the same rarity"

    needed = MERGE_RULES.get(rarity, 0)
    if needed == 0:
        return False, f"{rarity} cannot be merged (top rarity)"
    if len(nfts) != needed:
        return False, f"{rarity} merge needs {needed} NFTs (have {len(nfts)})"

    for n in nfts:
        if n.owner != owner:
            return False, f"NFT {n.nft_id[:12]}... is not your property"
        if n.staked_to:
            return False, f"NFT {n.nft_id[:12]}... is staked -- unstake it first"

    fee = MERGE_FEE.get(rarity, 0)
    if balance < fee:
        return False, (f"Insufficient ART: {artoshi_to_str(balance)} < "
                       f"{artoshi_to_str(fee)} (merge fee)")

    return True, "ok"


def execute_merge(nfts: List[ArtNFT], owner: str,
                  nft_store: Dict[str, ArtNFT],
                  seed=None, timestamp=None) -> Tuple[bool, str, ArtNFT]:
    """Perform the merge, creating a new NFT and burning the source ones (thread-safe)"""
    with _merge_lock:
        # Reentrancy check: whether a source NFT was already destroyed by a concurrent merge
        for n in nfts:
            if n.nft_id not in nft_store:
                return False, f"NFT {n.nft_id[:12]}... was already merged", None
        return _execute_merge_unsafe(nfts, owner, nft_store, seed, timestamp)


def _execute_merge_unsafe(nfts: List[ArtNFT], owner: str,
                           nft_store: Dict[str, ArtNFT],
                           seed=None, timestamp=None) -> Tuple[bool, str, ArtNFT]:
    """Called while the lock is held"""
    rarity  = nfts[0].rarity
    idx     = RARITY_ORDER.index(rarity)
    new_rar = RARITY_ORDER[idx + 1]

    # Boost calculation (new rarity's standard boost)
    new_boost = RARITY_BOOST.get(new_rar, 5)

    # Create the new NFT
    merged = ArtNFT.create_merged(nfts, new_rar, new_boost, owner,
                                  seed=seed, timestamp=timestamp)

    # Burn the source NFTs
    for n in nfts:
        if n.nft_id in nft_store:
            del nft_store[n.nft_id]

    nft_store[merged.nft_id] = merged
    return True, f"{len(nfts)}x {rarity} -> 1x {new_rar} (Gen-{merged.generation})", merged


def check_mining_license(owner: str, nft_store: Dict[str, ArtNFT]) -> Tuple[bool, str]:
    """Whether an NFT license exists to mine"""
    owned = [n for n in nft_store.values()
             if n.owner == owner and not n.staked_to]
    if not owned:
        return False, "No mining license (must hold 1 NFT)"
    return True, f"License OK ({owned[0].rarity} NFT)"


def get_merge_options(owner: str,
                      nft_store: Dict[str, ArtNFT]) -> List[dict]:
    """Show the user's available merge options"""
    from collections import Counter
    owned = [n for n in nft_store.values()
             if n.owner == owner and not n.staked_to]
    counts = Counter(n.rarity for n in owned)
    options = []
    for rarity, needed in MERGE_RULES.items():
        have = counts.get(rarity, 0)
        if have >= needed:
            idx     = RARITY_ORDER.index(rarity)
            new_rar = RARITY_ORDER[idx + 1]
            options.append({
                "from_rarity":  rarity,
                "to_rarity":    new_rar,
                "needed":       needed,
                "have":         have,
                "can_merge":    have // needed,
                "fee":          MERGE_FEE[rarity],
            })
    return options
