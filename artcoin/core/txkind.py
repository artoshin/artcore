"""Address-page kinds of transaction types (the explorer's filter). Kept in core: the address index stores each entry's
kind, so a page can count and filter an address' transactions without reading their blocks (release65)."""

TX_KINDS = ("all", "art", "token", "nft", "names", "validator", "mining", "other")
_KIND_OF = {"transfer": "art", "art_multisend": "art", "coinbase": "mining",
            "nft_transfer": "nft", "nft_merge": "nft", "nft_merge_fee": "nft", "public_mint": "nft",
            "collection_sale": "nft", "stake": "validator", "unstake": "validator", "claim": "validator",
            "attestation": "validator", "ilock": "validator", "unstake_release": "validator",
            "staker_reward": "validator", "validator_reward": "validator", "validator_reg": "validator"}
_KIND_PREFIX = (("token_", "token"), ("pool_", "token"), ("order_", "token"), ("collection_", "nft"),
                ("item_", "nft"), ("listing_", "nft"), ("auction_", "nft"), ("name_", "names"),
                ("validator_", "validator"))


def tx_kind(tx_type: str) -> str:
    """The address-page kind of a transaction type: art, token, nft, names, validator, mining or other."""
    k = _KIND_OF.get(tx_type)
    if k:
        return k
    for pre, k in _KIND_PREFIX:
        if tx_type.startswith(pre):
            return k
    return "other"


KIND_CODE = {k: i for i, k in enumerate(TX_KINDS) if k != "all"}      # 1..7 (0 = not recorded)
CODE_KIND = {i: k for k, i in KIND_CODE.items()}

