"""ArtCoin — Core data models: Block, Transaction, merkle_root

amount/fee/timestamp are now plain ints (artoshi / unix seconds).
No float ever enters tx_hash() or Block.compute_hash() -- this is what makes
independently-run nodes compute byte-identical hashes for the same data.
"""

import hashlib, json, sys, time
from dataclasses import dataclass, field, asdict
from typing import List, Optional, Dict, Any

from .constants import MIN_TX_FEE, FEE_PER_BYTE

# Transactions that a USER signs and that pay a fee to the miner: plain
# transfers plus every state-changing action (see core/actions.py). Their
# effect on NFT ownership, the validator registry, staking and governance is
# applied by the block state transition, identically on every node.
# Native assets (docs/21-assets.md): tokens, NFT collections, marketplace, auctions, order book and AMM pools.
SHIELD_ACTION_TYPES = ("shield_deposit", "shield_withdraw")      # docs/22-shield-pool.md (own activation height)
SPOOL_ACTION_TYPES = ("spool_deposit", "spool_withdraw", "spool_transfer")        # docs/24-shielded-staking.md
ASSET_ACTION_TYPES = SHIELD_ACTION_TYPES + SPOOL_ACTION_TYPES + (
    "token_create", "token_transfer", "token_mint", "token_burn",
    "collection_create", "item_mint", "item_transfer", "item_burn",
    "listing_create", "listing_cancel", "listing_buy",
    "auction_create", "auction_bid", "auction_settle", "auction_cancel",
    "order_place", "order_cancel",
    "pool_create", "pool_add", "pool_remove", "pool_swap",
    "collection_sale", "public_mint", "item_mint_batch", "item_transfer_batch", "token_multisend",
    "name_register", "name_renew", "name_transfer", "name_set_primary",
    "msig_create", "msig_deposit", "msig_propose", "msig_approve", "msig_cancel",
    "lock_create", "lock_claim", "htlc_create", "htlc_claim", "htlc_refund", "art_multisend",
    "token_fair_create", "token_fair_mint", "token_fair_close", "token_fair_unlock",
)
# batch actions may carry a longer memo (C.MAX_BATCH_MEMO instead of actions.MAX_ACTION_MEMO)
BATCH_ACTION_TYPES = ("item_mint_batch", "item_transfer_batch", "token_multisend", "art_multisend")
ACTION_TYPES = ("nft_transfer", "nft_merge", "validator_register",
                "validator_set_name", "validator_exit", "validator_commission", "validator_slash",
                "stake", "unstake", "claim", "gov_propose", "gov_vote") + ASSET_ACTION_TYPES
FEE_TYPES = ("transfer",) + ACTION_TYPES


# -- Merkle root ---------------------------------------------------------------

def merkle_root(tx_hashes: List[str]) -> str:
    """A Bitcoin-style Merkle root"""
    if not tx_hashes:
        return "0" * 64
    layer = list(tx_hashes)
    while len(layer) > 1:
        if len(layer) % 2 == 1:
            layer.append(layer[-1])   # odd count -> duplicate the last one
        layer = [
            hashlib.sha256((layer[i] + layer[i+1]).encode()).hexdigest()
            for i in range(0, len(layer), 2)
        ]
    return layer[0]


def _int_timestamp() -> int:
    """Consensus timestamps are always whole unix seconds -- never float."""
    return int(time.time())


# -- Integer fields ----------------------------------------------------------------
# Consensus integers are JSON integers that fit a signed 128-bit number, nothing else (the Rust core reads them as i128). Python
# accepted 4.0, "5", true, null or a 400-digit number where the Rust node refused the block, and a block with index 4.0 even
# stopped half-way through being applied (review of release77).
_I128 = 1 << 127


def int_problem(obj, names) -> Optional[str]:
    """None if every named field of `obj` (an object or a dict) is an integer in the i128 range, else a message."""
    for name in names:
        v = obj.get(name) if isinstance(obj, dict) else getattr(obj, name)
        if type(v) is not int or not -_I128 <= v < _I128:
            return f"Field {name} must be an integer"
    return None


TX_INTS = ("amount", "fee", "nonce", "timestamp")
BLOCK_INTS = ("index", "timestamp", "nonce", "difficulty")


# -- Transaction -----------------------------------------------------------------

@dataclass
class Transaction:
    sender:     str
    recipient:  str
    amount:     int           # artoshi (1 ART = 100,000,000 artoshi)
    fee:        int           # artoshi
    nonce:      int
    timestamp:  int           = field(default_factory=_int_timestamp)
    tx_type:    str           = "transfer"
    memo:       str           = ""
    signature:  str           = ""
    public_key: str           = ""
    chain_id:   str           = ""      # replay attack protection

    # tx_type values:
    #   transfer        -- an ordinary transfer
    #   coinbase        -- mining reward
    #   stake           -- staking to a validator
    #   unstake_release -- unbonding-finished withdrawal
    #   staker_reward   -- a staker's reward
    #   validator_reg   -- validator registration (burn)
    #   nft_transfer    -- transferring an NFT
    #   nft_merge_fee   -- NFT merge fee

    def __post_init__(self):
        # Guard against float creeping into consensus data
        self.amount    = int(self.amount)
        self.fee       = int(self.fee)
        self.nonce     = int(self.nonce)
        self.timestamp = int(self.timestamp)

    def text_problem(self) -> Optional[str]:
        """None if every text field can be hashed (valid UTF-8), else a message.

        A lone surrogate such as "\\ud800" is a valid JSON escape but cannot be
        encoded as UTF-8, so tx_hash() used to raise UnicodeEncodeError deep
        inside add_transaction / submit_block. Reject such a tx up front."""
        for name in ("sender", "recipient", "tx_type", "memo", "signature",
                     "public_key", "chain_id"):
            v = getattr(self, name)
            if not isinstance(v, str):
                return f"Field {name} must be text"
            try:
                v.encode("utf-8")
            except UnicodeError:
                return f"Field {name} is not valid UTF-8 text"
        return None

    def signing_payload(self) -> bytes:
        """Canonical bytes that tx_hash() hashes (and therefore what is signed).

        (B2) the old format was a bare string concatenation
        (f"{sender}{recipient}{amount}{fee}..."), so the boundary between two
        neighbouring fields was ambiguous: amount=123456789,fee=15000 and
        amount=1234567891,fee=5000 produced the SAME hash, i.e. the SAME
        signature stayed valid after a relay moved value between fields.

        New format: a JSON array with a fixed field order and an explicit
        version tag, compact separators, UTF-8 (no ASCII escaping). Every
        field is delimited and typed, so no two different transactions can
        share a payload. The wallet JS must produce byte-identical output:
        see docs/TX_HASH_SPEC.md (JSON.stringify([...]) is identical for the
        values used here; amounts stay below 2^53).
        """
        fields = ["artcoin-tx-v2", self.sender, self.recipient,
                  int(self.amount), int(self.fee), int(self.nonce),
                  int(self.timestamp), self.tx_type, self.memo, self.chain_id]
        return json.dumps(fields, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")

    def tx_hash(self) -> str:
        return hashlib.sha256(self.signing_payload()).hexdigest()

    def size_bytes(self) -> int:
        """Approximate byte size (for fee calculation)"""
        base = 200
        base += len(self.memo.encode())
        base += len(self.signature) // 2 if self.signature else 0
        base += len(self.public_key) // 2 if self.public_key else 0
        return base

    def wire_size(self) -> int:
        """EXACT bytes this transaction takes inside a block's JSON (what MAX_BLOCK_BYTES is measured on): the
        `size_bytes()` estimate used for fees is ~40% too small, so filling a block by it produced blocks the node itself
        refused as "too large" (audit #1). +2 for the ", " between transactions."""
        import json as _json
        return len(_json.dumps(self.to_dict()).encode()) + 2

    def calc_min_fee(self) -> int:
        """The minimum fee required for this tx (int artoshi)"""
        return max(self.size_bytes() * FEE_PER_BYTE, MIN_TX_FEE)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Transaction":
        fields = set(cls.__dataclass_fields__)
        bad = int_problem(d, [k for k in TX_INTS if k in d])
        if bad:
            raise ValueError(bad)
        return cls(**{k: d[k] for k in d if k in fields})


# -- Block -------------------------------------------------------------------

@dataclass
class Block:
    index:         int
    transactions:  List[Transaction]
    previous_hash: str
    timestamp:     int            # unix seconds -- int, never float
    nonce:         int
    miner:         str
    difficulty:    int
    merkle_root:   str
    hash:          str           = ""
    art_score:     Dict          = field(default_factory=dict)
    nft:           Optional[Dict] = None

    def __post_init__(self):
        self.timestamp = int(self.timestamp)

    def compute_hash(self) -> str:
        header = {
            "index":         self.index,
            "previous_hash": self.previous_hash,
            "merkle_root":   self.merkle_root,
            "timestamp":     self.timestamp,
            "nonce":         self.nonce,
            "miner":         self.miner,
            "difficulty":    self.difficulty,
        }
        raw = json.dumps(header, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    def total_fees(self) -> int:
        return sum(
            tx.fee for tx in self.transactions
            if tx.tx_type in FEE_TYPES
        )

    def consensus_size(self) -> int:
        """Bytes that MAX_BLOCK_BYTES limits: the block's JSON WITHOUT its display data (art_score, nft), which every node
        computes itself after accepting the block. Counting it made the size depend on who sent the block: one of exactly
        1,000,000 bytes was accepted when mined, grew by ~900 bytes, and was then refused by every node that synced or
        replayed it (review of release77). The Rust core measures the same text (codec::block_to_json)."""
        d = {**self.to_dict(), "art_score": {}, "nft": None}
        return len(json.dumps(d).encode())

    def body_problem(self) -> Optional[str]:
        """What binds the transactions to the header, checked without any chain state: the merkle root, and no transaction
        twice (duplicating the last one keeps the merkle root: CVE-2012-2459). None = this is the body the hash commits to."""
        hashes = [tx.tx_hash() for tx in self.transactions]
        if len(set(hashes)) != len(hashes):
            return "Duplicate transaction in block"
        if self.merkle_root != merkle_root(hashes):
            return "Invalid merkle root"
        return None

    def to_dict(self) -> dict:
        return {
            "index":         self.index,
            "transactions":  [tx.to_dict() for tx in self.transactions],
            "previous_hash": self.previous_hash,
            "timestamp":     self.timestamp,
            "nonce":         self.nonce,
            "miner":         self.miner,
            "difficulty":    self.difficulty,
            "merkle_root":   self.merkle_root,
            "hash":          self.hash,
            "art_score":     self.art_score,
            "nft":           self.nft,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Block":
        bad = int_problem(d, BLOCK_INTS)
        if bad:
            raise ValueError(bad)
        txs = [Transaction.from_dict(t) for t in d.get("transactions", [])]
        return cls(
            index         = d["index"],
            transactions  = txs,
            previous_hash = d["previous_hash"],
            timestamp     = d["timestamp"],
            nonce         = d["nonce"],
            miner         = d["miner"],
            difficulty    = d["difficulty"],
            merkle_root   = d["merkle_root"],
            hash          = d.get("hash", ""),
            art_score     = d.get("art_score", {}),
            nft           = d.get("nft"),
        )


# -- Cold blocks (release65) ---------------------------------------------------------------------------------------------

class ColdBlock:
    """A block below the hot window (Blockchain.HOT_BLOCKS): its header stays in memory, its body (transactions, art
    score, NFT) is read back from the database when something asks for it. Every block used to stay whole in memory:
    on testnet, 60,000 blocks (199 MB of json) took about 300 MB of a 1 GB seed and grew with every block.

    Reading any attribute that is not part of the header loads the whole block (`load(height, hash)`, cached by the
    chain), so code that walks old blocks still works -- only more slowly, which is why the walks that run on every
    request use indexes or the header instead."""

    HEADER = ("index", "previous_hash", "timestamp", "nonce", "miner", "difficulty", "merkle_root", "hash")
    __slots__ = HEADER + ("_load",)

    def __init__(self, blk, load, prev=None):
        for f in self.HEADER:
            object.__setattr__(self, f, getattr(blk, f))
        object.__setattr__(self, "miner", sys.intern(blk.miner))                 # a handful of miners: one string each
        if prev is not None and prev.hash == blk.previous_hash:
            object.__setattr__(self, "previous_hash", prev.hash)                  # the parent's own string, not a copy
        object.__setattr__(self, "_load", load)

    def full(self) -> "Block":
        return self._load(self.index, self.hash)

    def __getattr__(self, name):                  # only for names that are not slots: the body and Block's methods
        if name.startswith("__") or name == "_load":
            raise AttributeError(name)
        return getattr(self.full(), name)

    def __setattr__(self, name, value):
        raise AttributeError(f"block #{self.index} is cold (read-only); change it through the chain")

    def compute_hash(self) -> str:
        return Block.compute_hash(self)

    def __eq__(self, other):
        return isinstance(other, (Block, ColdBlock)) and other.hash == self.hash and other.index == self.index

    __hash__ = None

    def __repr__(self):
        return f"ColdBlock(#{self.index} {self.hash[:12]})"

