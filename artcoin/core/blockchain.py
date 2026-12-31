"""ArtCoin — Blockchain core"""
import hashlib, json, time, math, threading
import os as _os
from collections import defaultdict, deque, OrderedDict
from typing import List, Dict, Tuple, Optional

from . import constants as C
from ..version import VERSION
# constants are accessed as C.NAME (module attribute), never bound as
# bare local names. TestnetConfig.apply() mutates the `constants` module's
# attributes at runtime; a `from .constants import C.BLOCK_REWARD` bare-name
# import would freeze the *original* value into this module's namespace at
# import time, silently ignoring any later testnet override.
from .units import artoshi_to_str, artoshi_to_art, art_to_artoshi
from .models import Block, ColdBlock, Transaction, merkle_root, FEE_TYPES, ACTION_TYPES, int_problem, BLOCK_INTS, TX_INTS
from . import actions as _actions
from .difficulty import (
    compact_to_target, target_to_compact, initial_target, asert_target,
    stall_eased_target, max_target, difficulty_bits, block_work,
)
from .nft import ArtNFT, nfts_from_snapshot, nfts_to_snapshot
from .txkind import tx_kind, KIND_CODE, CODE_KIND
from .assets import AssetState
from .poaw import aesthetic_score, meets_difficulty, nft_rarity_q
from .utxo import UTXOSet
from .fee_market import FeeMarket
from .mempool import Mempool
from .finality import confirm_status, get_confirmation_level
from .security import (
    validate_timestamp, get_last_n_timestamps, min_next_timestamp,
    CheckpointManager, verify_coinbase_amount,
    detect_selfish_mining,
)
from ..validator.registry import ValidatorRegistry
from ..governance.proposals import Governance
from ..pool.mining_pool import MiningPool


import functools as _functools

def _mutates_state(fn):
    """Marks a method that changes snapshot state OUTSIDE of block processing
    (governance, validator registry, mining pool, NFT transfers...). Such
    changes are not reproducible by replaying blocks, so the next block commit
    must write a state snapshot even if it is not a SNAPSHOT_INTERVAL boundary
    (same durability as before: persisted together with the next block)."""
    @_functools.wraps(fn)
    def wrapper(self, *a, **k):
        self._state_dirty = True
        return fn(self, *a, **k)
    return wrapper


# -- Transaction classes -------------------------------------------------------
#   transfer / ACTION_TYPES  user-signed, fully verified inside the block; the
#                            actions change NFT ownership, the validator
#                            registry, stakes and governance through the block
#                            state transition (core/actions.py)
#   coinbase                 the block reward (exactly one, always first)
#   attestation              a validator node's signed "I saw block <hash>"
# There are no node-issued transactions any more: every state change is signed
# by its owner and applied identically by every node.
# "attestation": a validator node's signed statement "I saw block <hash> at
# height <n>". Signed with the validator's own key, so it is verified inside the
# block like a transfer; it moves no money (amount = fee = 0). It counts toward
# the validator's uptime in the epoch that contains block <n>.
ATTEST_TYPE       = "attestation"
ATTEST_NEW        = "Attestation accepted"        # relayed to peers
ATTEST_KNOWN      = "Attestation already known"   # not relayed
USER_TYPES        = ("transfer",) + ACTION_TYPES
LEGACY_SYSTEM_TYPES = ("unstake_release", "staker_reward", "validator_reward",
                       "validator_reg", "governance_proposal", "nft_merge_fee")
ZERO_ADDR         = "0" * 64
UNINDEXED_TYPES   = (ATTEST_TYPE, "ilock")    # not in the address / tx-hash indexes (see Blockchain._index_block_txs)
TX_LOOKUP_RECENT  = 2_000                      # blocks find_tx searches for a full hash the index does not have
_REF_BITS, _REF_MASK = 20, (1 << 20) - 1       # address index ref = (height << 20) | (kind << 16) | position in the block
_POS_MASK, _KIND_SHIFT = (1 << 16) - 1, 16      # a 1 MB block holds far fewer than 65,536 transactions
MAX_ORPHANS       = 256


def _payload_receivers(memo: str) -> list:
    """ART1 addresses an action's JSON payload sends something to (every "to" key, nested lists included)."""
    try:
        d = json.loads(memo)
    except (ValueError, TypeError):
        return []
    out, stack = [], [d]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            to = x.get("to")
            if isinstance(to, str) and to.startswith("ART1") and to not in out:
                out.append(to)
            stack.extend(v for v in x.values() if isinstance(v, (dict, list)))
        elif isinstance(x, list):
            stack.extend(v for v in x if isinstance(v, (dict, list)))
    return out


class Blockchain:
    _state_dirty = False   # see _mutates_state

    # the mempool: a list with indexes (core/mempool.py); anything assigned to it becomes one
    @property
    def pending_tx(self) -> Mempool:
        return self.__dict__["_mempool"]

    @pending_tx.setter
    def pending_tx(self, v) -> None:
        self.__dict__["_mempool"] = v if isinstance(v, Mempool) else Mempool(v)

    # -- the mempool's minimum fee (node policy, not a consensus rule) ------------------------------------------------
    # Up to half full, a transaction needs the normal minimum fee. From 60 % it doubles for every further 10 % (2x, 4x,
    # 8x, 16x) and stops at 32x when full; when the load drains away it falls back at once. A flood of cheap
    # transactions from many addresses gets dearer as it fills the mempool, while the cap keeps fees from running away.
    # Blocks are not affected: a block may hold any valid transaction, whatever its fee.
    MEMPOOL_FEE_FREE_FILL = 0.5
    MEMPOOL_FEE_STEP      = 0.1
    MEMPOOL_FEE_MAX_MULT  = 32

    def mempool_fee_multiplier(self, size: Optional[int] = None) -> int:
        n = len(self.pending_tx) if size is None else size
        fill = n / max(C.MAX_MEMPOOL_SIZE, 1)
        if fill < self.MEMPOOL_FEE_FREE_FILL + self.MEMPOOL_FEE_STEP - 1e-9:
            return 1
        steps = int((fill - self.MEMPOOL_FEE_FREE_FILL) / self.MEMPOOL_FEE_STEP + 1e-9)
        return min(1 << steps, self.MEMPOOL_FEE_MAX_MULT)

    def mempool_min_fee(self, tx: Transaction) -> int:
        """The fee (int artoshi) `tx` needs to enter the mempool right now."""
        return tx.calc_min_fee() * self.mempool_fee_multiplier()

    def __init__(self, testnet: bool = False, prune_blocks: int = C.DEFAULT_PRUNE_BLOCKS,
                db_path: Optional[str] = None):
        if prune_blocks:
            # in-memory pruning (`self.chain = self.chain[keep_from:]`) corrupted the chain -- the next block index, the
            # height and every `chain[index]` lookup are computed from len(self.chain), so after the first prune new blocks were
            # numbered 21, 22, ... under a first block numbered 101. It was off by default (DEFAULT_PRUNE_BLOCKS = 0) and never
            # used; refuse it until pruning is designed properly (docs/17-pruning.md) instead of silently forking the node.
            raise ValueError("block pruning is not supported (it corrupted block indices); use prune_blocks=0")
        self.testnet       = testnet
        self.prune_blocks  = 0
        self.chain: List[Block]            = []
        self.pending_tx: List[Transaction] = []
        # Difficulty (ASERT): `difficulty` is the compact target the NEXT block
        # needs if it arrives on time; `anchor_*` define the schedule.
        self.anchor_target = initial_target()           # int; 0 => PoW disabled (regtest)
        self.anchor_time: Optional[int] = None          # timestamp of block 1
        self.difficulty    = target_to_compact(self.anchor_target)
        self.nfts: Dict[str, ArtNFT]       = {}
        self.account_nonces                = defaultdict(int)
        # Validator attestations. attest_book[h] = validators whose attestation of
        # block h is already in the chain (duplicate guard, window only); the
        # uptime counters live in registry.epochs. attestation_pool = signed
        # attestations waiting for a block (RAM only).
        self.attest_book: Dict[int, set]   = {}
        self.attestation_pool: Dict[tuple, Transaction] = {}
        self.reward_pool   = 0      # int artoshi
        self.orphan_blocks: Dict[str, Block] = {}
        self.side_blocks: Dict[str, Block] = {}     # competing-branch blocks by hash (bounded)
        self.fee_market       = FeeMarket()
        self.registry      = ValidatorRegistry()
        self.governance    = Governance()
        self.assets        = AssetState()        # native tokens, collections, marketplace, order book, pools (core/assets.py)
        self.mining_pool: Optional[MiningPool] = None   # only cmd_pool_start() creates this
        self.utxo          = UTXOSet()
        self.checkpoints   = CheckpointManager()
        # Replay attack protection
        self.confirmed_tx_hashes: set = set()   # set of confirmed TX hashes
        self.chain_id: str = ""                  # derived from the genesis hash
        # O(1) lookup: address → [{tx_hash, block_idx, amount, tx_type}]
        self._tx_index: dict = defaultdict(list)
        self._txh_index: dict = {}          # tx hash -> block index (main chain), for GET /tx/<hash>
        # (Step 3) optional SQLite-backed persistence (see storage.py).
        # `store` stays None unless a db_path is given, so nothing about
        # existing in-memory/JSON-save usage changes for callers who don't
        # opt in.
        self.store = None
        self._create_genesis()
        if db_path:
            from .storage import ChainStore
            self.store = ChainStore(db_path)
            stored_genesis = self.store.genesis_hash()
            if stored_genesis is not None and stored_genesis != self.chain[0].hash:
                self.store.close(); self.store = None
                raise ValueError(f"{db_path} belongs to another chain (stored genesis {stored_genesis[:12]}..., "
                                 f"this network's is {self.chain[0].hash[:12]}...); archive it (tools/restart_testnet.sh)")
            if self.store.tip_height() < 0:
                self.store.append_block(self.chain[0])
                self.store.save_state_snapshot(0, self._state_snapshot_dict())

    # ── Genesis ──────────────────────────────────────────────
    def _create_genesis(self):
        gtx = Transaction(
            sender="0"*64, recipient="ArtCoin_Genesis",
            amount=0, fee=0, nonce=0, timestamp=0, tx_type="coinbase",
            memo=C.TESTNET_GENESIS_MEMO if self.testnet else C.MAINNET_GENESIS_MEMO)
        mr = merkle_root([gtx.tx_hash()])
        g  = Block(index=0, transactions=[gtx], previous_hash="0"*64,
                   timestamp=0, nonce=0, miner="genesis",
                   difficulty=0, merkle_root=mr)
        g.hash      = g.compute_hash()
        g.art_score = self._art_of(g)
        self.chain.append(g)
        self.utxo.process_block(g)
        self.checkpoints.HARDCODED[0] = g.hash
        self._index_block_txs(g)
        # (critical, mainnet launch-blocking) chain_id used to
        # append a RANDOM 4-byte salt (os.urandom(4)) for every non-testnet
        # (i.e. mainnet) node. The genesis block's fields are all fixed
        # constants (amount=0, fee=0, nonce=0, timestamp=0, difficulty=0)
        # -- nothing about it varies by config -- so every mainnet node's
        # genesis *hash* is identical, but each independently-started node
        # got its OWN random chain_id anyway. validate_tx() rejects any tx
        # whose chain_id doesn't match self.chain_id (see below), so two
        # freshly-bootstrapped mainnet nodes could never accept each
        # other's transactions -- this would have silently fragmented
        # mainnet into as many incompatible chain_ids as there were nodes
        # that started from scratch, discovered only once real multi-node
        # testing began. Fixed: the mainnet/testnet distinction is now a
        # FIXED suffix ("main"/"test"), deterministic and identical for
        # every node, exactly like testnet's suffix already was.
        _suffix = "test" if self.testnet else "main"
        self.chain_id = g.hash[:12] + _suffix  # 16 chars, identical on every node

    # ── Properties ───────────────────────────────────────────
    @property
    def last_block(self) -> Block: return self.chain[-1]
    @property
    def _lock(self):
        """One writer at a time (REST threads, P2P, miner). Lazy so objects built
        with cls.__new__ (open_db/load) get one too."""
        lk = self.__dict__.get("_lk")
        if lk is None:
            lk = self.__dict__.setdefault("_lk", __import__("threading").RLock())
        return lk

    @property
    def height(self) -> int: return len(self.chain) - 1

    def era(self, idx=None):
        return (idx if idx is not None else self.height) // C.HALVING_INTERVAL

    def block_reward(self, idx=None) -> int:
        """Int artoshi. Integer floor division -- reproduces Bitcoin-style
        halving exactly, giving identical results on any machine."""
        return C.BLOCK_REWARD // (2 ** self.era(idx))

    def nft_mint_interval(self, era: int) -> int:
        """
        The NFT mint interval doubles (gets rarer) each halving era:
        era0 -> every block (1), era1 -> every 8 blocks, era2 -> 16,
        era3 -> 32, ... General formula: 8 * 2^(era-1) for era>=1.
        Designed so early participants can capture a larger share of the
        NFT supply (same principle as block reward halving, but applied
        to NFTs specifically).
        """
        if era <= 0:
            return 1
        return 8 * (2 ** (era - 1))

    def _nft_should_mint(self, block_index: int, era: int) -> bool:
        """Whether this block should mint an NFT -- each era restarts its own
        offset from 0 (an era's first block always mints)."""
        interval = self.nft_mint_interval(era)
        blocks_into_era = block_index % C.HALVING_INTERVAL
        return blocks_into_era % interval == 0

    def validator_active(self):
        return self.height >= C.VALIDATOR_PHASE_START

    # ── ChainLocks (v4, docs/27-chainlocks.md) ────────────────
    @property
    def locked_height(self) -> int:
        """Highest block of OUR chain that validators with >= 2/3 of the lock weight have attested (0 = none). This node never
        reorganises below it. Node-local fork-choice state (not part of the consensus state hash): it only ever moves up."""
        return int(self.__dict__.get("_locked_height", 0))

    def lock_weights(self) -> Dict[str, int]:
        """{validator: lock weight} of the validators active at our tip, weight = (100 + nft_boost) x bonded stake (own +
        delegated, artoshi), capped by `cap_lock_weights` so no validator counts for more than 30 % (rules v17; before it, and
        with three validators, 1/3). Empty (= no locks, plain proof of work) before the validator phase or with fewer than
        C.CHAINLOCK_MIN_VALIDATORS active validators."""
        w = self._raw_lock_weights()
        if len(w) < C.CHAINLOCK_MIN_VALIDATORS:
            return {}
        return self.cap_lock_weights(w, *self._lock_cap(len(w)))

    def _lock_cap(self, n: int) -> Tuple[int, int]:
        """The cap on one validator's share of the lock weight as (numerator, denominator). 30 %: whichever validator is
        offline, the others hold at least 70 %, more than the 2/3 a lock needs. Three validators cannot all stay below 30 %."""
        return (3, 10) if self.height >= C.RULES_V17_HEIGHT and n >= 4 else (1, 3)

    def _raw_lock_weights(self) -> Dict[str, int]:
        """The uncapped weights of the active, unslashed validators with stake, however few there are."""
        if not self.validator_active():
            return {}
        from .fixed import to_sat
        return {v.address: (100 + int(v.nft_boost)) * to_sat(v.stake)
             for v in self.registry.get_active(self.height) if v.slash_count == 0 and to_sat(v.stake) > 0}

    @staticmethod
    def cap_lock_weights(ws: Dict[str, int], num: int = 1, den: int = 3) -> Dict[str, int]:
        """Cap every weight at c, the largest integer with den*c <= num*sum(min(w, c)): afterwards no validator holds more than
        num/den of the total (1/3 or 3/10), so a lock (> 2/3) always needs at least three validators. Integers only (Rust
        `cap_lock_weights`)."""
        vals = sorted(ws.values(), reverse=True)
        if not vals or den * vals[0] <= num * sum(vals):
            return dict(ws)
        cap = 0
        for k in range(1, (den - 1) // num + 1):        # k = how many of the largest weights get capped
            c = num * sum(vals[k:]) // (den - num * k)
            if vals[k - 1] > c and (k >= len(vals) or vals[k] <= c):
                cap = c
                break
        return {a: min(w, cap) for a, w in ws.items()}

    @staticmethod
    def _locked_in(blocks: list, ws: Dict[str, int], floor: int) -> Optional[Block]:
        """Highest block of the contiguous run `blocks` (oldest first, ending at that branch's tip) that is locked: at least
        CHAINLOCK_DEPTH blocks below the tip and attested, by attestations INCLUDED in the next ATTEST_WINDOW blocks of the
        same run, by validators holding more than 2/3 of the (capped) weight `ws`. Only blocks above `floor` count."""
        total = sum(ws.values())
        if not blocks or total <= 0:
            return None
        top = blocks[-1].index - C.CHAINLOCK_DEPTH
        best = None
        for i, b in enumerate(blocks):
            if b.index > top:
                break
            if b.index <= floor or b.index < 1:
                continue
            signers = {tx.sender for nb in blocks[i + 1:i + 1 + C.ATTEST_WINDOW] for tx in nb.transactions
                       if tx.tx_type == ATTEST_TYPE and tx.nonce == b.index and tx.memo == b.hash}
            if 3 * sum(ws.get(a, 0) for a in signers) > 2 * total:
                best = b
        return best

    # -- the lock weights of recent heights (rules v13: what "the lock formed" is measured against) --------------------
    # [(height, {validator: capped weight})], a new entry only when the weights change; kept for 2 x MAX_REORG_DEPTH
    # blocks. Part of the snapshot (a node that restarts keeps it); not part of the state hash (it is derived from the
    # chain). Used by the "ilock_attest" slashing evidence: a lock counts only if its signers held > 2/3 of the weights
    # at the promise's height -- weights that stake bonded afterwards cannot change.
    LOCKW_KEEP = None            # = 2 * C.MAX_REORG_DEPTH (read at run time: tests change MAX_REORG_DEPTH)

    def _record_lock_weights(self) -> None:
        hist = self.__dict__.setdefault("_lockw_hist", [])
        ws = self.lock_weights()
        h = self.height
        while hist and hist[-1][0] >= h:              # (a block replayed at a height already recorded)
            hist.pop()
        if not hist or hist[-1][1] != ws:
            hist.append((h, dict(ws)))
        keep = 2 * C.MAX_REORG_DEPTH
        base = [e for e in hist if e[0] <= h - keep]
        if len(base) > 1:
            self.__dict__["_lockw_hist"] = base[-1:] + [e for e in hist if e[0] > h - keep]

    def lock_weights_at(self, height: int) -> Optional[Dict[str, int]]:
        """The lock weights right after block `height` (what an ilock signed at that height was measured against), or None
        when this node does not know them (older than its kept history, or recorded before it ran rules v13)."""
        hist = self.__dict__.get("_lockw_hist") or []
        start = self.__dict__.get("_lockw_from", 0)
        if height < start or height > self.height or not hist or hist[0][0] > height:
            return None
        best = None
        for h, ws in hist:
            if h > height:
                break
            best = ws
        return dict(best) if best is not None else None

    def _update_locks(self) -> None:
        """Move locked_height up to the highest block of our chain that `_locked_in` finds locked."""
        ws = self.lock_weights()
        if not ws:
            return
        b = self._locked_in(self.chain[-(C.CHAINLOCK_DEPTH + C.ATTEST_WINDOW + 4):], ws, self.locked_height)
        if b is not None:
            self.__dict__["_locked_height"] = b.index
            self.__dict__["_locked_hash"] = b.hash

    def chainlock_status(self) -> dict:
        ws = self.lock_weights()
        lh = self.locked_height
        raw = self._raw_lock_weights()
        num, den = self._lock_cap(len(raw))
        return {"enabled": bool(ws), "locked_height": lh,
                "locked_hash": self.__dict__.get("_locked_hash") if lh else None,
                "validators": len(ws), "eligible_validators": len(raw), "min_validators": C.CHAINLOCK_MIN_VALIDATORS,
                "total_weight": sum(ws.values()), "quorum": f"more than 2/3 of the lock weight, no validator above {'30 %' if den == 10 else '1/3'}",
                "depth": C.CHAINLOCK_DEPTH,
                "tip": self.height}

    def calc_fee(self, size_bytes=250) -> int:
        return max(size_bytes * C.FEE_PER_BYTE, C.MIN_TX_FEE)

    # ── Balance (UTXO-based O(1)) ────────────────────────────
    def get_balance(self, address: str, at_block: int = None) -> int:
        """Spendable balance (int artoshi) in block `at_block` (default: the next block) = UTXO balance - money minted too recently to
        be spent (coinbase / claim, COINBASE_MATURITY) - locked money (validator stake, delegations, unbonding). Pure function of the
        chain state: unclaimed rewards are NOT counted until a `claim` mints them."""
        if at_block is None:
            at_block = self.height + 1
        bal = self.utxo.get_spendable(address, at_block) - self.registry.locked_of(address)
        return max(bal, 0)

    def get_immature(self, address: str, at_block: int = None) -> int:
        """Minted money of `address` that is still maturing (not yet spendable in `at_block`, default the next block)."""
        return self.utxo.immature(address, self.height + 1 if at_block is None else at_block)

    def _bal_art(self, address: str) -> float:
        """Wraps get_balance() as an ART float for validator/registry.py"""
        return float(artoshi_to_art(self.get_balance(address)))

    def get_nfts(self, address: str) -> List[ArtNFT]:
        return [n for n in self.nfts.values() if n.owner == address]

    def find_tx(self, tx_hash: str):
        """(block, tx) of a confirmed transaction by its full hash or a prefix, or None. A full hash is looked up in
        the index (the entry is checked against the block, so a stale entry after a reorg falls back to the scan);
        a prefix scans the chain from the tip."""
        q = (tx_hash or "").lower()
        if len(q) == 64:
            idx = getattr(self, "_txh_index", {}).get(q)
            if idx is not None and idx < len(self.chain):
                b = self.chain[idx]
                for tx in b.transactions:
                    if tx.tx_hash() == q:
                        return b, tx
            # not indexed: attestations and ilocks are left out of the index (see _index_block_txs), and an entry can be
            # stale for a moment after a reorg. Look through the recent blocks only: a full scan for every unknown hash
            # would let anyone make the node hash the whole chain with one request.
            for b in reversed(self.chain[-min(TX_LOOKUP_RECENT, self.HOT_BLOCKS):]):   # never reads cold blocks
                for tx in b.transactions:
                    if tx.tx_hash() == q:
                        return b, tx
            return None
        # a prefix: the hash index (newest first), then the recent blocks for what it leaves out. It used to scan every
        # block of the chain, and with cold blocks (release65) that meant reading the whole database for one request.
        n = len(self.chain)
        for h in reversed(getattr(self, "_txh_index", {})):
            if h.startswith(q):
                idx = self._txh_index.get(h)
                if idx is not None and idx < n:
                    for tx in self.chain[idx].transactions:
                        if tx.tx_hash() == h:
                            return self.chain[idx], tx
        for b in reversed(self.chain[-min(TX_LOOKUP_RECENT, self.HOT_BLOCKS):]):   # never reads cold blocks
            for tx in b.transactions:
                if tx.tx_hash().startswith(q):
                    return b, tx
        return None

    # The address index keeps ONE small int per (address, transaction): (block height << 20) | position in the block.
    # Everything else is read from the block when a page is shown. A dict per entry (hash, amount, fee, type, time,
    # sender, recipient) cost ~10x more memory, and the index grows with every block.
    def address_tx_refs(self, address: str):
        """The address' transactions as index refs, oldest first (the index's own list: do not change it)."""
        return self._tx_index.get(address, ())

    def tx_ref(self, ref: int):
        """(block, tx) of an index ref, or None when the ref no longer points into the chain."""
        h, pos = ref >> _REF_BITS, ref & _POS_MASK
        if h >= len(self.chain):
            return None
        txs = self.chain[h].transactions
        return (self.chain[h], txs[pos]) if pos < len(txs) else None

    def tx_ref_entry(self, ref: int) -> Optional[dict]:
        bt = self.tx_ref(ref)
        if bt is None:
            return None
        b, tx = bt
        return {"tx_hash": tx.tx_hash(), "block_idx": b.index, "amount": tx.amount, "fee": tx.fee, "tx_type": tx.tx_type,
                "timestamp": tx.timestamp, "sender": tx.sender, "recipient": tx.recipient}

    @staticmethod
    def ref_kind(ref: int) -> Optional[str]:
        """The address-page kind recorded in an index ref (None for a ref without one)."""
        return CODE_KIND.get((ref & _REF_MASK) >> _KIND_SHIFT)

    def ref_in_chain(self, ref: int, n_blocks: Optional[int] = None) -> bool:
        return (ref >> _REF_BITS) < (len(self.chain) if n_blocks is None else n_blocks)

    def get_address_txs(self, address: str, last: Optional[int] = None) -> list:
        """The address' transactions as dicts, oldest first; `last`: only the newest `last` of them."""
        refs = self.address_tx_refs(address)
        if last is not None:
            refs = refs[-last:] if last > 0 else ()
        return [e for e in map(self.tx_ref_entry, refs) if e is not None]

    def _index_block_txs(self, block) -> None:
        """Update the tx index every time a block is confirmed. Attestations and ilocks are not indexed: every validator
        signs every block, so they would be most of the index (and of its memory) while no address history shows them;
        a validator's uptime comes from the registry, and /tx still finds the recent ones (find_tx)."""
        for pos, tx in enumerate(block.transactions):
            if tx.tx_type in UNINDEXED_TYPES:
                continue
            self._txh_index[tx.tx_hash()] = block.index
            entry = (block.index << _REF_BITS) | (KIND_CODE[tx_kind(tx.tx_type)] << _KIND_SHIFT) | pos
            # (a send to oneself used to be listed twice)
            touched = self._touched_addrs(tx)
            for a in touched:
                self._tx_index[a].append(entry)

    # ── TX Validation ─────────────────────────────────────────
    def validate_tx(self, tx: Transaction, _readd: bool = False) -> Tuple[bool, str]:
        with self._lock:
            return self._validate_tx(tx, _readd)

    # -- mempool chaining ------------------------------------------------------
    def _pending_of(self, sender: str) -> list:
        return [t for t in self.pending_tx.of_sender(sender) if t.tx_type in USER_TYPES]

    def next_nonce(self, address: str) -> int:
        """Nonce for the address' NEXT transaction: confirmed nonce, plus every
        unconfirmed transaction it already has in the mempool."""
        with self._lock:
            n = self.account_nonces.get(address, 0)
            for t in self._pending_of(address):
                n = max(n, t.nonce)
            return n + 1

    def _action_allowed(self, sender: str) -> bool:
        """Failed action dry-runs cost the sender nothing but cost us CPU: after
        C.ACTION_FAIL_LIMIT rejected ones in a minute the node stops dry-running
        that sender's actions until the window passes."""
        fails = self.__dict__.setdefault("_action_fails", {})
        now = time.time()
        recent = [t for t in fails.get(sender, ()) if now - t < 60]
        if recent:
            fails[sender] = recent
        else:
            fails.pop(sender, None)
        return len(recent) < C.ACTION_FAIL_LIMIT

    def _note_action_failure(self, sender: str) -> None:
        fails = self.__dict__.setdefault("_action_fails", {})
        if len(fails) > 10_000:
            fails.clear()
        fails.setdefault(sender, []).append(time.time())

    def _validate_tx(self, tx: Transaction, _readd: bool = False) -> Tuple[bool, str]:
        bad = tx.text_problem()
        if bad:
            return False, bad
        if tx.tx_type == "coinbase" or tx.tx_type in LEGACY_SYSTEM_TYPES:
            return False, f"System transaction type '{tx.tx_type}' cannot be submitted by clients"
        if tx.tx_type not in USER_TYPES:
            return False, f"Unknown transaction type: {tx.tx_type!r}"
        if tx.amount < 0 or tx.fee < 0:
            return False, "Negative amount or fee"
        if tx.sender == ZERO_ADDR:
            return False, "Invalid sender"
        if tx.recipient != ZERO_ADDR:
            from .security import is_valid_address
            if not is_valid_address(tx.recipient):
                return False, "Invalid recipient address (format/checksum)"

        # 1. Signature & public key -- checked first (protects against a forged sender)
        if not tx.signature or not tx.public_key:
            return False, "Signature and public key required"

        # Public key → address binding + signature, with the scheme the sender's address names (core/sigscheme.py;
        # ART1 = ECDSA/secp256k1 via coincurve/libsecp256k1, ART2 reserved for post-quantum)
        from .sigscheme import verify_sender, FORMAT, MISMATCH, SCHEME
        sig_ok, kind, sig_msg = verify_sender(tx.sender, tx.public_key, tx.signature, tx.tx_hash())
        if not sig_ok:
            if kind == FORMAT:
                return False, "Invalid public key format"
            if kind == MISMATCH:
                return False, "Public key does not match sender address (address mismatch)"
            return False, sig_msg

        # 2. Chain ID check (cross-chain replay protection)
        # (B1) an EMPTY chain_id used to be accepted, which defeated the
        # protection (a tx signed with chain_id="" is valid on every chain).
        if self.chain_id and tx.chain_id != self.chain_id:
            return False, f"Chain ID mismatch: {tx.chain_id!r} != {self.chain_id!r}"

        # 3. Replay attack check
        tx_h = tx.tx_hash()
        if tx_h in self.confirmed_tx_hashes:
            return False, "Replay attack: TX already confirmed"

        # TX timestamp window: older than 2 hours, or more than 10 min in the future
        import time as _time
        now = _time.time()
        if tx.timestamp < now - 7200 and not _readd:   # (a tx coming back after a reorg may be old)
            return False, f"TX too old (2+ hours): replay reject"
        if tx.timestamp > now + 600:
            return False, f"TX timestamp in the future (10+ min): reject"

        # 2. Memo length limit (spam / block-fill protection)
        if len(tx.memo) > _actions.memo_limit(tx.tx_type):
            return False, f"Memo too long: {len(tx.memo)} chars"

        # 3. Minimum amount (dust attack protection)
        if tx.tx_type == "transfer" and tx.amount > 0 and tx.amount < C.MIN_TX_AMOUNT:
            return False, f"Amount too small: {tx.amount} (min {C.MIN_TX_AMOUNT})"

        # 3. Nonce -- chained: a sender may queue up to C.MAX_PENDING_PER_SENDER
        # transactions, transfers and actions alike; each must follow the previous one
        # (RBF of a queued nonce is allowed). An action is dry-run on the state its
        # sender's earlier queued transactions leave behind (step 6), the way a block
        # will apply them.
        confirmed = self.account_nonces[tx.sender]
        pend = self._pending_of(tx.sender)
        same = [t for t in pend if t.nonce == tx.nonce]
        nxt = max([confirmed] + [t.nonce for t in pend]) + 1
        if tx.nonce <= confirmed:
            return False, f"Invalid nonce: {tx.nonce} (expected {nxt})"
        if not same and tx.nonce != nxt:
            return False, f"Invalid nonce: {tx.nonce} (expected {nxt})"
        if not same and len(pend) >= C.MAX_PENDING_PER_SENDER:
            return False, f"Too many unconfirmed transactions from this address (max {C.MAX_PENDING_PER_SENDER})"

        # 4. Balance (what its own earlier queued transactions will spend is not available)
        queued = sum(t.amount + t.fee for t in pend if t.nonce < tx.nonce)
        bal = self.get_balance(tx.sender) - queued
        if bal < tx.amount + tx.fee:
            return False, f"Insufficient balance: {bal:.6f}"

        # 5. Fee
        min_fee = tx.calc_min_fee()
        if tx.fee < min_fee:
            return False, f"Fee too low: {tx.fee:.6f} (min {min_fee:.6f})"

        # 6. Actions: dry-run the state transition on the current tip, after the sender's own earlier
        #    queued transactions, and undo it all
        if tx.tx_type != "transfer":
            if not self._action_allowed(tx.sender):
                return False, "Too many rejected actions from this address; try again in a minute"
            ctx = self._new_tx_ctx(int(time.time()))
            try:
                err = None
                for prev in sorted((t for t in pend if t.nonce < tx.nonce), key=lambda t: t.nonce):
                    if self._tx_problem(prev, ctx, len(self.chain)):
                        err = "An earlier queued transaction of this address no longer applies; wait for the next block"
                        break
                if err is None:
                    err = self._tx_problem(tx, ctx, len(self.chain))
            finally:
                _actions.rollback(self, ctx["undo"])
            if err:
                self._note_action_failure(tx.sender)
                return False, err

        return True, "ok"

    def add_transaction(self, tx: Transaction) -> Tuple[bool, str]:
        with self._lock:
            return self._add_transaction(tx)

    def _add_transaction(self, tx: Transaction, _readd: bool = False) -> Tuple[bool, str]:
        if self.ilock_conflict(tx):            # InstantLock (D5): another transaction holds this (sender, nonce)
            return False, "Conflicts with an InstantLock: another transaction of this sender holds this nonce"
        if len(self.pending_tx) >= C.MAX_MEMPOOL_SIZE and tx.tx_type not in FEE_TYPES:
            return False, "Mempool full"

        # RBF (replaces in place, so it works in a full mempool too)
        if tx.tx_type in FEE_TYPES:
            for existing in self.pending_tx.of_sender(tx.sender):
                if existing.nonce != tx.nonce:
                    continue
                if existing.tx_hash() == tx.tx_hash():       # the same transaction sent again (e.g. after a timeout)
                    return False, "Duplicate transaction"
                if tx.fee >= existing.fee * 1.1:
                    ok, msg = self.validate_tx(tx, _readd)
                    if not ok: return False, msg
                    i = next(j for j, t in enumerate(self.pending_tx) if t is existing)
                    self.pending_tx[i] = tx
                    return True, f"RBF: {existing.fee:.6f}→{tx.fee:.6f}"
                return False, f"RBF fee insufficient (min {existing.fee*1.1:.6f})"

        # A busy mempool asks for a higher fee (mempool_fee_multiplier), checked before the costly validation. Not for a
        # transaction coming back from a block a reorg undid, nor for validator messages (attestations, ilocks).
        # Nor for a payment that holds an InstantLock: nothing else can use its nonce, so it has to reach a block.
        locked = self.is_ilocked(tx)
        if tx.tx_type in FEE_TYPES and not _readd and not locked:
            mult = self.mempool_fee_multiplier()
            if mult > 1:
                need = tx.calc_min_fee() * mult
                if tx.fee < need:
                    pct = round(100 * len(self.pending_tx) / max(C.MAX_MEMPOOL_SIZE, 1))
                    return False, (f"Network busy: fee too low ({tx.fee} artoshi, the mempool is {pct}% full and needs "
                                   f"at least {need} artoshi, {mult}x the minimum)")

        # Full: the new transaction takes the place of the one paying the lowest fee rate, if it pays more; otherwise it
        # is refused with the rate it would need -- decided BEFORE the (costly) validation, so a flood against a full
        # mempool is answered at once. A transaction once accepted is never dropped for being cheap by anything else
        # (the old rule evicted every transaction under a threshold at 95 % fill, after they had been answered "ok":
        # 805 of 5000 vanished in the testnet stress test).
        victim = None
        if len(self.pending_tx) >= C.MAX_MEMPOOL_SIZE:
            i = self._mempool_victim(tx.sender)
            if i is None:
                return False, "Mempool full"
            victim = self.pending_tx[i]
            if tx.fee * victim.size_bytes() <= victim.fee * tx.size_bytes() and not locked:
                return False, f"Mempool full (min fee rate {victim.fee // max(victim.size_bytes(), 1) + 1} artoshi/vB)"
        ok, msg = self.validate_tx(tx, _readd)
        if not ok: return False, msg
        if tx.tx_type not in FEE_TYPES:             # user transactions: a duplicate was caught by the (sender, nonce) loop
            if self.pending_tx.has_hash(tx.tx_hash()):
                return False, "Duplicate transaction"
        if victim is not None:
            self.pending_tx = [t for t in self.pending_tx if t is not victim]
            self._note_dropped(victim, "a transaction paying a higher fee took its place in a full mempool",
                               tx.fee // max(tx.size_bytes(), 1))
        self.dropped_txs.pop(tx.tx_hash(), None)
        self.pending_tx.append(tx)
        return True, "ok"

    DROPPED_KEEP = 20_000

    @property
    def dropped_txs(self) -> dict:
        """Transactions this node accepted and later gave up (node-local, not consensus): tx hash -> {tx, reason, at,
        fee_rate}. GET /tx/<hash> answers "dropped" for them, so a wallet can tell its user and offer to send again; before,
        the payment just stayed "pending" for ever (testnet 3 spam test, 19 December)."""
        d = self.__dict__.get("_dropped")
        if d is None:
            d = self.__dict__["_dropped"] = {}
        return d

    def _note_dropped(self, tx, reason: str, fee_rate: int = 0):
        d = self.dropped_txs
        d[tx.tx_hash()] = {"tx": tx.to_dict(), "reason": reason, "at": int(time.time()), "fee_rate": int(fee_rate)}
        while len(d) > self.DROPPED_KEEP:
            d.pop(next(iter(d)))

    def _mempool_victim(self, newcomer: str):
        """Index of the transaction a full mempool gives up for a better-paying one: the lowest fee rate among user
        transactions that are the LAST queued one of their sender (dropping an earlier nonce would strand the rest of
        that queue), that validators have not begun to lock (_ilock_held), and whose sender is not the newcomer's. Equal rates: the most recent
        arrival goes first. None if there is no such transaction."""
        last = {}
        for i, t in enumerate(self.pending_tx):
            if t.tx_type in FEE_TYPES and (t.sender not in last or t.nonce > self.pending_tx[last[t.sender]].nonce):
                last[t.sender] = i
        best = None
        for sender, i in last.items():
            t = self.pending_tx[i]
            if sender == newcomer or self._ilock_held(t):
                continue
            if best is None:
                best = i
                continue
            b = self.pending_tx[best]
            lhs, rhs = t.fee * b.size_bytes(), b.fee * t.size_bytes()
            if lhs < rhs or (lhs == rhs and i > best):
                best = i
        return best

    # ── Difficulty helpers ────────────────────────────────────
    @property
    def pow_enabled(self) -> bool:
        """False only for regtest (INITIAL_DIFFICULTY = 0)."""
        return self.anchor_target > 0

    def required_difficulty(self, block_ts: int) -> int:
        """Compact target a block with timestamp `block_ts` MUST carry.

        = ASERT target (self.difficulty, fixed once the parent is known),
        eased by the stall rule if the block comes more than STALL_THRESHOLD
        after its parent. Pure function of chain state and `block_ts`."""
        if not self.pow_enabled:
            return 0
        if len(self.chain) <= 1:                 # first block after genesis
            return self.difficulty
        base = compact_to_target(self.difficulty)
        gap  = int(block_ts) - self.last_block.timestamp
        return target_to_compact(stall_eased_target(base, gap))

    def _update_difficulty(self):
        """ASERT: recompute the target of the NEXT block from the block just added."""
        if not self.pow_enabled:
            return
        last = self.chain[-1]
        if last.index < 1:
            return
        if self.anchor_time is None:
            if last.index != 1:                  # legacy state without an anchor
                return
            # The ASERT schedule starts at the LAUNCH time, not at whatever timestamp the miner of block 1 chose: stamping block
            # 1 early can no longer buy a difficulty discount (networks without a launch time keep the block-1 anchor).
            self.anchor_time = C.LAUNCH_TIMESTAMP or last.timestamp
        old = self.difficulty
        self.difficulty = target_to_compact(asert_target(
            self.anchor_target, self.anchor_time, last.index, last.timestamp))
        if self.difficulty != old and C.BLOCK_TIME >= 60:
            print(f"⚙️  Difficulty: {difficulty_bits(old)} -> {difficulty_bits(self.difficulty)} bits")

    # ── Block-level transaction rules (B1) ────────────────────
    def _new_tx_ctx(self, block_ts: Optional[int] = None) -> dict:
        return {"seen": set(), "minted": 0, "spent": defaultdict(int), "nonce": {},
                "attest": set(), "ts": int(block_ts if block_ts is not None else time.time()),
                "undo": _actions.new_undo()}

    def _tx_problem(self, tx: Transaction, ctx: dict, block_index: int,
                    trusted: bool = False) -> Optional[str]:
        """Check ONE non-coinbase transaction as it would sit in a block and, for
        actions, APPLY it to the state (ctx["undo"] lets the caller roll the
        whole block back). Returns an error string, or None.

        Block-level validation is what makes a block safe to accept from an
        untrusted miner. Everything is signed by its owner and verified here, so
        every node reaches the same verdict and the same state."""
        t = tx.tx_type
        bad = tx.text_problem()
        if bad:
            return bad
        if tx.amount < 0 or tx.fee < 0 or tx.amount > C.MAX_SUPPLY or tx.fee > C.MAX_SUPPLY:
            return "Negative or out-of-range amount/fee"
        if not tx.recipient:
            return "Empty recipient"
        if tx.recipient != ZERO_ADDR and t in USER_TYPES:
            from .security import is_valid_address
            if not is_valid_address(tx.recipient):
                return "Invalid recipient address (format/checksum)"
        h = tx.tx_hash()
        if h in ctx["seen"] or h in self.confirmed_tx_hashes:
            return "Duplicate transaction"

        if t in USER_TYPES:
            if tx.sender == ZERO_ADDR or not tx.sender:
                return "Invalid sender"
            if not tx.signature or not tx.public_key:
                return "Signature and public key required"
            from .sigscheme import verify_sender, FORMAT, MISMATCH, SCHEME
            sig_ok, kind, sig_msg = verify_sender(tx.sender, tx.public_key, tx.signature, h)
            if not sig_ok:
                if kind == FORMAT:
                    return "Invalid public key format"
                if kind == MISMATCH:
                    return "Public key does not match sender address"
                if kind == SCHEME:
                    return sig_msg
                return f"Bad signature: {sig_msg}"
            if self.chain_id and tx.chain_id != self.chain_id:
                return "Chain ID mismatch"
            if len(tx.memo) > _actions.memo_limit(t):
                return "Memo too long"
            if t == "transfer" and tx.amount > 0 and tx.amount < C.MIN_TX_AMOUNT:
                return "Amount below dust limit"
            if tx.fee < tx.calc_min_fee():
                return "Fee too low"
            last_n = max(self.account_nonces.get(tx.sender, 0),
                         ctx["nonce"].get(tx.sender, 0))
            if tx.nonce <= last_n:
                return f"Invalid nonce {tx.nonce} (last confirmed {last_n})"
            need = tx.amount + tx.fee
            if self.get_balance(tx.sender, block_index) - ctx["spent"][tx.sender] < need:
                return "Insufficient balance"
            ctx["spent"][tx.sender] += need
            ctx["nonce"][tx.sender] = tx.nonce
            if t != "transfer":
                sender = tx.sender
                bal_fn = lambda a: float(artoshi_to_art(
                    max(self.get_balance(a, block_index) - ctx["spent"][a], 0)))
                err = _actions.check_apply(self, tx, ctx["undo"], block_index,
                                           ctx["ts"], bal_fn)
                if err:
                    return err
        elif t == ATTEST_TYPE:
            err = self._attestation_problem(tx, ctx, block_index, trusted)
            if err:
                return err
        else:
            return f"Unknown transaction type: {t!r}"

        ctx["seen"].add(h)
        return None

    # ── Validator attestations ────────────────────────────────
    def _recent_hashes(self) -> Dict[int, str]:
        """{height: hash} of the last ATTEST_WINDOW+1 blocks of OUR chain."""
        return {b.index: b.hash for b in self.chain[-(C.ATTEST_WINDOW + 1):]}

    def _attestation_problem(self, tx: Transaction, ctx: dict, block_index: int,
                             trusted: bool = False) -> Optional[str]:
        """Rules for an attestation sitting in block `block_index`.

        It attests block `tx.nonce` (hash in `tx.memo`), which must be one of the
        last ATTEST_WINDOW blocks of the chain this block extends, signed by a
        validator that was active at that height. One per (validator, height)."""
        if tx.amount != 0 or tx.fee != 0 or tx.timestamp != 0:
            return "Invalid attestation: amount, fee and timestamp must be 0"
        if tx.recipient != ZERO_ADDR:
            return "Invalid attestation: recipient must be the zero address"
        height = tx.nonce
        if not (block_index - C.ATTEST_WINDOW <= height <= block_index - 1):
            return f"Attestation for block {height} is outside the window"
        if height < C.VALIDATOR_PHASE_START:
            return "Attestation before the validator phase"
        if self._recent_hashes().get(height) != tx.memo:
            return "Attestation does not match the block at that height"
        if self.chain_id and tx.chain_id != self.chain_id:
            return "Chain ID mismatch"
        key = (tx.sender, height)
        if key in ctx["attest"] or tx.sender in self.attest_book.get(height, ()):
            return "Duplicate attestation"
        if not tx.signature or not tx.public_key:
            return "Signature and public key required"
        from .sigscheme import verify_sender, FORMAT, MISMATCH, SCHEME
        sig_ok, kind, sig_msg = verify_sender(tx.sender, tx.public_key, tx.signature, tx.tx_hash())
        if not sig_ok:
            if kind == FORMAT:
                return "Invalid public key format"
            if kind == MISMATCH:
                return "Public key does not match sender address"
            if kind == SCHEME:
                return sig_msg
            return f"Bad signature: {sig_msg}"
        if not trusted:
            v = self.registry.get_info(tx.sender)
            if v is None or not v.is_active(height):
                return "Attestation from a validator that was not active"
        ctx["attest"].add(key)
        return None

    def add_attestation(self, tx: Transaction) -> Tuple[bool, str]:
        with self._lock:
            return self._add_attestation(tx)

    def _add_attestation(self, tx: Transaction) -> Tuple[bool, str]:
        """Accept a validator's signed attestation (REST /attest) into the pool
        so the next candidate block can include it."""
        if tx.tx_type != ATTEST_TYPE:
            return False, "Not an attestation"
        err = self._attestation_problem(tx, self._new_tx_ctx(), len(self.chain))
        if err:
            return False, err
        key = (tx.sender, tx.nonce)
        known = self.attestation_pool.get(key)
        if known is not None and known.signature == tx.signature:
            return True, ATTEST_KNOWN              # already in the pool: do NOT relay it again (no gossip loops)
        self.attestation_pool[key] = tx
        return True, ATTEST_NEW

    def attest_todo(self, address: str) -> List[dict]:
        with self._lock:
            return self._attest_todo(address)

    def _attest_todo(self, address: str) -> List[dict]:
        """Blocks in the window that `address` could still attest (and be paid
        for): [{height, hash}] oldest first. Empty if it is not an active validator."""
        v = self.registry.get_info(address)
        if v is None:
            return []
        out = []
        for h, bh in sorted(self._recent_hashes().items()):
            if h < C.VALIDATOR_PHASE_START or h <= 0:
                continue
            if h < len(self.chain) - C.ATTEST_WINDOW:   # next block can no longer include it
                continue
            if not v.is_active(h):
                continue
            if address in self.attest_book.get(h, ()):
                continue
            if (address, h) in self.attestation_pool:
                continue
            out.append({"height": h, "hash": bh})
        return out

    # ── Validator pool of a block ─────────────────────────────
    def validator_pool_applies(self) -> bool:
        """Does the block being built on the current tip carry a validator pool?
        (Evaluated on the pre-block state, by miners AND by every validating node.)"""
        return self.validator_active() and bool(self.registry.get_active(self.height))

    def validator_pool_amount(self, idx: int) -> int:
        # integer basis points, never a float product (0.50 -> 5000): the Rust core
        # computes reward * bps // 10_000 and the two must agree for any future share
        return self.block_reward(idx) * int(round(C.VALIDATOR_SHARE * 10_000)) // 10_000

    def miner_base_reward(self, idx: int) -> int:
        """What the miner of block `idx` may take from the block reward (fees
        come on top). While validators are active a fixed share is reserved for
        the validator pool; it is paid out later (ATTEST_WINDOW blocks) to the
        validators that attested the block, and is NOT minted for anybody else.
        Must be called on the tip's pre-block state (miners and validators)."""
        reward = self.block_reward(idx)
        if self.validator_pool_applies():
            return reward - self.validator_pool_amount(idx)
        return reward

    def _check_block_txs(self, block: Block, trusted: bool = False,
                         ctx: Optional[dict] = None) -> Tuple[bool, str]:
        """Validate every transaction of `block`, applying actions as it goes.

        With `ctx` given (submit_block) a successful check LEAVES the state
        changes in place and the caller commits them; a failed check rolls
        everything back. Without `ctx` it is a pure check (always rolled back)."""
        pure = ctx is None
        if ctx is None:
            ctx = self._new_tx_ctx(block.timestamp)
        ok, msg = self._check_block_txs_inner(block, trusted, ctx)
        if not ok or pure:
            _actions.rollback(self, ctx["undo"])
        return ok, msg

    def _check_block_txs_inner(self, block: Block, trusted: bool, ctx: dict) -> Tuple[bool, str]:
        txs = block.transactions
        if not txs:
            return False, "Block has no transactions"
        cb = txs[0]
        if cb.tx_type != "coinbase":
            return False, "First transaction must be the coinbase"
        if cb.signature or cb.public_key:                # see _block_witness_problem
            return False, "Invalid coinbase: it carries no signature or public key"
        bad = cb.text_problem()
        if bad:
            return False, f"Invalid coinbase: {bad}"
        if cb.sender != ZERO_ADDR or cb.fee != 0 or cb.amount < 0 or not cb.recipient:
            return False, "Invalid coinbase"
        if cb.nonce != block.index:
            return False, "Invalid coinbase nonce (must equal block height)"
        ctx["seen"].add(cb.tx_hash())
        minted = cb.amount
        custody0 = self.assets.custody_art()      # PRE-block custody: the ART the asset modules already held
        for tx in txs[1:]:
            if tx.tx_type == "coinbase":
                return False, "More than one coinbase"
            try:
                err = self._tx_problem(tx, ctx, block.index, trusted)
            except Exception as e:           # never let a hostile tx crash the node
                err = f"malformed transaction ({type(e).__name__})"
            if err:
                try:
                    hh = tx.tx_hash()[:12]
                except Exception:
                    hh = "?"
                return False, f"Invalid transaction {hh}: {err}"
        minted += sum(m[2] for m in ctx["undo"]["mints"])
        ctx["minted"] = minted
        # Supply cap over EVERY money-creating item (coinbase + claimed rewards). ART held in custody by the native
        # asset modules (auction bids, buy-order locks, pool reserves) is part of the supply although it is not a UTXO.
        cur = self.utxo.total_supply() + custody0
        if cur + minted > C.MAX_SUPPLY:
            return False, (f"Supply cap violation: {artoshi_to_str(cur)} + "
                           f"{artoshi_to_str(minted)} > "
                           f"{artoshi_to_str(C.MAX_SUPPLY)} ART")
        return True, "ok"

    # ── Block Creation ────────────────────────────────────────
    def check_mining_license(self, miner_addr: str) -> tuple:
        """(design decision, resolved) mining license requirement
        REMOVED. Previously required already owning >=1 unstaked NFT to
        mine past height VALIDATOR_PHASE_START (1,000) -- a ~7-day open
        bootstrap window (at BLOCK_TIME=600s) followed by permanent
        NFT-gated mining for anyone who missed it or never acquired one on
        a (nonexistent) secondary market. Decision: mining stays fully
        permissionless forever; NFTs remain valuable on their own merits
        (validator registration burn, rarity boost, PoAW collectible
        value) without also acting as a mining access gate. This method is
        kept (rather than deleted) since /nft/license/<addr> and the demo
        CLI still call it purely for informational display."""
        return True, 'Mining permissionless -- no NFT license required'

    def create_candidate(self, miner_addr: str, signal: Optional[str] = None, payout: Optional[str] = None) -> Block:
        """`signal`: comma separated governance proposal ids this miner signals for (None = ARTCOIN_SIGNAL of this node).
        `payout`: address of the coinbase (the ART reward) when it differs from `miner_addr`, which receives the block's
        ArtNFT. A mining pool sets payout = the pool and miner = the member whose share finds the block."""
        with self._lock:
            self._signal_override = signal
            try:
                return self._create_candidate(miner_addr, payout)
            finally:
                self._signal_override = None

    def _create_candidate(self, miner_addr: str, payout: Optional[str] = None) -> Block:
        next_idx     = len(self.chain)
        reward       = self.block_reward(next_idx)
        miner_reward = self.miner_base_reward(next_idx)

        def fee_rate(tx):
            return tx.fee / max(tx.size_bytes(), 1)

        # Highest fee rate first, but a sender's transactions must go in NONCE
        # order: only the lowest-nonce queued tx of each sender is a candidate;
        # when it is taken, the sender's next one becomes available.
        import heapq
        queues: Dict[str, list] = defaultdict(list)
        for t in self.pending_tx:
            queues[t.sender].append(t)
        for q in queues.values():
            q.sort(key=lambda t: t.nonce)
        # InstantLock: senders whose next transaction is locked come first, then by fee rate
        prio = lambda t: (0 if self.is_ilocked(t) else 1, -fee_rate(t))
        heap = [(*prio(q[0]), i, snd) for i, (snd, q) in enumerate(sorted(queues.items()))]
        heapq.heapify(heap)
        sorted_tx = []
        _tie = len(heap)
        while heap:
            _, _, _, snd = heapq.heappop(heap)
            t = queues[snd].pop(0)
            sorted_tx.append(t)
            if queues[snd]:
                _tie += 1
                heapq.heappush(heap, (*prio(queues[snd][0]), _tie, snd))
        selected  = []; size = C.BLOCK_BASE_BYTES
        ts = max(int(time.time()), min_next_timestamp(int(self.last_block.timestamp),
                                                      [int(t) for t in get_last_n_timestamps(self.chain, 11)])) \
            if self.last_block.index > 0 else int(time.time())
        ctx = self._new_tx_ctx(ts)
        stale = []
        # Validator attestations first: tiny, free, and what the validators are
        # paid for. Expired / invalid ones are dropped from the pool. With very many validators they do not all fit: they
        # get at most three quarters of a block (an oversized block is refused by everybody, and transactions need room
        # too), the oldest height first and in an order that changes with every block, so nobody is always left out.
        room = C.MAX_BLOCK_BYTES * 3 // 4
        order = sorted(self.attestation_pool, key=lambda k: (k[1], k[0]))
        if len(order) * 600 > room:             # one takes about 700 bytes
            tip = self.last_block.hash
            order.sort(key=lambda k: (k[1], hashlib.sha256((tip + k[0]).encode()).digest()))
        for key in order:
            atx = self.attestation_pool[key]
            if size + (s := atx.wire_size()) > room:
                break
            try:
                aerr = self._attestation_problem(atx, ctx, next_idx)
            except Exception as e:
                aerr = f"error: {e}"
            if aerr:
                if atx.nonce < next_idx - C.ATTEST_WINDOW or "Duplicate" in aerr:
                    self.attestation_pool.pop(key, None)
                continue
            selected.append(atx); size += s
        skipped_senders = set()      # a sender whose earlier tx was refused: its later ones must wait
        for tx in sorted_tx:
            s = tx.wire_size()
            if size + s > C.MAX_BLOCK_BYTES: break
            if tx.sender in skipped_senders:
                continue
            if self.ilock_conflict(tx):  # our own node would refuse the block (block_ilock_conflict)
                skipped_senders.add(tx.sender)
                continue
            # (B1) only put transactions into the candidate that the
            # block rules would accept right now; otherwise one stale/invalid
            # mempool entry would make every block we produce get rejected.
            try:
                err = self._tx_problem(tx, ctx, next_idx)
            except Exception as e:
                err = f"error: {e}"
            if err:
                if err.startswith("Duplicate"):
                    stale.append(tx)
                skipped_senders.add(tx.sender)
                continue
            selected.append(tx); size += s
        _actions.rollback(self, ctx["undo"])      # candidate building must not change state
        if stale:
            stale_ids = {id(t) for t in stale}
            self.pending_tx = [t for t in self.pending_tx if id(t) not in stale_ids]

        # TX fees go 100% to whichever miner found this block
        # (Bitcoin's standard model) -- validators don't do any PoW work,
        # so they don't need fee income; their reward still comes only
        # from the validator share of block_reward (the miner_reward
        # calculation above). Uses the same filter as block.total_fees()
        # (only "transfer" tx fees count) to keep both counts identical.
        selected_fees = sum(tx.fee for tx in selected if tx.tx_type in FEE_TYPES)
        miner_reward += selected_fees

        coinbase = Transaction(
            sender="0"*64, recipient=payout or miner_addr,
            # (BIP34-style) nonce=block height, NEVER a fixed 0.
            # Two coinbase tx to the same miner for the same reward amount
            # in the same wall-clock second (trivial with regtest instant
            # mining, and not impossible in real mining either) used to
            # hash identically -- sender/recipient/amount/fee/nonce/type/
            # memo/chain_id all matched, so tx_hash() collided and the
            # SECOND block's coinbase silently overwrote the first block's
            # UTXO entry in the UTXO set (same dict key), destroying that
            # miner's earlier reward. Committing the block height into the
            # nonce field makes every coinbase transaction's hash unique
            # by construction, permanently.
            amount=miner_reward, fee=0, nonce=next_idx, tx_type="coinbase",
            memo=self.coinbase_signal_memo())

        all_tx = [coinbase] + selected
        mr     = merkle_root([tx.tx_hash() for tx in all_tx])
        # Timestamp: never earlier than the parent (consensus rule); the
        # required difficulty depends on it (stall rule), so fix it first.
        return Block(
            index=next_idx, transactions=all_tx,
            previous_hash=self.last_block.hash,
            timestamp=ts, nonce=0,
            miner=miner_addr, difficulty=self.required_difficulty(ts),
            merkle_root=mr)

    # ── Block Submission ──────────────────────────────────────
    def submit_block(self, block: Block, _trusted_replay: bool = False) -> Tuple[bool, str]:
        """Validate and append a block. Never raises on hostile input: any
        unexpected error while checking is reported as an invalid block (the
        state is rolled back by the checks themselves before anything commits)."""
        if type(block) is ColdBlock:                 # a replay (reorg, rebuild) walking our own old blocks
            block = block.full()
        n0 = len(self.chain)
        try:
            with self._lock:
                try:
                    return self._submit_block(block, _trusted_replay)
                except (UnicodeError, TypeError, ValueError, KeyError, AttributeError, OverflowError) as e:
                    if self.__dict__.pop("_applying", False):       # not a malformed block any more: the state is half-applied
                        return self._recover_after_internal_error(e, n0)
                    raise
                except Exception as e:             # audit #6: anything else may have left the state half-applied
                    return self._recover_after_internal_error(e, n0)
        except (UnicodeError, TypeError, ValueError, KeyError, AttributeError, OverflowError) as e:
            return False, f"Malformed block ({type(e).__name__}: {e})"

    def _submit_block(self, block: Block, _trusted_replay: bool = False) -> Tuple[bool, str]:
        """`_trusted_replay` is kept for API compatibility (replaying this
        node's own database); it no longer relaxes any rule -- every block is
        validated and applied the same way, by every node."""
        # Every text field must be valid UTF-8 (a lone surrogate such as "\ud800"
        # is valid JSON but cannot be hashed): reject before hashing anything.
        _bad = int_problem(block, BLOCK_INTS)
        if _bad:
            return False, f"Malformed block: {_bad}"
        for _t in block.transactions:
            _bad = _t.text_problem() or int_problem(_t, TX_INTS)
            if _bad:
                return False, f"Invalid transaction: {_bad}"
        for _f in (block.miner, block.previous_hash, block.hash, block.merkle_root):
            if not isinstance(_f, str):
                return False, "Malformed block field"
            try:
                _f.encode("utf-8")
            except UnicodeError:
                return False, "Block field is not valid UTF-8"
        # Block size enforce (DoS protection)
        _block_bytes = block.consensus_size()
        if _block_bytes > C.MAX_BLOCK_BYTES:
            return False, (f"Block too large: {_block_bytes:,} bytes "
                           f"(max {C.MAX_BLOCK_BYTES:,})")

        # Hash
        if block.hash != block.compute_hash():
            return False, "Invalid hash"
        if not isinstance(block.difficulty, int) or isinstance(block.difficulty, bool) \
           or block.difficulty < 0:
            return False, "Invalid difficulty field"

        # Does it extend our tip? If not it is an orphan (out-of-order
        # arrival). We can't know its true required difficulty without its
        # parent, so only demand PoW against its OWN claimed target (a real
        # cost) and keep a small bounded cache; it is fully re-validated
        # through this function when its parent shows up (see end).
        if block.previous_hash != self.last_block.hash:
            if self.pow_enabled and (block.difficulty <= 0 or
                    compact_to_target(block.difficulty) > max_target()):
                return False, "PoAW requirement not met"
            if not meets_difficulty(block.hash, block.difficulty):
                return False, "PoAW requirement not met"
            if block.timestamp > time.time() + C.MAX_FUTURE_DRIFT:
                return False, "Timestamp: too far in the future"
            # The block hash does not cover signatures / public keys. A copy of a real block with broken signatures has
            # the same hash: if it were cached (or its hash blacklisted when its branch fails) the honest copy would be
            # refused for ever. So no block enters a cache before every signature is checked (audit #2).
            # (the cheap lookups come first: only verified blocks are ever cached, so a repeated copy costs no signature work)
            if block.hash in self.__dict__.get("_bad_blocks", ()):
                return False, "Block of a branch that failed validation"
            if block.hash in self.side_blocks:
                return False, "Orphan block"
            # The same goes for the transaction list: the hash covers it only through the merkle root. A copy of a real block
            # with another body was cached under the real block's hash and, when its branch was tried, got that hash
            # blacklisted: one message without any proof of work kept a node off the network's chain (review of release77).
            # After these checks nothing that decides validity is left outside the hash.
            sig_err = self._block_witness_problem(block)
            if sig_err:
                return False, sig_err
            # Bounded caches. When full, the block with the LEAST proof-of-work
            # is the one to go, and a newcomer that is not better than that is
            # refused -- cheap junk can never push out a block that cost real work.
            if not self._cache_put(self.side_blocks, C.MAX_SIDE_BLOCKS, block):
                return False, "Orphan block"
            self._cache_put(self.orphan_blocks, MAX_ORPHANS, block)   # keyed by its own hash
            # A competing branch with MORE cumulative work than ours wins,
            # automatically (no manual /node/sync needed).
            ok, msg = self._consider_side_branch(block)
            if ok:
                return True, msg
            # This block may be the missing PARENT of blocks that arrived before it.
            ok, msg = self._reconsider_descendants(block)
            if ok:
                return True, msg
            return False, "Orphan block"
        if block.index != len(self.chain):
            return False, "Invalid index"
        # InstantLock fork-choice policy (D5, node-local): a block that contradicts a lock this node holds does not become our
        # tip. It is kept as a side block, so that if its branch ever carries a ChainLock (which outranks InstantLocks) we
        # follow it.
        if not _trusted_replay and self.block_ilock_conflict(block):
            sig_err = self._block_witness_problem(block)
            if sig_err:
                return False, sig_err
            self._cache_put(self.side_blocks, C.MAX_SIDE_BLOCKS, block)
            return False, "Block conflicts with an InstantLock (kept aside unless its branch is ChainLocked)"
        # audit #4: the miner and the coinbase recipient are shown by explorers and wallets: they must be real addresses
        from .security import is_valid_address as _valid_addr
        if block.index >= 1 and (not _valid_addr(block.miner) or not block.transactions
                                 or not _valid_addr(block.transactions[0].recipient)):
            return False, "Invalid miner or coinbase address"

        # Timestamp validation (security fix #1) -- before difficulty: the
        # stall rule makes the required difficulty depend on the timestamp.
        last_11 = get_last_n_timestamps(self.chain, 11)
        ts_ok, ts_msg = validate_timestamp(
            block.timestamp,
            self.last_block.timestamp,
            last_11)
        if not ts_ok:
            return False, f"Timestamp: {ts_msg}"
        if block.index == 1 and C.LAUNCH_TIMESTAMP:                    # audit #1: block 1 starts the ASERT schedule
            if block.timestamp < C.LAUNCH_TIMESTAMP:
                return False, f"Timestamp: block 1 is before launch time {C.LAUNCH_TIMESTAMP}"
            if block.timestamp > C.LAUNCH_TIMESTAMP + C.LAUNCH_WINDOW:
                return False, (f"Timestamp: block 1 is later than launch time + {C.LAUNCH_WINDOW}s: the network start was missed "
                               f"(move LAUNCH_TIMESTAMP on every node)")

        # Difficulty / PoAW: the header must carry EXACTLY the target the
        # rules demand for this height and timestamp, and the hash must meet it.
        required = self.required_difficulty(block.timestamp)
        if block.difficulty != required:
            return False, (f"Wrong difficulty: block has {block.difficulty}, "
                           f"required {required}")
        if not meets_difficulty(block.hash, required):
            return False, "PoAW requirement not met"

        # Merkle root
        exp_mr = merkle_root([tx.tx_hash() for tx in block.transactions])
        if block.merkle_root != exp_mr:
            return False, "Invalid merkle root"

        # Checkpoint (security fix #2)
        cp_ok, cp_msg = self.checkpoints.verify(block.index, block.hash)
        if not cp_ok:
            return False, f"Checkpoint: {cp_msg}"

        # Inflation guard (security fix #3): decided on the PRE-block state (the
        # same state the miner's coinbase limit was computed on).
        total_fees   = block.total_fees()
        expected_rew = self.miner_base_reward(block.index)
        pool_applies = self.validator_pool_applies()
        pool_amount  = self.validator_pool_amount(block.index)
        inf_ok, inf_msg = verify_coinbase_amount(block, expected_rew, total_fees)
        if not inf_ok:
            return False, f"Inflation guard: {inf_msg}"

        # Transactions: signatures, nonces, balances, chain_id, supply cap -- and
        # the state transition of every action (applied in block order; undone
        # automatically if anything in the block turns out to be invalid).
        tx_ctx = self._new_tx_ctx(block.timestamp)
        tx_ok, tx_msg = self._check_block_txs(block, trusted=_trusted_replay, ctx=tx_ctx)
        if not tx_ok:
            return False, tx_msg

        self.__dict__["_applying"] = True             # from here to the append an error means a half-applied state

        # Art score (used for stats/display -- computed for every block)
        block.art_score = self._art_of(block)

        # NFT -- mint interval doubles (gets rarer) each halving era
        # (era0: every block, era1: every 8 blocks, era2: 16, era3: 32, ...)
        # so early participants end up holding a proportionally larger
        # share of the total NFT supply.
        era_num = self.era(block.index)
        if self._nft_should_mint(block.index, era_num):
            rarity, boost  = nft_rarity_q(block.art_score["total_q"], era_num)
            nft = ArtNFT.create(block.hash, block.index, block.miner,
                                block.art_score["total"], era_num, rarity, boost,
                                timestamp=block.timestamp, art_hash=block.art_score.get("art_hash"))
            self.nfts[nft.nft_id] = nft
            block.nft = nft.to_dict()
        else:
            block.nft = None                             # never what the sender wrote there

        # Nonce update
        for tx in block.transactions:
            if tx.tx_type in USER_TYPES:
                self.account_nonces[tx.sender] = max(
                    self.account_nonces[tx.sender], tx.nonce)

        # UTXO update (+ rewards minted by `claim` transactions)
        self.utxo.process_block(block)
        claimed = self.__dict__.setdefault("_claimed", {})
        for key, addr, sat in tx_ctx["undo"]["mints"]:
            self.utxo.add(key, 0, addr, sat, block.index, mint=1)      # a claim mints new money: it matures like a coinbase
            claimed[key] = sat                                          # what it paid, for /tx (claimed_amount)
        # payouts of the native asset modules (sale proceeds, refunds, ...): conserving, they never create supply
        for key, addr, sat, lock in tx_ctx["undo"]["payouts"]:
            self.utxo.add(key, 0, addr, sat, block.index, mint=lock)    # lock 2: an unshield payout matures after C.UNSHIELD_DELAY

        # Validator pool / uptime epochs.
        #  1. attestations in this block count toward the epoch of the block
        #     they attest (and are remembered so none is counted twice)
        #  2. the validator pool of THIS block (decided on the pre-block state,
        #     the same state the miner's coinbase limit was computed on) joins
        #     the pool of its epoch
        #  3. ATTEST_WINDOW-1 blocks after an epoch ends the pool is settled:
        #     validators with uptime >= 80% share it (registry.settle_epoch)
        for tx in block.transactions:
            if tx.tx_type == ATTEST_TYPE:
                self.attest_book.setdefault(tx.nonce, set()).add(tx.sender)
                self.attestation_pool.pop((tx.sender, tx.nonce), None)
                self.registry.epoch_attest(tx.sender, tx.nonce)
        for h in [h for h in self.attest_book if h < block.index - C.ATTEST_WINDOW]:
            self.attest_book.pop(h, None)
        if pool_applies:
            # protocol fees of the asset modules join the validator pool of this block (burned if no validator is active)
            self.registry.epoch_block(block.index, pool_amount + tx_ctx["undo"]["pool_fees"])
            self.registry.yuma_check(
                block.hash, block.art_score["total"], self.height)
        from . import spool as _spool
        self.registry.epoch_boundary(block.index, _spool.pool_snapshot(self.assets), _spool.take_low(self.assets, block.index))   # epoch-start balances (before the epoch is settled)
        _spool.mark_waiting(self.assets, block.index)
        due_epoch = self.registry.epoch_due(block.index)
        if due_epoch is not None:
            self.registry.settle_epoch(due_epoch)
            for v, amt in self.registry.take_pool_rewards().items():        # the pools' part of the epoch streams into their prices
                _spool.stream_add(self.assets, v, amt, {})
        if _spool.v16(block.index):
            self.registry.epoch_return(block.index, _spool.return_orphans(self.assets))
            if due_epoch is not None:                                       # waiting deposits join now; what they did not need comes back
                live = lambda a: (lambda x: x is not None and not x.exited and x.active)(self.registry.get_info(a))
                for i, (addr, sat) in enumerate(_spool.activate_deposits(self.assets, block.index, live)):
                    self.utxo.add(_spool.refund_key(block.index, i), 0, addr, sat, block.index)
        _spool.block_hook(self.assets, {})                                 # every pool releases its share of the stream for this block

        # Unbonding finished: the money was only locked, so simply unlock it.
        self.registry.process_unbonding(self.height)

        # Governance (v5, docs/28-governance.md): tallies, miner signalling and switches are decided by the chain itself.
        if self.governance.proposals:
            reg = self.registry

            def _refund(addr, sat, reg=reg):
                from ..core.fixed import to_sat as _s, from_sat as _a
                reg.staker_rewards[addr] = _a(_s(reg.staker_rewards.get(addr, 0.0)) + int(sat))

            self.governance.block_hook(block.index, block.transactions[0].memo,
                                       len(reg.get_active(block.index)), reg._snapshot(None), _refund)

        # Clear pending + update confirmed set
        confirmed = {tx.tx_hash() for tx in block.transactions}
        self._remember_confirmed(tx.tx_hash() for tx in block.transactions)
        self.pending_tx = [tx for tx in self.pending_tx
                           if tx.tx_hash() not in confirmed and
                           not (tx.tx_type in USER_TYPES and
                                tx.nonce <= self.account_nonces[tx.sender])]

        self.chain.append(block)
        self._index_block_txs(block)   # update TX index
        self._update_locks()           # on-chain attestations may complete a ChainLock
        self._record_lock_weights()    # rules v13: the weights a promise made now is measured against
        self._prune_ilocks()           # mined or expired InstantLocks are forgotten
        self._note_settle_block(block)  # mined payments others had contradicted with ilocks (_ilock_settle)

        # Fee market update -- now feeds (fee, size) pairs so the
        # fee market can track a real artoshi/vB RATE (mempool.space-style),
        # not just a flat per-tx fee total.
        fee_size_pairs = [(tx.fee, tx.size_bytes()) for tx in block.transactions
                          if tx.tx_type in FEE_TYPES]
        self.fee_market.update(fee_size_pairs)

        self._update_difficulty()
        # H5: in-memory state copy every ANCHOR_STEP blocks (bounded reorg cost). AFTER the difficulty update: the copy
        # must hold the target of the NEXT block. Taken before it (as it was), the copy carried this block's target, so a
        # reorg that started from it refused the very next block ("Wrong difficulty") and the node never left its own
        # fork -- testnet blocks 219 and 1522 (regtest has PoW off, so no test saw it).
        self._maybe_anchor()
        self._evict_dead_pending()
        self.__dict__.pop("_applying", None)

        if self.store or self.__dict__.get("_cold_store"):
            self._cool()                             # the block that just left the hot window keeps only its header
        if self.store:
            self.store.append_block(block)          # O(1) per block
            # Chainstate is O(state size) -- refresh it only every
            # SNAPSHOT_INTERVAL blocks (see flush_state() and open_db() replay).
            if self._state_dirty or self.height % C.SNAPSHOT_INTERVAL == 0:
                self.store.save_state_snapshot(self.height, self._state_snapshot_dict())
                self._state_dirty = False

        # orphan blocks used to be stored in self.orphan_blocks and
        # then NEVER looked at again -- a block that simply arrived a
        # little out of order (very common over P2P) was silently lost
        # forever instead of being reprocessed once its parent showed up.
        for ch in [b for b in self.orphan_blocks.values() if b.previous_hash == block.hash]:
            self.orphan_blocks.pop(ch.hash, None)
            self.submit_block(ch)      # chain it on if possible (it may have its own child too)

        return True, "ok"

    def _evict_dead_pending(self) -> int:
        """Mempool policy (not consensus), run after every block: a waiting transaction that the new state refuses
        will never confirm -- the item it wanted to buy went to another buyer in this block, the listing was cancelled,
        the auction ended, the balance is gone. Left in the mempool it would block every later transaction of that
        address (they need its nonce first). Each sender's queue is replayed in nonce order on the new state; the first
        refused transaction and everything queued behind it are dropped, and the wallet can send new ones. Returns the
        number dropped."""
        by_sender = defaultdict(list)
        for t in self.pending_tx:
            if t.tx_type in USER_TYPES:
                by_sender[t.sender].append(t)
        if not by_sender:
            return 0
        ts = max(int(time.time()), int(self.last_block.timestamp) + 1)
        nxt = len(self.chain)
        dead = set()
        for sender, txs in by_sender.items():
            txs.sort(key=lambda t: t.nonce)
            if txs[0].nonce != self.account_nonces.get(sender, 0) + 1:
                continue                     # a nonce gap: not ours to judge here
            ctx = self._new_tx_ctx(ts)
            try:
                for i, t in enumerate(txs):  # in nonce order, each on the state the earlier ones leave
                    try:
                        err = self._tx_problem(t, ctx, nxt)
                    except Exception as e:
                        err = f"error: {e}"
                    if err and not err.startswith("Duplicate"):
                        if self.is_ilocked(t):       # a locked payment is kept until its lock expires (D8)
                            break
                        dead.update(id(x) for x in txs[i:])
                        break
            finally:
                _actions.rollback(self, ctx["undo"])
        if dead:
            self.pending_tx = [t for t in self.pending_tx if id(t) not in dead]
        return len(dead)

    def _difficulty_state(self) -> dict:
        """ASERT anchor, JSON-safe (targets are > 2^53, so stored as hex)."""
        return {"anchor_target": format(self.anchor_target, "x"),
                "anchor_time":   self.anchor_time,
                "attest_book":   {str(h): sorted(v) for h, v in self.attest_book.items()},
                "chainlock":     self.locked_height}

    def _restore_difficulty_state(self, data: dict) -> None:
        """Counterpart of _difficulty_state() for snapshot/JSON loads. Older
        files without an anchor fall back to the constants and block #1."""
        at = data.get("anchor_target")
        self.anchor_target = int(at, 16) if at else initial_target()
        self.anchor_time   = data.get("anchor_time")
        if self.anchor_time is None and len(getattr(self, "chain", [])) > 1:
            for b in self.chain:
                if b.index == 1:
                    self.anchor_time = b.timestamp
                    break
        self.attest_book = {int(h): set(v) for h, v in data.get("attest_book", {}).items()}
        self.attestation_pool = {}          # RAM only: signed attestations waiting for a block
        lh = int(data.get("chainlock", 0) or 0)
        blk = next((b for b in getattr(self, "chain", []) if b.index == lh), None) if lh > 0 else None
        if blk is not None:
            self.__dict__["_locked_height"], self.__dict__["_locked_hash"] = lh, blk.hash

    def _state_snapshot_dict(self) -> dict:
        """
        Compact snapshot of the current chainstate (does not include the
        blocks themselves -- those are already committed to
        ChainStore.blocks table). Size is proportional to the size of
        active state, not chain length.
        """
        return {
            "tip_hash":       self.chain[-1].hash,         # checked when the snapshot is loaded
            "version":        "2.0",
            "testnet":        self.testnet,
            "prune_blocks":   self.prune_blocks,
            "difficulty":     self.difficulty,
            **self._difficulty_state(),
            "reward_pool":    self.reward_pool,
            "account_nonces": dict(self.account_nonces),
            "registry":       self.registry.to_dict(),
            "governance":     self.governance.to_dict(),
            "assets":         self.assets.to_dict(),
            "mining_pool":    self.mining_pool.to_dict() if self.mining_pool else None,
            "nfts":           nfts_to_snapshot(self.nfts),
            "utxo":           self.utxo.to_dict(),
            "chain_id":       self.chain_id,
            "lockw_hist":     [[h, dict(ws)] for h, ws in self.__dict__.get("_lockw_hist", [])],
            "lockw_from":     int(self.__dict__.get("_lockw_from", 0)),
            "claimed":        dict(self.__dict__.get("_claimed", {})),
        }

    def coinbase_signal_memo(self) -> str:
        """v5 governance: the coinbase memo signals for the proposals listed in ARTCOIN_SIGNAL (comma separated ids or 16-hex
        prefixes; `cli.py node --signal`). Only proposals that are signalling right now are written."""
        import os as _os
        override = getattr(self, "_signal_override", None)
        raw = override if override is not None else (_os.environ.get("ARTCOIN_SIGNAL") or "")
        want = [x.strip().lower() for x in raw.split(",") if x.strip()]
        if not want:
            return ""
        from ..governance.proposals import signal_memo
        live = [p["id"] for p in self.governance.proposals.values() if p["status"] == "signalling"]
        return signal_memo([pid for pid in live if any(pid.startswith(w[:16]) for w in want if len(w) >= 16)])

    # ── Read-only helpers for the registry / governance ───────────────
    # (There are no direct mutators any more: registering, staking, claiming,
    # governance and NFT transfers/merges are signed transactions that the block
    # state transition applies -- see core/actions.py.)
    def get_proposals(self, active_only=False):
        """Governance proposals for the API: without the stake snapshot, with the live signal count."""
        props = (self.governance.unfinished() if active_only
                 else [p for _, p in sorted(self.governance.proposals.items())])
        out = []
        for p in props:
            d = {k: v for k, v in p.items() if k != "snapshot"}
            d["votes"] = len(p["votes"])
            d["prop_id"] = p["id"]
            out.append(d)
        return out

    def governance_status(self) -> dict:
        from ..governance.proposals import FEATURES
        g = self.governance
        return {"enabled": bool(C.GOVERNANCE_ENABLED), "feature_governance": bool(C.FEATURE_GOVERNANCE),
                "features": {f: {**g.features[f], "earliest": C.SHIELD_ACTIVATION_HEIGHT if f == "shield" else C.SPOOL_ACTIVATION_HEIGHT}
                             for f in FEATURES},
                "cooldown": dict(g.cooldown),
                "params": {k: getattr(C, k) for k in ("GOV_START_HEIGHT", "GOV_DEPOSIT", "GOV_VOTING_PERIOD", "GOV_SIGNAL_WINDOW",
                                                      "GOV_SIGNAL_BPS", "GOV_ENACT_DELAY", "GOV_QUORUM_BPS", "GOV_MIN_VALIDATORS",
                                                      "GOV_COOLDOWN", "GOV_MAX_OPEN")},
                "open": [p["id"] for p in g.unfinished()]}

    # ── Mining pool (local, NOT consensus state) ──────────────
    @_mutates_state
    def start_mining_pool(self, pool_address, fee_pct=0.01):
        if not C.MINING_POOL_ENABLED or not self.testnet:
            # never on mainnet, whatever the environment says: use the Stratum pool (artcoin/pool/server.py), which
            # checks every share's proof of work against its target (review of release67)
            return False, ("Mining pool is disabled: shares cannot be verified (no proof of work), so rewards could be "
                           "claimed by anyone. Use the Stratum pool (python -m artcoin.pool.server). "
                           "ARTCOIN_UNSAFE_POOL=1 turns this one on for testnet experiments only.")
        if self.mining_pool is not None:
            return False, "Pool already running"
        try:
            self.mining_pool = MiningPool(pool_address, fee_pct=fee_pct)
        except ValueError as e:
            return False, str(e)
        return True, f"Mining pool started: {pool_address[:20]}..."

    @_mutates_state
    def pool_join(self, address):
        if not self.mining_pool: return False, "Pool not running"
        return self.mining_pool.join(address)

    @_mutates_state
    def pool_leave(self, address):
        if not self.mining_pool: return False, "Pool not running"
        return self.mining_pool.leave(address)

    @_mutates_state
    def pool_submit_share(self, address, share_hash, weight=1.0):
        if not self.mining_pool: return False, "Pool not running"
        return self.mining_pool.submit_share(address, share_hash, weight)

    @_mutates_state
    def pool_distribute(self, total_reward_artoshi):
        """
        Compute this block's reward distribution to pool members using the
        PROP method (int artoshi in, int artoshi out). Sending the payouts
        happens from the pool operator's wallet (needs the private key).
        """
        if not self.mining_pool: return None
        art_amount = float(artoshi_to_art(total_reward_artoshi))
        payouts_art = self.mining_pool.distribute_reward(art_amount)
        return {addr: art_to_artoshi(amt) for addr, amt in payouts_art.items()}

    # ── InstantLock (rules v12, docs/31-instant-lock.md) ─────
    @property
    def ilocks(self):
        """Node-local store of the ilocks this node has seen (not consensus state, never hashed or saved)."""
        st = self.__dict__.get("_ilocks")
        if st is None:
            from .instantlock import ILockStore
            st = self.__dict__["_ilocks"] = ILockStore()
        return st

    def ilock_weights(self) -> Dict[str, int]:
        """The ChainLock set and weights (D2), or {} when InstantLock is not active (before its height, before the validator
        phase, or with fewer than CHAINLOCK_MIN_VALIDATORS validators)."""
        if len(self.chain) < C.ILOCK_ACTIVATION_HEIGHT:
            return {}
        return self.lock_weights()

    def add_ilock(self, m: dict) -> Tuple[bool, str]:
        with self._lock:
            return self._add_ilock(m)

    def _add_ilock(self, m: dict) -> Tuple[bool, str]:
        from .instantlock import message_problem, ilock_signature_ok
        err = message_problem(m)
        if err:
            return False, err
        if m.get("chain_id", self.chain_id) != self.chain_id:
            return False, "Chain ID mismatch"
        ws = self.ilock_weights()
        if not ws:
            return False, "InstantLock is not active"
        if m["validator"] not in ws:
            return False, "Not a validator of the lock set"
        tip = self.height
        if not (tip - C.MAX_REORG_DEPTH <= m["height"] <= tip + 2):
            return False, "ilock height out of range"
        if not ilock_signature_ok(self.chain_id, m["validator"], m["pk"], m["height"], m["from"], m["nonce"], m["tx"],
                                  m["sig"]):
            return False, "Invalid ilock signature"
        m = {k: m[k] for k in ("validator", "pk", "height", "from", "nonce", "tx", "sig")}
        res = self.ilocks.add(m)
        if res == "new":
            if self.ilocks.evaluate((m["from"], m["nonce"]), ws, time.time()):
                self._drop_lock_loser(m["from"], m["nonce"])
            if m["nonce"] <= self.account_nonces.get(m["from"], 0):     # an ilock for an already used nonce: settle it
                self.__dict__.setdefault("_settle_keys", set()).add((m["from"], m["nonce"]))
        return True, res

    def _drop_lock_loser(self, sender: str, nonce: int) -> None:
        """A lock formed on (sender, nonce). If this node's mempool holds ANOTHER transaction for it (a double spend sent to
        two nodes at once: each took the one it saw first), that one can never be mined on top of the lock: it leaves the
        mempool, with what its sender queued behind it, so that the locked one can come in. It used to stay, went into every
        block this node built, and the node refused its own blocks: on testnet 4 (25 December) both mining nodes held such a
        transaction and the chain stood still."""
        h = self.ilocks.locked.get((sender, nonce))
        queue = self.pending_tx.of_sender(sender)
        if h is not None and nonce > self.account_nonces.get(sender, 0) and not self.pending_tx.has_hash(h):
            want = self.__dict__.setdefault("_locked_wanted", {})     # the P2P layer asks the peers for it
            if len(want) < 1_000:
                want.setdefault(h, 0)
        if h is None or not any(t.nonce == nonce and t.tx_type in USER_TYPES and t.tx_hash() != h for t in queue):
            return
        gone = {id(t) for t in queue if t.tx_type in USER_TYPES and t.nonce >= nonce}
        self.pending_tx = [t for t in self.pending_tx if id(t) not in gone]
        for t in queue:
            if id(t) in gone:
                self._note_dropped(t, "another transaction of this sender with the same nonce holds an InstantLock"
                                   if t.nonce == nonce else "it was queued behind a transaction that lost to an InstantLock")

    def locked_wanted(self, tries: int = 10, limit: int = 50) -> List[str]:
        """Hashes of locked, unmined transactions this node lacks (it had taken the losing one, or
        its mempool was full, or it restarted): at most `limit` at a time, each `tries` times at most, and no longer once it
        arrived or was mined. One this node had given up itself goes back into its mempool."""
        with self._lock:
            want = self.__dict__.get("_locked_wanted") or {}
            for h in list(want):
                key = self.ilocks.key_of.get(h)
                if (key is None or want[h] >= tries or self.pending_tx.has_hash(h)
                        or key[1] <= self.account_nonces.get(key[0], 0)):
                    del want[h]
            out = []
            for h in sorted(want, key=want.get)[:limit]:
                old = self.dropped_txs.get(h)            # this node had it and gave it up: take it back
                if old is not None:
                    try:
                        if self._add_transaction(Transaction.from_dict(old["tx"]), _readd=True)[0]:
                            del want[h]
                            continue
                    except Exception:
                        pass
                want[h] += 1
                out.append(h)
            return out

    def ilock_conflict(self, tx: Transaction) -> Optional[str]:
        """The hash of another transaction that holds the lock on tx's (sender, nonce), else None."""
        h = self.ilocks.locked.get((tx.sender, tx.nonce))
        return h if h is not None and h != tx.tx_hash() else None

    ILOCK_OFFER_KEEP = 10.0          # seconds a transaction shown to a validator counts as held, until its ilock is here
    ILOCK_MEMPOOL_SHARE = (9, 10)    # validators get nothing new to lock while this share of the mempool is held

    def _ilock_held(self, tx: Transaction) -> bool:
        """A validator has signed an ilock for `tx`, or was shown it a moment ago. A full mempool must not give it up: the
        lock can still form, and then nobody could mine the payment, its sender could not use the nonce, and validators
        whose promise a later payment contradicts stay out of ChainLock (testnet 4 spam test, 25 December: 23 blocks)."""
        h = tx.tx_hash()
        if h in self.ilocks.key_of or self.is_ilocked(tx):
            return True
        at = self.__dict__.get("_ilock_offered", {}).get(h)
        return at is not None and time.time() - at < self.ILOCK_OFFER_KEEP

    def is_ilocked(self, tx: Transaction) -> bool:
        h = self.ilocks.locked.get((tx.sender, tx.nonce))
        return h is not None and h == tx.tx_hash()

    def ilock_status(self, tx_hash: str) -> dict:
        """{locked, weight_pct, validators} of an unmined transaction."""
        key = self.ilocks.key_of.get(tx_hash)
        per_tx = self.ilocks.by_key.get(key) if key else None
        if per_tx and tx_hash in per_tx:
            ws = self.ilock_weights()
            tot = sum(ws.values()) or 1
            w = sum(ws.get(v, 0) for v in per_tx[tx_hash])
            return {"locked": self.ilocks.locked.get(key) == tx_hash, "weight_pct": round(w * 100 / tot, 1),
                    "validators": len(per_tx[tx_hash])}
        return {"locked": False, "weight_pct": 0.0, "validators": 0}

    def ilock_votes(self, sender: str, nonce: int, height: int) -> dict:
        """For a validator deciding whether one of its promises still binds it (rules v13): the lock weight that the ilocks
        this node holds for (sender, nonce) carry per transaction, measured at `height` (the promise's), and whether the
        slashing rule that needs a formed lock applies to every block from the next one on. A transaction whose OTHERS
        carry >= 1/3 of the weight can never have held > 2/3: no validator signs two transactions for one nonce."""
        with self._lock:
            ws = self.lock_weights_at(int(height))
            per_tx = self.ilocks.by_key.get((sender, int(nonce)), {})
            return {"from": sender, "nonce": int(nonce), "at": int(height), "weights_known": ws is not None,
                    "total": sum((ws or {}).values()),
                    "txs": {h: sum((ws or {}).get(v, 0) for v in sigs) for h, sigs in per_tx.items()},
                    "signers": {h: sorted(sigs) for h, sigs in per_tx.items()},
                    "proof_rule": self.height + 1 >= C.ILOCK_PROOF_HEIGHT, "height": self.height}

    def ilock_todo(self, address: str) -> List[dict]:
        with self._lock:
            return self._ilock_todo(address)

    def _ilock_todo(self, address: str) -> List[dict]:
        """Mempool transactions `address` may lock now (D3, D4): lockable type, at least the minimum fee, every earlier unmined
        nonce of the sender already locked, and no ilock of `address` yet for that (sender, nonce). [{from, nonce, tx}]."""
        from .instantlock import LOCKABLE_TYPES
        ws = self.ilock_weights()
        if address not in ws:
            return []
        by_sender = self.pending_tx.senders()       # indexed (core/mempool.py): no walk of the whole mempool
        out = []
        # A held transaction cannot be outbid (_mempool_victim). The last tenth of a full mempool stays open to whoever pays
        # more: with every place held, an ordinary payment was refused whatever it paid.
        num, den = self.ILOCK_MEMPOOL_SHARE
        room = C.MAX_MEMPOOL_SIZE * num // den
        room = room - sum(1 for t in self.pending_tx if self._ilock_held(t)) if len(self.pending_tx) >= room else len(self.pending_tx)
        offered, now = self.__dict__.setdefault("_ilock_offered", {}), time.time()
        if len(offered) > 2 * C.MAX_MEMPOOL_SIZE:
            for h in [h for h, at in offered.items() if now - at >= self.ILOCK_OFFER_KEEP]:
                del offered[h]
        for snd, txs in by_sender.items():
            txs.sort(key=lambda t: t.nonce)
            for t in txs:
                key = (snd, t.nonce)
                mine = any(address in sigs for sigs in self.ilocks.by_key.get(key, {}).values())
                ok_type = t.tx_type in LOCKABLE_TYPES and t.fee >= C.MIN_TX_FEE
                if not mine and ok_type:
                    if not self._ilock_held(t):
                        if room <= 0:
                            break
                        room -= 1
                    offered[t.tx_hash()] = now
                    out.append({"from": snd, "nonce": t.nonce, "tx": t.tx_hash()})
                if self.ilocks.locked.get(key) != t.tx_hash():
                    break                      # later nonces wait until this one is locked
        out += self._ilock_settle(address)
        return out

    def _ilock_settle(self, address: str) -> List[dict]:
        """Mined payments `address` should lock now although they left the mempool: a (sender, nonce) it signed nothing
        for, whose mined transaction others contradicted with ilocks for ANOTHER one. A validator that abstained puts its
        weight on the mined side, so the side that was mined carries every validator that did not sign the other one: when
        that other one never got > 2/3, the mined side then holds >= 1/3 and every validator that signed the other one can
        show its promise never became a lock (votes(), rules v13). Testnet 3, 19 December: the seed's validator, too busy
        to sign either payment of a double spend, left the other three without that proof, and ChainLock waited 144 blocks
        (24 hours with mainnet's 10-minute blocks). Signing the mined side is what an honest validator would have done."""
        out = []
        cache = self.__dict__.setdefault("_settle_cache", {})
        cand = self.__dict__.setdefault("_settle_keys", set())     # kept by _note_settle_block / _add_ilock: few keys
        for key in list(cand):
            per_tx = self.ilocks.by_key.get(key)
            if per_tx is None:
                cand.discard(key)                          # pruned
                continue
            if any(address in sigs for sigs in per_tx.values()):
                continue
            snd, n = key
            if n > self.account_nonces.get(snd, 0):
                continue                                   # undone by a reorg: the mempool path decides again
            mh = self._mined_tx_hash(snd, n, cache)
            if mh is None or all(h == mh for h in per_tx):
                continue                                   # nobody contradicted the mined one: nothing to settle
            out.append({"from": snd, "nonce": n, "tx": mh, "mined": True})
        if len(cache) > 50_000:
            cache.clear()
        return out

    def claimed_amount(self, tx_hash: str) -> Optional[int]:
        """Artoshi a mined `claim` transaction paid out (node-local record, kept in the chainstate snapshot; not consensus).
        A `claim` carries no amount: what it pays is the reward owed when it is mined. A claim from before this record
        existed is found while its payout is still unspent; otherwise None."""
        key = hashlib.sha256(f"claim:{tx_hash}".encode()).hexdigest()
        sat = self.__dict__.get("_claimed", {}).get(key)
        if sat is None:
            u = self.utxo._utxos.get(f"{key}:0")
            sat = u.amount if u is not None else None
        return sat

    def _note_settle_block(self, block) -> None:
        """Remember the (sender, nonce) pairs of `block` whose mined transaction differs from one that has ilocks."""
        by_key = self.ilocks.by_key if self.__dict__.get("_ilocks") is not None else None
        if not by_key:
            return
        cand = self.__dict__.setdefault("_settle_keys", set())
        for t in block.transactions[1:]:
            per_tx = by_key.get((t.sender, t.nonce))
            if per_tx and any(h != t.tx_hash() for h in per_tx):
                cand.add((t.sender, t.nonce))

    def _mined_tx_hash(self, sender: str, nonce: int, cache: dict) -> Optional[str]:
        """Hash of the mined transaction of `sender` with `nonce` in the last 2 x MAX_REORG_DEPTH blocks, or None."""
        c = cache.get((sender, nonce))
        if c is not None:
            h, idx, bh = c
            if idx < len(self.chain) and self.chain[idx].hash == bh:
                return h
        floor = len(self.chain) - 2 * C.MAX_REORG_DEPTH
        for ref in reversed(self.address_tx_refs(sender)):
            if (ref >> _REF_BITS) < floor:
                break
            bt = self.tx_ref(ref)
            if bt is None:
                continue
            b, tx = bt
            if tx.sender == sender and tx.nonce == nonce and tx.tx_type in FEE_TYPES:
                cache[(sender, nonce)] = (tx.tx_hash(), b.index, b.hash)
                return tx.tx_hash()
        return None

    def block_ilock_conflict(self, block: Block) -> Optional[Tuple[str, int]]:
        """(sender, nonce) of a transaction in `block` that conflicts with a lock this node holds, else None."""
        lk = self.ilocks.locked
        if not lk:
            return None
        for t in block.transactions[1:]:
            h = lk.get((t.sender, t.nonce))
            if h is not None and h != t.tx_hash():
                return (t.sender, t.nonce)
        return None

    def _branch_ilock_conflict(self, branch: list) -> Optional[Tuple[str, int]]:
        for b in branch:
            c = self.block_ilock_conflict(b)
            if c:
                return c
        return None

    def save_ilocks(self, path: str) -> int:
        """Write the ilocks this node holds to `path` (node-local, not consensus): a restarted node still has the ilocks of
        the last MAX_REORG_DEPTH blocks. Testnet 3: the seed restarted, its validator's ilocks were gone, and no node could
        show any more that the other validators' promises never became a lock. Returns how many were written."""
        import os as _os
        with self._lock:
            msgs = self.ilocks.messages()
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"chain_id": self.chain_id, "ilocks": msgs}, f, separators=(",", ":"))
        _os.replace(tmp, path)
        return len(msgs)

    def load_ilocks(self, path: str) -> int:
        """Read ilocks saved by save_ilocks; each is checked again (signature, validator set, age). Returns how many."""
        from .instantlock import message_problem, ilock_signature_ok
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return 0
        if not isinstance(d, dict) or d.get("chain_id") != self.chain_id or not isinstance(d.get("ilocks"), list):
            return 0
        n = 0
        with self._lock:
            ws = self.ilock_weights()
            if not ws:
                return 0
            for m in d["ilocks"]:
                if message_problem(m) or m["validator"] not in ws:
                    continue
                if not (self.height - 2 * C.MAX_REORG_DEPTH <= m["height"] <= self.height + 2):
                    continue
                if not ilock_signature_ok(self.chain_id, m["validator"], m["pk"], m["height"], m["from"], m["nonce"],
                                          m["tx"], m["sig"]):
                    continue
                if self.ilocks.add({k: m[k] for k in ("validator", "pk", "height", "from", "nonce", "tx", "sig")}) == "new":
                    n += 1
            cand = self.__dict__.setdefault("_settle_keys", set())
            for key in list(self.ilocks.by_key):
                if self.ilocks.evaluate(key, ws, time.time()):
                    self._drop_lock_loser(*key)
                if key[1] <= self.account_nonces.get(key[0], 0):
                    cand.add(key)
                elif key in self.ilocks.locked and len(self.__dict__.setdefault("_locked_wanted", {})) < 1_000:
                    self.__dict__["_locked_wanted"].setdefault(self.ilocks.locked[key], 0)   # ask the peers if we lack it
        return n

    def save_locked_txs(self, path: str) -> int:
        """Write the waiting transactions that hold an InstantLock to `path` (node-local, not consensus). The mempool lives in
        memory only: when the nodes that held a payment restarted together (an update of a small network), the payment was
        gone although it was locked, and its sender could not pay with that nonce for MAX_REORG_DEPTH blocks (testnet 4,
        25 December). Payments without a lock are left out: nobody was told they are final, and the wallet sends them again."""
        import os as _os
        with self._lock:
            txs = [t for t in self.pending_tx if self.is_ilocked(t)]
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"chain_id": self.chain_id, "txs": [t.to_dict() for t in txs]}, f, separators=(",", ":"))
        _os.replace(tmp, path)
        return len(txs)

    def load_locked_txs(self, path: str) -> int:
        """Read the transactions saved by save_locked_txs, each checked like a new one, after load_ilocks (only one that still
        holds its lock comes back). Returns how many are waiting again."""
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            return 0
        if not isinstance(d, dict) or d.get("chain_id") != self.chain_id or not isinstance(d.get("txs"), list):
            return 0
        txs = []
        for x in d["txs"][:C.MAX_MEMPOOL_SIZE]:
            try:
                txs.append(Transaction.from_dict(x))
            except Exception:
                continue
        n = 0
        for t in sorted(txs, key=lambda t: t.nonce):        # a sender's queue goes in by nonce
            try:
                with self._lock:
                    if t.tx_type in USER_TYPES and self.is_ilocked(t):
                        n += bool(self._add_transaction(t, _readd=True)[0])
            except Exception:
                continue
        return n

    def _prune_ilocks(self):
        if self.__dict__.get("_ilocks") is not None:
            self.ilocks.prune(lambda a: self.account_nonces.get(a, 0), self.height)

    # ── Validation ────────────────────────────────────────────
    def is_valid(self) -> bool:
        for i in range(1, len(self.chain)):
            cur, prv = self.chain[i], self.chain[i-1]
            if cur.hash != cur.compute_hash(): return False
            if cur.previous_hash != prv.hash: return False
            if merkle_root([tx.tx_hash() for tx in cur.transactions]) != cur.merkle_root:
                return False
            if not meets_difficulty(cur.hash, cur.difficulty): return False
            cp_ok, _ = self.checkpoints.verify(cur.index, cur.hash)
            if not cp_ok: return False
        return True

    # ── Helpers ───────────────────────────────────────────────
    def get_tx_status(self, tx_hash: str, amount: int = 0) -> dict:
        """Tx finality status"""
        found = self.find_tx(tx_hash)                 # index + recent blocks: never a walk through cold blocks
        if found:
            b = found[0]
            return {'found': True, 'block': b.index, **confirm_status(b.index, self.height, amount)}
        for tx in self.pending_tx:
            if tx.tx_hash().startswith(tx_hash):
                return {'found': True, 'block': -1,
                        'status': 'pending', 'confirmations': 0,
                        'instant': self.ilock_status(tx.tx_hash()),
                        'finalized': False}
        return {'found': False}

    def get_pending_rewards(self, address):
        v = self.registry.get_info(address)
        staker_r = self.registry.staker_rewards.get(address, 0)
        validator_r = v.total_earned if v else 0
        # staker_r/validator_r are already ART float by design in
        # registry.py (not artoshi), so re-converting via artoshi_to_str()
        # (dividing by 1e8 again) produced a wrong "0E-8"-style value. Just
        # format the ART float directly here.
        return {
            "staker_rewards":       staker_r,
            "validator_earned":     validator_r,
            "total":                staker_r + validator_r,
            "staker_rewards_art":   f"{staker_r:.8f}",
            "validator_earned_art": f"{validator_r:.8f}",
            "total_art":            f"{(staker_r + validator_r):.8f}",
        }

    def get_unbonding_status(self, address):
        items = self.registry.get_unbonding_status(address)
        for item in items:
            item["blocks_left"]  = max(0, item["unlock_block"] - self.height)
            item["minutes_left"] = round(item["blocks_left"] * C.BLOCK_TIME / 60, 1)
            item["hours_left"]   = round(item["minutes_left"] / 60, 1)
        return items

    def validator_requirements(self):
        """What a NEW validator must have right now (era-dependent).
        `burn_art` is the flat registration burn; clients (validator CLI,
        explorer) read all numbers from here instead of hard-coding them."""
        req = dict(self.registry.era_requirements(self.height))
        req["burn_art"] = C.VALIDATOR_BURN / C.ARTOSHI
        req["delegator_min_art"] = C.DELEGATOR_MIN_STAKE / C.ARTOSHI
        req["stake_cap_pct"] = C.STAKE_CAP_PCT
        req["stake_cap_min_validators"] = C.STAKE_CAP_MIN_VALIDATORS
        req["epoch_blocks"] = C.EPOCH_BLOCKS
        req["uptime_threshold"] = C.UPTIME_THRESHOLD
        req["max_boost_pct"] = 10 * 50
        return req

    def mempool_stats(self):
        fees = [tx.fee for tx in self.pending_tx if tx.tx_type=="transfer"]
        return {
            "count":         len(self.pending_tx),
            "avg_fee":       (sum(fees)//len(fees)) if fees else 0,
            "min_fee":       min(fees) if fees else 0,
            "max_fee":       max(fees) if fees else 0,
            "total_fees":    sum(fees),
            "instant_locked": len(self.ilocks.locked),
        }

    def _user_tx_count(self) -> int:
        """Transactions users sent (not coinbase / attestation) in the main chain; counted incrementally."""
        cache = getattr(self, "_utx_cache", None)            # (height, tip hash, count)
        tip = self.chain[-1]
        if cache and cache[0] < len(self.chain) and self.chain[cache[0]].hash == cache[1]:
            start, count = cache[0] + 1, cache[2]
        else:
            b0, f = self._cold_base()
            if f is not None:
                start = b0
                count = f["user_tx"] + sum(1 for t in self.chain[0].transactions if t.tx_type not in ("coinbase", "attestation"))
            else:
                start, count = 0, 0
        for b in self.chain[start:]:
            count += sum(1 for t in b.transactions if t.tx_type not in ("coinbase", "attestation"))
        self._utx_cache = (tip.index, tip.hash, count)
        return count

    def _chain_aggregates(self) -> dict:
        """Totals over the main chain (transactions, art scores, header validity), extended block by block: /stats
        used to re-hash every block and every transaction of the chain on each call (seconds on a 25,000-block chain,
        under the chain lock, so every other request waited). A reorg (the cached block is no longer on the chain)
        recomputes from genesis."""
        c = getattr(self, "_agg_cache", None)
        if c and c["n"] <= len(self.chain) and self.chain[c["n"] - 1].hash == c["hash"]:
            start, check_from = c["n"], c["n"]
        else:
            # the first call (and after a reorg) sums the chain without re-hashing it: every block was fully checked
            # when it was accepted (or by the snapshot/replay on start-up); re-hashing 25,000 blocks took 43 s under
            # the chain lock on the testnet seed. Only blocks added from now on are re-checked here.
            b0, f = self._cold_base()                 # cold blocks are already summed (_freeze_add): start above them
            c = {"n": b0, "hash": self.chain[b0 - 1].hash, "valid": True,
                 "total_tx": len(self.chain[0].transactions) + (f["total_tx"] if f else 0),
                 "score_sum": f["score_sum"] if f else 0.0, "score_max": f["score_max"] if f else None,
                 "score_n": f["score_n"] if f else 0}
            start, check_from = b0, len(self.chain)
        for i in range(start, len(self.chain)):
            cur, prv = self.chain[i], self.chain[i - 1]
            c["total_tx"] += len(cur.transactions)
            sc = cur.art_score.get("total", 0)
            c["score_sum"] += sc
            c["score_n"] += 1
            c["score_max"] = sc if c["score_max"] is None else max(c["score_max"], sc)
            if c["valid"] and i >= check_from:
                ok = (cur.hash == cur.compute_hash() and cur.previous_hash == prv.hash
                      and merkle_root([tx.tx_hash() for tx in cur.transactions]) == cur.merkle_root
                      and meets_difficulty(cur.hash, cur.difficulty)
                      and self.checkpoints.verify(cur.index, cur.hash)[0])
                c["valid"] = bool(ok)
        c["n"], c["hash"] = len(self.chain), self.chain[-1].hash
        self._agg_cache = c
        return c

    def stats(self):
        from collections import Counter
        agg       = self._chain_aggregates()
        rarity_cnt= Counter(n.rarity for n in self.nfts.values())
        total_tx  = agg["total_tx"]
        user_tx   = self._user_tx_count()
        block_reward = self.block_reward()
        miner_reward = block_reward - self.validator_pool_amount(self.height) \
                       if self.validator_active() else block_reward
        total_supply = self.utxo.total_supply()
        return {
            "height":            self.height,
            "difficulty":        difficulty_bits(self.difficulty),   # bits of work (display)
            "difficulty_compact": self.difficulty,                   # what the header carries
            "block_time":        C.BLOCK_TIME,
            "block_reward":      block_reward,
            "block_reward_art":  artoshi_to_str(block_reward),
            "miner_reward":      miner_reward,
            "miner_reward_art":  artoshi_to_str(miner_reward),
            "era":               self.era(),
            "halving_in":        C.HALVING_INTERVAL-(self.height%C.HALVING_INTERVAL),
            "validator_phase":   self.validator_active(),
            "genesis_remaining": max(0,C.VALIDATOR_PHASE_START-self.height),
            "active_validators": len(self.registry.get_active(self.height)),
            "total_validators":  len(self.registry.validators),
            "total_nfts":        len(self.nfts),
            "nft_rarities":      dict(rarity_cnt),
            "pending_tx":        len(self.pending_tx),
            "total_tx":          total_tx,
            "user_tx":           user_tx,          # without coinbases and attestations: what users sent
            "reward_pool":       self.reward_pool,
            "reward_pool_art":   artoshi_to_str(self.reward_pool),
            "avg_art":           round(agg["score_sum"]/agg["score_n"],4) if agg["score_n"] else 0,
            "best_art":          round(agg["score_max"],4) if agg["score_n"] else 0,
            "total_supply":      total_supply,
            "total_supply_art":  artoshi_to_str(total_supply),
            "valid":             agg["valid"],
            "testnet":           self.testnet,
            "chain_id":          self.chain_id,
            "version":           VERSION,          # of the program this node runs
            "fee_recommend":     self.fee_market.recommend(len(self.pending_tx), max_mempool=C.MAX_MEMPOOL_SIZE,
                                                       min_mult=self.mempool_fee_multiplier()),
            "checkpoints":       len(self.checkpoints.HARDCODED),
        }

    @classmethod
    def open_db(cls, db_path: str, testnet: bool = False, verify: bool = False) -> "Blockchain":
        """
        Open a chain backed by SQLite (Step 3).
        If a snapshot exists, restores in O(state size) -- no need to
        reprocess every block (same principle as Bitcoin Core's
        chainstate.dat). If no snapshot exists (first time), starts fresh
        from genesis and attaches the store.
        """
        from .storage import ChainStore
        store = ChainStore(db_path)
        stored_genesis = store.genesis_hash()
        if stored_genesis is not None and stored_genesis != cls(testnet=testnet).chain[0].hash:
            store.close()
            raise ValueError(f"{db_path} belongs to another chain (stored genesis {stored_genesis[:12]}...); "
                             f"archive it and start fresh (tools/restart_testnet.sh, docs/19-testnet-restart.md)")
        from .storage import SnapshotCorrupt
        try:
            snap = store.load_state_snapshot()
        except SnapshotCorrupt as e:
            print(f"  WARNING: {e} -- rebuilding the state by replaying every block")
            return cls._rebuild_from_blocks(store, testnet)
        if verify and snap is not None:
            print("  --verify-db: replaying every block and comparing with the stored snapshot")
            return cls._rebuild_from_blocks(store, testnet)

        if snap is None:
            store.close()
            bc = cls(testnet=testnet, db_path=db_path)
            return bc

        snap_height, data = snap
        bc = cls.__new__(cls)
        bc.testnet       = data.get("testnet", testnet)
        bc.prune_blocks  = 0               # never restore a pruning setting (see __init__)
        bc.difficulty    = data.get("difficulty") or target_to_compact(initial_target())
        bc.chain         = []          # filled below; _restore_difficulty_state reads it
        bc._restore_difficulty_state(data)
        bc.reward_pool   = int(data.get("reward_pool", 0))
        bc.account_nonces= defaultdict(int, data.get("account_nonces", {}))
        bc.nfts          = nfts_from_snapshot(data.get("nfts"))
        bc.registry      = ValidatorRegistry.from_dict(data.get("registry", {}))
        bc.governance    = Governance.from_dict(data.get("governance", {}))
        bc.assets        = AssetState.from_dict(data.get("assets", {}))
        bc.mining_pool   = (MiningPool.from_dict(data["mining_pool"])
                           if data.get("mining_pool") else None)
        bc.utxo          = UTXOSet.from_dict(data.get("utxo", {}))
        bc.checkpoints   = CheckpointManager()
        bc.chain_id      = data.get("chain_id", "")
        bc.pending_tx    = []
        bc.orphan_blocks = {}
        bc.side_blocks   = {}     # (was missing here: a node restarted from chain.db crashed on its first fork block)
        bc.fee_market    = FeeMarket()
        bc.store         = store

        # Load blocks up to the snapshot height, then REPLAY the blocks after it
        # (written since the last snapshot -- at most SNAPSHOT_INTERVAL-1 after a
        # normal run). Replay goes through submit_block() so every consensus rule
        # is applied again; `store` is detached meanwhile so nothing is re-written.
        # Each block is indexed as it is read and, below the hot window, kept as its header only (ColdBlock): the whole
        # chain is never held in memory at once, not even while starting.
        bc.chain = []
        bc.confirmed_tx_hashes = set()
        bc._tx_index = defaultdict(list)
        bc._txh_index = {}
        cold_below = snap_height - bc.HOT_BLOCKS
        for blk in store.iter_blocks(0):
            if blk.index > snap_height:
                break
            bc._index_block_txs(blk)
            bc._remember_confirmed(tx.tx_hash() for tx in blk.transactions)
            if 0 < blk.index < cold_below:
                bc._freeze_add(blk)
                blk = ColdBlock(blk, bc._load_cold, bc.chain[-1] if bc.chain else None)
            bc.chain.append(blk)
        if not bc.chain or bc.chain[-1].index != snap_height:
            raise RuntimeError(
                f"Chain DB inconsistent: snapshot at height {snap_height} but "
                f"blocks table ends at {bc.chain[-1].index if bc.chain else -1}")
        if data.get("tip_hash") and bc.chain[-1].hash != data["tip_hash"]:
            print("  WARNING: snapshot belongs to a different tip than the stored blocks -- rebuilding by replay")
            return cls._rebuild_from_blocks(store, testnet)
        bc.__dict__["_cool_from"] = max(1, cold_below)
        bc._restore_difficulty_state(data)   # now that the chain is loaded (anchor fallback)
        bc._restore_lock_weights(data)
        bc.__dict__["_claimed"] = {str(k): int(v) for k, v in (data.get("claimed") or {}).items()}
        bc._load_anchors(store, data, snap_height)

        bc.store = None
        bc.__dict__["_cold_store"] = store           # replayed blocks still cool down (they are already in the database)
        tail = list(store.iter_blocks(snap_height + 1))
        for blk in tail:
            # Blocks from our OWN database: the node-issued-tx lookup is
            # skipped (the issuing state may be newer than the snapshot);
            # every other consensus rule is re-applied.
            ok, msg = bc.submit_block(blk, _trusted_replay=True)
            if not ok:
                print(f"  WARNING: replay stopped at block #{blk.index}: {msg} "
                      f"-- the database is backed up to {store.quarantine_from(blk.index)} and cut there (will re-sync from peers)")
                break
        bc.store = store
        bc._cool()
        if tail:
            store.save_state_snapshot(bc.height, bc._state_snapshot_dict())
        lowest = bc.height - C.MAX_REORG_DEPTH
        anchors = bc.__dict__.get("_anchors", [])
        bc.__dict__["_anchors"] = [a for a in anchors if a[0] <= lowest][-1:] + [a for a in anchors if a[0] > lowest]
        bc._store_anchors()

        return bc

    # ── Reorg anchors (H5) ───────────────────────────────
    # A reorganisation used to replay the WHOLE chain from genesis (O(chain length) under the node lock, for a 1-block race too).
    # Every ANCHOR_STEP blocks the node now keeps an in-memory copy of its consensus state; a reorg rebuilds the state from the
    # newest anchor below the fork point and replays only the blocks after it, so its cost is bounded by the finality depth
    # (the Rust core does the same: ForkChain anchors). Anchors older than the deepest possible fork are dropped.
    ANCHOR_STEP = 72

    # ── Cold blocks (release65) ──────────────────────
    # Blocks below the hot window keep only their header in memory (models.ColdBlock); the body is read back from the
    # database on use, through a small cache. The hot window covers everything a new block, a reorganisation, an
    # attestation or an ilock looks at (all within 2 x MAX_REORG_DEPTH of the tip).
    HOT_BLOCKS = int(_os.environ.get("ARTCOIN_HOT_BLOCKS", "2000"))   # = TX_LOOKUP_RECENT: unindexed txs stay findable
    COLD_CACHE = 512

    def _cold_source(self):
        return self.__dict__.get("_cold_store") or getattr(self, "store", None)

    def _load_cold(self, height: int, block_hash: str) -> "Block":
        lock = self.__dict__.get("_cold_lock")
        if lock is None:
            lock = self.__dict__.setdefault("_cold_lock", threading.Lock())
        with lock:
            cache = self.__dict__.get("_cold_cache")
            if cache is None:
                cache = self.__dict__.setdefault("_cold_cache", OrderedDict())
            blk = cache.get(block_hash)
            if blk is not None:
                cache.move_to_end(block_hash)
                return blk
        store = self._cold_source()
        blk = store.get_block(height) if store is not None else None
        if blk is None or blk.hash != block_hash:
            blk = store.get_block_by_hash(block_hash) if store is not None else None
        if blk is None:
            raise RuntimeError(f"block #{height} {block_hash[:12]}... is not in the database")
        with lock:
            cache[block_hash] = blk
            while len(cache) > self.COLD_CACHE:
                cache.popitem(last=False)
            self.__dict__["_cold_loads"] = self.__dict__.get("_cold_loads", 0) + 1
        return blk

    def _freeze_add(self, b) -> None:
        """Add a block that is about to go cold to the /stats totals of the cold part of the chain (it can no longer be
        reorganised away: the hot window is deeper than MAX_REORG_DEPTH), so /stats never reads cold blocks back."""
        f = self.__dict__.get("_frozen")
        if f is None:
            f = self.__dict__.setdefault("_frozen", {"total_tx": 0, "user_tx": 0, "score_sum": 0.0, "score_n": 0,
                                                       "score_max": None})
        f["total_tx"] += len(b.transactions)
        f["user_tx"] += sum(1 for t in b.transactions if t.tx_type not in ("coinbase", "attestation"))
        sc = (b.art_score or {}).get("total", 0)
        f["score_sum"] += sc
        f["score_n"] += 1
        f["score_max"] = sc if f["score_max"] is None else max(f["score_max"], sc)

    def _cold_base(self):
        """(first hot index, totals of blocks 1 .. that index - 1) when every block below it is cold and counted."""
        f = self.__dict__.get("_frozen")
        b0 = int(self.__dict__.get("_cool_from", 1))
        if f is None or b0 <= 1 or b0 > len(self.chain):
            return 1, None
        return b0, f

    def _cool(self) -> None:
        """Turn the blocks that left the hot window into headers (only when a database can give their bodies back)."""
        if self._cold_source() is None:
            return
        end = len(self.chain) - self.HOT_BLOCKS
        start = max(1, int(self.__dict__.get("_cool_from", 1)))
        chain = self.chain
        for i in range(start, end):
            b = chain[i]
            if type(b) is Block:
                self._freeze_add(b)
                chain[i] = ColdBlock(b, self._load_cold, chain[i - 1])
        if end > start:
            self.__dict__["_cool_from"] = end

    def _maybe_anchor(self) -> None:
        if self.__dict__.get("_no_anchors") or not self.chain or self.chain[0].index != 0:
            return
        h = self.height
        anchors = self.__dict__.setdefault("_anchors", [])
        changed = False
        if (h > 0 and h % self.ANCHOR_STEP == 0 and (not anchors or anchors[-1][0] < h)
                and h >= self.__dict__.get("_anchor_from", 0)):
            import json as _json
            anchors.append((h, self.chain[-1].hash, _json.dumps(self._state_snapshot_dict(), separators=(",", ":"))))
            changed = True
        lowest = h - C.MAX_REORG_DEPTH
        keep = [a for a in anchors if a[0] <= lowest]
        trimmed = keep[-1:] + [a for a in anchors if a[0] > lowest]
        changed = changed or len(trimmed) != len(anchors)
        self.__dict__["_anchors"] = trimmed
        if changed:
            self._store_anchors()

    def _store_anchors(self) -> None:
        store = getattr(self, "store", None)
        if store is not None and hasattr(store, "save_anchors"):
            try:
                store.save_anchors(self.__dict__.get("_anchors", []))
            except Exception as e:                      # an anchor is an optimisation: never fail a block over it
                print(f"  WARNING: could not store the reorg anchors: {e}", flush=True)
                return
            # Once on disk an anchor keeps only (height, hash) in memory; its state is read back by _anchor_shadow when a
            # reorg needs it. Three full state copies used to stay in memory for good (testnet, block 59,634: 3 x 94 MB of
            # json on a 1 GB seed).
            if hasattr(store, "load_anchor"):
                self.__dict__["_anchors"] = [(h, hsh, None) for h, hsh, _d in self.__dict__.get("_anchors", [])]

    def _anchor_state(self, h: int, hsh: str, data):
        """An anchor's state json: from memory, or from the database when only its height and hash are kept."""
        if data is not None:
            return data
        store = getattr(self, "store", None)
        return store.load_anchor(h, hsh) if store is not None and hasattr(store, "load_anchor") else None

    def _load_anchors(self, store, data: Optional[dict] = None, snap_height: Optional[int] = None) -> None:
        """After a restart: the anchors stored on disk that still belong to our chain. With none (a database written before
        anchors were stored), the loaded snapshot itself becomes the first one, so a reorg above it is bounded at once."""
        import json as _json
        anchors = []
        try:
            if hasattr(store, "anchor_heads"):
                rows = [(h, hsh, None) for h, hsh in store.anchor_heads()]      # states stay on disk (MAC checked on read)
            else:
                rows = store.load_anchors()
            for h, hsh, txt in rows:
                if 0 < h < len(self.chain) and self.chain[h].hash == hsh:
                    anchors.append((h, hsh, txt))
        except Exception:
            anchors = []
        if (not anchors and data is not None and snap_height is not None and 0 < snap_height < len(self.chain)
                and not self.__dict__.get("_no_anchors")):
            anchors.append((snap_height, self.chain[snap_height].hash, _json.dumps(data, separators=(",", ":"))))
        self.__dict__["_anchors"] = anchors

    @staticmethod
    def _touched_addrs(tx) -> list:
        """Every address a transaction touches ONCE: the sender, the recipient, and the receivers named in an action's
        payload (token/NFT/name transfers, multisends and vaults carry them as "to", the recipient field of those actions
        is the zero address)."""
        touched = []
        if tx.sender != ZERO_ADDR:
            touched.append(tx.sender)
        if tx.recipient not in ("ArtCoin_Genesis", ZERO_ADDR) and tx.recipient not in touched:
            touched.append(tx.recipient)
        if tx.memo and tx.tx_type in ACTION_TYPES and tx.memo[:1] == "{":
            for a in _payload_receivers(tx.memo):
                if a not in touched:
                    touched.append(a)
        return touched

    def _unindex_block_txs(self, block) -> None:
        """Undo _index_block_txs for a block that left the main chain (refs are appended in block order, so every ref of
        this block or a later one sits at the END of each address list)."""
        floor = block.index << _REF_BITS
        for tx in block.transactions:
            if tx.tx_type in UNINDEXED_TYPES:
                continue
            h = tx.tx_hash()
            if self._txh_index.get(h) == block.index:
                del self._txh_index[h]
            for a in self._touched_addrs(tx):
                lst = self._tx_index.get(a)
                if lst is None:
                    continue
                while lst and lst[-1] >= floor:
                    lst.pop()
                if not lst:
                    del self._tx_index[a]

    @classmethod
    def _from_snapshot(cls, data: dict, blocks: list, testnet: bool, index: bool = True) -> "Blockchain":
        """A Blockchain whose state is snapshot `data`, taken at the last of `blocks` (genesis .. that height). No store."""
        import json as _json
        data = _json.loads(data) if isinstance(data, str) else data
        bc = cls.__new__(cls)
        bc.testnet       = data.get("testnet", testnet)
        bc.prune_blocks  = 0
        bc.difficulty    = data.get("difficulty") or target_to_compact(initial_target())
        bc.chain         = list(blocks)
        bc._restore_difficulty_state(data)
        bc.reward_pool   = int(data.get("reward_pool", 0))
        bc.account_nonces= defaultdict(int, data.get("account_nonces", {}))
        bc.nfts          = nfts_from_snapshot(data.get("nfts"))
        bc.registry      = ValidatorRegistry.from_dict(data.get("registry", {}))
        bc.governance    = Governance.from_dict(data.get("governance", {}))
        bc.assets        = AssetState.from_dict(data.get("assets", {}))
        bc.mining_pool   = (MiningPool.from_dict(data["mining_pool"]) if data.get("mining_pool") else None)
        bc.utxo          = UTXOSet.from_dict(data.get("utxo", {}))
        bc.checkpoints   = CheckpointManager()
        bc.checkpoints.HARDCODED[0] = bc.chain[0].hash
        bc.chain_id      = data.get("chain_id", "")
        bc.pending_tx    = []
        bc.orphan_blocks = {}
        bc.side_blocks   = {}
        bc.fee_market    = FeeMarket()
        bc.store         = None
        bc.confirmed_tx_hashes = set()
        bc._tx_index = defaultdict(list)
        bc._txh_index = {}
        if index:                                   # O(chain length): a reorg passes index=False (see _anchor_shadow)
            for blk in bc.chain:
                bc._index_block_txs(blk)
                bc._remember_confirmed(tx.tx_hash() for tx in blk.transactions)
        bc._restore_lock_weights(data)
        bc.__dict__["_claimed"] = {str(k): int(v) for k, v in (data.get("claimed") or {}).items()}
        return bc

    def _restore_lock_weights(self, data: dict) -> None:
        """The lock-weight history from a snapshot. A snapshot written before rules v13 has none: the history then starts
        at the snapshot's own height (its weights are the current ones), and lock_weights_at answers None below it."""
        if "lockw_hist" in data:
            self.__dict__["_lockw_hist"] = [(int(h), {k: int(v) for k, v in ws.items()}) for h, ws in data["lockw_hist"]]
            self.__dict__["_lockw_from"] = int(data.get("lockw_from", 0))
        else:
            self.__dict__["_lockw_hist"] = [(self.height, dict(self.lock_weights()))]
            self.__dict__["_lockw_from"] = self.height

    def _anchor_shadow(self, fork_at: int):
        """A fresh Blockchain holding the state at the newest anchor below `fork_at` (None = none: replay from genesis).
        Its address index is left EMPTY (rebuilding it walked every block of the chain, under the node lock, on every
        reorg): _adopt_chain keeps our own index and only corrects the blocks that changed. Its confirmed-hash set is ours
        minus the blocks above the anchor, which the replay adds back."""
        from collections import deque
        for h, hsh, data in reversed(self.__dict__.get("_anchors", [])):
            if h < fork_at and h < len(self.chain) and self.chain[h].hash == hsh:
                data = self._anchor_state(h, hsh, data)
                if data is None:
                    continue
                shadow = self._from_snapshot(data, self.chain[:h + 1], self.testnet, index=False)
                above = {tx.tx_hash() for blk in self.chain[h + 1:] for tx in blk.transactions}
                shadow.confirmed_tx_hashes = {x for x in self.confirmed_tx_hashes if x not in above}
                order = self.__dict__.get("_confirmed_order")
                shadow.__dict__["_confirmed_order"] = deque(
                    x for x in (order if order is not None else self.confirmed_tx_hashes) if x not in above)
                shadow.__dict__["_partial_index"] = True
                return shadow
        return None

    @classmethod
    def _rebuild_from_blocks(cls, store, testnet: bool) -> "Blockchain":
        """Recompute the whole state from the stored blocks (every consensus rule is applied again), discard the old
        snapshot and write a fresh one. Used when the snapshot is damaged, edited, or --verify-db was asked for."""
        bc = cls(testnet=testnet)
        bc.__dict__["_anchor_from"] = store.tip_height() - C.MAX_REORG_DEPTH - cls.ANCHOR_STEP
        bc.__dict__["_cold_store"] = store           # cool down while replaying: never the whole chain in memory
        for blk in store.iter_blocks(1):
            ok, msg = bc.submit_block(blk, _trusted_replay=True)
            if not ok:
                print(f"  WARNING: replay stopped at block #{blk.index}: {msg} -- the database is backed up to "
                      f"{store.quarantine_from(blk.index)} and cut there (will re-sync from peers)")
                break
        bc.store = store
        bc._cool()
        store.save_state_snapshot(bc.height, bc._state_snapshot_dict())
        bc._store_anchors()
        return bc

    def flush_state(self):
        """Write the chainstate snapshot now (call on clean shutdown)."""
        if self.store:
            self.store.save_state_snapshot(self.height, self._state_snapshot_dict())
            self._state_dirty = False

    def attach_store(self, db_path: str):
        """
        One-time migration: take an in-memory chain (e.g. loaded from the old
        chain.json) and persist it into a fresh SQLite ChainStore, exactly as it
        is (no re-validation -- blocks and state are copied verbatim).
        """
        from .storage import ChainStore
        store = ChainStore(db_path)
        if store.tip_height() >= 0:
            store.close()
            raise ValueError(f"{db_path} already contains a chain")
        for blk in self.chain:
            store.append_block(blk)
        store.save_state_snapshot(self.height, self._state_snapshot_dict())
        self.store = store

    def close(self):
        """Properly close the SQLite connection if there is a store."""
        if self.store:
            self.store.close()
            self.store = None

    # ── Save/Load ─────────────────────────────────────────────
    def save(self, path):
        import os
        from datetime import datetime
        data = {
            "version":        "2.0",
            "testnet":        self.testnet,
            "prune_blocks":   self.prune_blocks,
            "difficulty":     self.difficulty,
            **self._difficulty_state(),
            "reward_pool":    self.reward_pool,
            "account_nonces": dict(self.account_nonces),
            "registry":       self.registry.to_dict(),
            "governance":     self.governance.to_dict(),
            "assets":         self.assets.to_dict(),
            "mining_pool":    self.mining_pool.to_dict() if self.mining_pool else None,
            "nfts":           {k:v.to_dict() for k,v in self.nfts.items()},
            "utxo":           self.utxo.to_dict(),
            "chain_id":       self.chain_id,
            "chain":          [b.to_dict() for b in self.chain],
            "pending_tx":     [tx.to_dict() for tx in self.pending_tx],
        }
        with open(path,"w") as f: json.dump(data,f,indent=2)
        # Auto backup (gzip-compressed, every 30 min, keeps 6 hours)
        try:
            import gzip
            now  = time.time()
            dir_ = os.path.dirname(path) or "."
            marker = os.path.join(dir_, ".last_backup_ts")
            should_backup = True
            if os.path.exists(marker):
                try:
                    with open(marker) as f:
                        last_ts = float(f.read().strip() or 0)
                    should_backup = (now - last_ts) >= 1800
                except Exception:
                    should_backup = True
            if should_backup:
                ts  = datetime.now().strftime("%Y%m%d_%H%M")
                bak = os.path.join(dir_,f"backup_{ts}_b{self.height}.json.gz")
                with gzip.open(bak,"wt") as f: json.dump(data,f)
                with open(marker,"w") as f: f.write(str(now))
                cutoff = now - 6*3600
                for fn in os.listdir(dir_):
                    if fn.startswith("backup_") and (fn.endswith(".json") or fn.endswith(".json.gz")):
                        fp = os.path.join(dir_,fn)
                        if os.path.getmtime(fp) < cutoff:
                            try: os.remove(fp)
                            except: pass
        except Exception: pass

    @classmethod
    def load(cls, path, testnet=False):
        with open(path) as f: data=json.load(f)
        from .models import Block, Transaction
        from .nft import ArtNFT
        bc = cls.__new__(cls)
        bc.testnet       = data.get("testnet", testnet)
        bc.prune_blocks  = 0               # never restore a pruning setting (see __init__)
        bc.chain         = [Block.from_dict(b) for b in data["chain"]]
        bc.pending_tx    = [Transaction.from_dict(t) for t in data.get("pending_tx",[])]
        bc.difficulty    = data.get("difficulty") or target_to_compact(initial_target())
        bc._restore_difficulty_state(data)
        bc.reward_pool   = int(data.get("reward_pool", 0))
        bc.account_nonces= defaultdict(int,data.get("account_nonces",{}))
        bc.nfts          = nfts_from_snapshot(data.get("nfts"))
        bc.registry      = ValidatorRegistry.from_dict(data.get("registry",{}))
        bc.governance    = Governance.from_dict(data.get("governance", {}))
        bc.assets        = AssetState.from_dict(data.get("assets", {}))
        bc.mining_pool   = (MiningPool.from_dict(data["mining_pool"])
                           if data.get("mining_pool") else None)
        bc.utxo          = UTXOSet.from_dict(data.get("utxo",{}))
        bc.checkpoints   = CheckpointManager()
        bc.chain_id      = data.get("chain_id", "")
        # `store` (SQLite persistence handle, Step 3) was never set
        # at all here -- cls.__new__(cls) bypasses __init__ entirely, so any
        # code later checking `if self.store:` (e.g. every submit_block())
        # would raise AttributeError the moment a loaded chain tried to
        # accept its next block.
        bc.store         = None
        # Rebuild TX index
        bc._tx_index = defaultdict(list)
        bc._txh_index = {}
        for blk in bc.chain:
            bc._index_block_txs(blk)
        bc.orphan_blocks         = {}
        bc.side_blocks           = {}
        bc.confirmed_tx_hashes   = set()
        bc.fee_market            = FeeMarket()
        # Rebuild the confirmed TX hash set
        for blk in bc.chain:
            bc._remember_confirmed(tx.tx_hash() for tx in blk.transactions)
        return bc

    @property
    def params_hash(self) -> str:
        """Hash of the consensus parameters: exchanged in the P2P handshake (peers with other parameters would fork silently)."""
        from .consensus_params import params_hash
        return params_hash()

    @staticmethod
    def _max_plausible_length() -> int:
        """Most blocks a real chain can have by now: it started at LAUNCH_TIMESTAMP and difficulty keeps the pace near
        TARGET_BLOCK_TIME, so 20x that pace for the whole time is already absurd. A peer announcing more is lying, whatever it
        serves afterwards. (Networks without a launch time, i.e. testnet/regtest, are bounded by MAX_RESYNC_BYTES only.)"""
        import time
        if not C.LAUNCH_TIMESTAMP:
            return 1 << 62
        elapsed = max(int(time.time()) + int(C.MAX_FUTURE_DRIFT) - int(C.LAUNCH_TIMESTAMP), 0)
        return 20 * elapsed // max(int(C.BLOCK_TIME), 1) + 10_000

    @staticmethod
    def _block_signature_problem(block: Block) -> Optional[str]:
        """Stateless check of every transaction signature in `block` (the coinbase, index 0, has none)."""
        from .sigscheme import verify_sender, FORMAT, MISMATCH, SCHEME
        for tx in block.transactions[1:]:
            if not tx.signature or not tx.public_key:
                return "Signature and public key required"
            ok, kind, msg = verify_sender(tx.sender, tx.public_key, tx.signature, tx.tx_hash())
            if not ok:
                if kind == FORMAT:
                    return "Invalid public key format"
                if kind == MISMATCH:
                    return "Public key does not match sender address"
                if kind == SCHEME:
                    return msg
                return f"Bad signature: {msg}"
        return None

    @classmethod
    def _block_witness_problem(cls, block: Block) -> Optional[str]:
        """Everything about a block that its hash does not cover, or covers only through the merkle root, checked without chain
        state before the block may enter a cache: the transaction list, every signature, and the minimum fee (it depends on
        the length of the signature, which has two valid encodings).

        The coinbase is not signed and its hash leaves out these two fields: anyone could fill them in a copy of a real block with
        up to 1 MB of junk, without proof of work, and every node that saw the copy first stored and relayed it. They are empty."""
        bad = block.body_problem()
        if bad:
            return bad
        if block.transactions and (block.transactions[0].signature or block.transactions[0].public_key):
            return "Invalid coinbase: it carries no signature or public key"
        for tx in block.transactions[1:]:
            if tx.tx_type in FEE_TYPES and tx.fee < tx.calc_min_fee():
                return "Fee too low"
        return cls._block_signature_problem(block)

    @staticmethod
    def _cache_put(cache: dict, cap: int, block: Block) -> bool:
        """Insert `block` (by hash) into a bounded cache, evicting the block with
        the least claimed work. False = refused (cache full of better blocks)."""
        if block.hash in cache:
            return True
        # besides the number of blocks, a budget on their transactions (~0.6 KB each): 2048 blocks of 1 MB would be 2 GB
        budget = C.MAX_SIDE_BLOCK_TXS
        used = sum(len(getattr(b, "transactions", ())) for b in cache.values())
        while len(cache) >= cap or (cache and used + len(getattr(block, "transactions", ())) > budget):
            worst = min(cache.values(), key=lambda b: block_work(b.difficulty))
            if block_work(block.difficulty) <= block_work(worst.difficulty):
                return False
            cache.pop(worst.hash, None)
            used -= len(getattr(worst, "transactions", ()))
        cache[block.hash] = block
        return True

    def _reconsider_descendants(self, block: Block) -> Tuple[bool, str]:
        """`block` just became known: every branch that was waiting for it as an
        ancestor is evaluated now (instead of waiting for yet another block)."""
        kids: Dict[str, list] = defaultdict(list)
        for b in self.side_blocks.values():
            kids[b.previous_hash].append(b)
        stack, leaves, seen = [block.hash], [], 0
        while stack and seen < C.MAX_SIDE_BLOCKS:
            h = stack.pop(); seen += 1
            ch = kids.get(h, [])
            if not ch and h != block.hash:
                leaves.append(h)
            stack.extend(c.hash for c in ch)
        for h in leaves:
            b = self.side_blocks.get(h)
            if b is not None:
                ok, msg = self._consider_side_branch(b)
                if ok:
                    return True, msg
        return False, "no heavier branch"

    def evict_pending(self, hash_prefix: str) -> int:
        """Drop the pending transaction(s) / attestation(s) whose hash starts with ``hash_prefix``.
        Used by the mining loop when our own node refuses the block we mined because of that entry."""
        hash_prefix = str(hash_prefix)
        if len(hash_prefix) < 6:
            return 0
        with self._lock:
            keep = [t for t in self.pending_tx if not t.tx_hash().startswith(hash_prefix)]
            n = len(self.pending_tx) - len(keep)
            self.pending_tx = keep
            for k in [k for k, a in self.attestation_pool.items() if a.tx_hash().startswith(hash_prefix)]:
                self.attestation_pool.pop(k, None)
                n += 1
            return n

    def _remember_confirmed(self, hashes) -> None:
        """Record confirmed tx hashes in INSERTION order and forget the OLDEST
        ones past 100k (the old code trimmed an unordered set, i.e. dropped
        arbitrary entries). Replays are stopped by nonces; this set is only the
        cheap first line of defence."""
        order = self.__dict__.get("_confirmed_order")
        if order is None:
            order = self.__dict__["_confirmed_order"] = deque(self.confirmed_tx_hashes)
        for h in hashes:
            if h not in self.confirmed_tx_hashes:
                self.confirmed_tx_hashes.add(h)
                order.append(h)
        if len(order) > 100_000:
            while len(order) > 80_000:
                self.confirmed_tx_hashes.discard(order.popleft())

    @staticmethod
    def _art_of(block) -> dict:
        """The block's aesthetic score, from its art seed (rules v14); "art_hash" is the seed when it is not the block hash,
        so that explorers and wallets draw the same picture the score was computed from."""
        from .poaw import art_seed
        seed = art_seed(block.hash, block.index)
        sc = aesthetic_score(seed)
        if seed != block.hash:
            sc["art_hash"] = seed
        return sc

    @staticmethod
    def _work_sum(blocks) -> int:
        from .difficulty import block_work
        return sum(block_work(b.difficulty) for b in blocks)

    @staticmethod
    def _work(blocks) -> int:
        from .difficulty import block_work
        return sum(block_work(b.difficulty) for b in blocks[1:])

    def _consider_side_branch(self, block: Block) -> Tuple[bool, str]:
        """Walk the competing branch back to the main chain; if it carries more
        cumulative work than the main chain from the fork point, reorganize."""
        if not self.chain or self.chain[0].index != 0:
            return False, "pruned"
        branch, cur = [block], block
        fork_at = None
        for _ in range(C.MAX_SIDE_BLOCKS):
            pidx = cur.index - 1
            if 0 <= pidx < len(self.chain) and self.chain[pidx].hash == cur.previous_hash:
                fork_at = pidx + 1
                break
            par = self.side_blocks.get(cur.previous_hash)
            if par is None or par.index != cur.index - 1:
                return False, "parent unknown"
            branch.append(par)
            cur = par
        if fork_at is None:
            return False, "branch too long"
        branch.reverse()
        heavier = self._work_sum(branch) > self._work_sum(self.chain[fork_at:])
        if fork_at < len(self.chain) - C.MAX_REORG_DEPTH:
            return self._refused(heavier, block, fork_at, "fork deeper than the finality depth "
                                 f"({len(self.chain) - fork_at} blocks; tools/rollback_chain.py on the losing node)")
        if fork_at <= self.locked_height:
            return self._refused(heavier, block, fork_at, f"fork below a ChainLock (block #{self.locked_height} is locked)")
        hard = max(self.checkpoints.HARDCODED, default=0)
        if fork_at < hard:
            return self._refused(heavier, block, fork_at, "fork before a hardcoded checkpoint")
        branch_locked = self._branch_lock(branch, fork_at)
        if not heavier and not branch_locked:
            return False, "less work"
        if not branch_locked:
            c = self._branch_ilock_conflict(branch)
            if c is not None:
                lead = self._ilock_grace_passed(branch, fork_at)
                if not lead:
                    return self._refused(True, block, fork_at, f"branch conflicts with an InstantLock this node holds "
                                         f"({c[0][:16]}... nonce {c[1]}); followed only once it leads by more than "
                                         f"{self.ILOCK_FORKCHOICE_GRACE} blocks of work or carries a ChainLock")
                print(f"  ⚠  following a branch that conflicts with an InstantLock this node holds ({c[0][:16]}... nonce "
                      f"{c[1]}): it leads by more than {self.ILOCK_FORKCHOICE_GRACE} blocks of work and no ChainLock "
                      f"settles the race (fork at block {fork_at})", flush=True)
        ok, msg = self._adopt_chain(self.chain[:fork_at] + branch, fork_at)
        if not ok:
            # The caller answers "Orphan block" for every block whose branch was not adopted, so without this line a
            # failed reorg onto a heavier branch is invisible (testnet: a node stayed on its own fork with nothing logged).
            self.__dict__["last_reorg_error"] = f"#{block.index} (fork at {fork_at}): {msg}"
            if self.__dict__.get("_last_reorg_logged") != msg:
                self.__dict__["_last_reorg_logged"] = msg
                print(f"  ⚠  reorg onto a heavier branch (fork at block {fork_at}, tip #{block.index}) failed: {msg}",
                      flush=True)
        return ok, msg

    # InstantLock fork choice (node policy): a branch that contradicts a lock this node holds is not followed while it
    # leads by up to this many blocks of work and carries no ChainLock. Beyond that it is followed (with a warning): with
    # validators working, the locked side gets a ChainLock within CHAINLOCK_DEPTH blocks and wins; without one, holding
    # out for ever split testnet 3 in two (19 December: each node held a different view of the locks, no side could get a
    # ChainLock, and after MAX_REORG_DEPTH blocks they could never re-join).
    ILOCK_FORKCHOICE_GRACE = 12

    def _ilock_grace_passed(self, branch: list, fork_at: int) -> bool:
        ours = self._work_sum(self.chain[fork_at:])
        per_block = self._work_sum(self.chain[-1:]) or 1
        return self._work_sum(branch) - ours > self.ILOCK_FORKCHOICE_GRACE * per_block

    def _refused(self, heavier: bool, block, fork_at: int, why: str) -> Tuple[bool, str]:
        """Refuse a competing branch; a HEAVIER one is logged (once per reason), so that a node staying on its own branch
        says why. Testnet 3 split for an hour without a single line in either node's log."""
        if heavier:
            self.__dict__["last_reorg_error"] = f"#{block.index} (fork at {fork_at}): {why}"
            if self.__dict__.get("_last_refusal_logged") != why:
                self.__dict__["_last_refusal_logged"] = why
                print(f"  ⚠  not following a heavier branch (fork at block {fork_at}, its tip #{block.index}): {why}",
                      flush=True)
        return False, why

    def _branch_lock(self, branch: list, fork_at: int) -> Optional[Block]:
        """A competing branch that carries a ChainLock (validators with > 2/3 of the weight attested one of its blocks, deep
        enough) wins even with less work: a lock means those validators settled the race, and following it is how two halves
        of a split network re-join. Our own lock was checked first (fork_at > locked_height), and two conflicting locks need
        validators with > 1/3 of the weight to sign two blocks at one height, which is slashable."""
        ws = self.lock_weights()
        return self._locked_in(list(branch), ws, fork_at - 1) if ws else None

    def try_replace_chain(self, candidate_data: list, force_deep: bool = False) -> Tuple[bool, str]:
        with self._lock:
            return self._try_replace_chain(candidate_data, force_deep)

    def _try_replace_chain(self, candidate_data: list, force_deep: bool = False) -> Tuple[bool, str]:
        """Validate a full chain received from a peer FROM GENESIS and switch
        to it if it carries MORE CUMULATIVE WORK than ours (not merely more
        blocks)."""
        try:
            candidate = [Block.from_dict(d) for d in candidate_data]
        except Exception as e:
            return False, f"Candidate chain format invalid: {e}"
        if not candidate or candidate[0].hash != self.chain[0].hash:
            return False, "Candidate chain has a different genesis (different network)"
        fork_at = len(self.chain)
        for i in range(min(len(self.chain), len(candidate))):
            if self.chain[i].hash != candidate[i].hash:
                fork_at = i
                break
        if self._work(candidate) <= self._work(self.chain) and not (
                fork_at > self.locked_height and fork_at < len(candidate) and self._branch_lock(candidate[fork_at:], fork_at)):
            return False, (f"Candidate chain shorter/equal length: "
                           f"{len(candidate)} <= {len(self.chain)} (not more work)")
        if fork_at < len(self.chain) - C.MAX_REORG_DEPTH and not force_deep:
            # M2: after a network partition longer than the finality depth the two sides never re-merge by themselves. The
            # operator of the node on the losing side can then accept the heavier chain explicitly (POST /node/sync
            # {"force_deep": true}, local only) -- still never below a ChainLock and never across a hardcoded checkpoint.
            return False, f"Reorg rejected: deeper than the finality depth (fork at #{fork_at})"
        if fork_at <= self.locked_height:
            return False, f"Reorg rejected: block #{self.locked_height} is ChainLocked (fork at #{fork_at})"
        if fork_at < max(self.checkpoints.HARDCODED, default=0):
            return False, f"Reorg rejected: cannot roll back to before a checkpoint, to block #{fork_at}"
        if (fork_at < len(candidate) and self._branch_ilock_conflict(candidate[fork_at:])
                and not self._branch_lock(candidate[fork_at:], fork_at)
                and not self._ilock_grace_passed(candidate[fork_at:], fork_at)):
            return False, "Reorg rejected: the candidate chain conflicts with an InstantLock"
        return self._adopt_chain(candidate, fork_at)

    def _take_state(self, shadow: "Blockchain") -> None:
        """Make the whole consensus state of `shadow` (a freshly replayed chain) ours."""
        self.chain               = shadow.chain
        self.utxo                = shadow.utxo
        self.registry            = shadow.registry
        self.nfts                = shadow.nfts
        self.reward_pool         = shadow.reward_pool
        self.account_nonces      = shadow.account_nonces
        self.checkpoints         = shadow.checkpoints
        self.confirmed_tx_hashes = shadow.confirmed_tx_hashes
        self.__dict__["_confirmed_order"] = shadow.__dict__.get("_confirmed_order")
        self.difficulty          = shadow.difficulty
        self.anchor_target       = shadow.anchor_target
        self.anchor_time         = shadow.anchor_time
        self.governance          = shadow.governance
        self.assets              = shadow.assets
        self.attest_book         = shadow.attest_book
        self.attestation_pool    = {}
        self._tx_index           = shadow._tx_index
        self._txh_index          = getattr(shadow, "_txh_index", {})
        self.fee_market          = shadow.fee_market
        self.__dict__["_lockw_hist"] = list(shadow.__dict__.get("_lockw_hist", []))
        self.__dict__["_lockw_from"] = shadow.__dict__.get("_lockw_from", 0)
        self.__dict__["_claimed"] = {**self.__dict__.get("_claimed", {}), **shadow.__dict__.get("_claimed", {})}

    def _recover_after_internal_error(self, err: Exception, n0: int) -> Tuple[bool, str]:
        """Audit #6: an UNEXPECTED exception (AssertionError, ZeroDivisionError, ...) while a block was being applied could
        leave the state half-updated. Rebuild the whole state from the blocks that were already accepted (every block
        is re-validated by a fresh node) and report the block as invalid."""
        self.__dict__.pop("_applying", None)
        msg = f"Internal error while applying block ({type(err).__name__}: {err})"
        keep = list(self.chain[:n0])
        if not keep or keep[0].index != 0:
            self.__dict__["needs_restart"] = True      # pruned in memory: cannot replay here, reload from disk
            return False, msg + "; state may be inconsistent: restart the node to reload it from disk"
        shadow = Blockchain(testnet=self.testnet, prune_blocks=0)
        for blk in keep[1:]:
            ok, why = shadow.submit_block(blk)
            if not ok:
                self.__dict__["needs_restart"] = True
                return False, msg + f"; recovery stopped at block {blk.index}: {why}"
        self._take_state(shadow)
        return False, msg + "; state restored"

    def _adopt_chain(self, candidate: list, fork_at: int) -> Tuple[bool, str]:
        """Re-validate `candidate` from genesis on a fresh Blockchain (every rule
        applies) and, if it is valid, make it ours. Work-gated by the callers, so
        the O(n) replay is only ever paid by a branch that really out-worked us."""
        shadow = None
        try:
            shadow = self._anchor_shadow(fork_at)
        except Exception:                    # a damaged anchor is never fatal: replay from genesis instead
            shadow = None
        start = shadow.height + 1 if shadow is not None else 1
        from_genesis = start == 1
        if shadow is None:
            shadow = Blockchain(testnet=self.testnet, prune_blocks=0)
        if self.__dict__.get("_no_anchors"):
            shadow.__dict__["_no_anchors"] = True
        # only the anchors a later reorg can still use: a replay from genesis used to serialise the whole state every
        # ANCHOR_STEP blocks of the entire chain
        shadow.__dict__["_anchor_from"] = len(candidate) - 1 - C.MAX_REORG_DEPTH - self.ANCHOR_STEP
        self.__dict__["last_replay"] = len(candidate) - start
        for i, blk in enumerate(candidate):
            if i < start:
                continue
            ok, msg = shadow.submit_block(blk)
            if not ok:
                if "too far in the future" in str(msg):
                    # TIME-DEPENDENT, not invalid: the block becomes valid once our clock catches up. Blacklisting it
                    # split a testnet for good -- the heavier branch could never be adopted again (Bitcoin Core treats
                    # BLOCK_TIME_FUTURE the same way: rejected now, never marked invalid).
                    return False, f"Candidate block #{i} not yet acceptable: {msg}"
                bad = self.__dict__.setdefault("_bad_blocks", set())
                if len(bad) > 10_000:
                    bad.clear()
                bad.add(blk.hash)                       # never replay this branch again
                self.side_blocks.pop(blk.hash, None)
                return False, f"Candidate block #{i} invalid: {msg}"
        old_tail = list(self.chain[fork_at:])          # blocks leaving the main chain
        old_anchors = [a for a in self.__dict__.get("_anchors", []) if a[0] < fork_at]
        partial = shadow.__dict__.get("_partial_index")
        own_index, own_txh = self._tx_index, self._txh_index
        self._take_state(shadow)
        if partial:
            # the shadow indexed only what it replayed: keep our index, take out the blocks that left, add the new ones
            self._tx_index, self._txh_index = own_index, own_txh
            for blk in reversed(old_tail):
                self._unindex_block_txs(blk)
            for blk in self.chain[fork_at:]:
                self._index_block_txs(blk)
        self.__dict__["_anchors"] = old_anchors + [a for a in shadow.__dict__.get("_anchors", []) if a[0] >= fork_at]
        self._store_anchors()
        self.__dict__["_cool_from"] = 1                # a replay from genesis gives back whole blocks: sweep once
        if from_genesis:
            self.__dict__.pop("_frozen", None)         # ...and they are counted again as they cool
        ws = self.lock_weights()                               # a lock the adopted branch carries (Rust `adopt_chain`)
        lk = self._locked_in(self.chain[fork_at:], ws, self.locked_height) if ws else None
        if lk is not None:
            self.__dict__["_locked_height"] = lk.index
            self.__dict__["_locked_hash"] = lk.hash
        # Blocks that are main-chain now are no longer side blocks / orphans;
        # blocks that just LEFT the main chain become side blocks, so a later
        # re-reorganisation back onto that branch is possible.
        new_hashes = {b.hash for b in self.chain[fork_at:]}
        for h in list(self.side_blocks):
            if h in new_hashes or self.side_blocks[h].index < fork_at - C.MAX_REORG_DEPTH:
                self.side_blocks.pop(h, None)
        for h in new_hashes:
            self.orphan_blocks.pop(h, None)
        for blk in old_tail:
            if blk.hash not in new_hashes:
                self._cache_put(self.side_blocks, C.MAX_SIDE_BLOCKS, blk)
        # Mempool: drop what the new chain already confirmed or made stale, then
        # put the transactions of the disconnected blocks BACK (coinbase and
        # attestations excluded), in block order so per-sender nonces stay in
        # sequence. Each one is re-validated against the new state; those that
        # became invalid (double-spent on the winning branch, balance gone, ...)
        # are silently dropped -- exactly what Bitcoin Core does.
        self.pending_tx = [tx for tx in self.pending_tx
                           if tx.tx_hash() not in self.confirmed_tx_hashes and
                           not (tx.tx_type in USER_TYPES and
                                tx.nonce <= self.account_nonces[tx.sender])]
        restored = 0
        for blk in old_tail:
            for tx in blk.transactions:
                if tx.tx_type in USER_TYPES and tx.tx_hash() not in self.confirmed_tx_hashes:
                    try:
                        ok, _ = self._add_transaction(tx, _readd=True)
                    except Exception:
                        ok = False
                    restored += 1 if ok else 0
        self.reorg_restored_txs = restored
        if self.store:
            self.store.truncate_from(fork_at)
            for blk in self.chain[fork_at:]:
                self.store.append_block(blk)
            self.store.save_state_snapshot(self.height, self._state_snapshot_dict())
        return True, f"Reorg successful: {fork_at} -> {self.height} (+{len(candidate)-fork_at} blocks)"

    @classmethod
    def resync(cls, peers: List[str], testnet: bool = False) -> Optional[list]:
        """
        Fetch the raw data of the longest (reported) chain from peers.
        #1: the `/chain` endpoint returns a "blocks" key, but this
        used to look for "chain" -- so it never found anything, ever.
        #2: `/chain?size=` is capped at 500, so a single request
        can never return an entire long chain -- paginate by offset to
        collect every block.
        #3 (Sybil/eclipse protection): this function ONLY fetches
        data, it grants NO trust whatsoever. The returned data must never
        be absorbed into local state without first being passed through
        `try_replace_chain()` for full validation.
        """
        import requests as hr
        PAGE = 100                      # = the most /chain?size= returns (explorer/server.py); asking for more leaves gaps
        MAX_BYTES = C.MAX_RESYNC_BYTES  # a lying peer cannot make us hold more than this in memory
        base = lambda peer: peer if "://" in peer else f"http://{peer}"       # a full https:// URL is accepted as is
        best_len = 0; best_peer = None
        for peer in peers:
            try:
                r = hr.get(f"{base(peer)}/chain?size=1", timeout=10)
                d = r.json()
                n = d.get("length", 0)
                if isinstance(n, int) and not isinstance(n, bool) and n > best_len and n <= Blockchain._max_plausible_length():
                    best_len = n; best_peer = peer
            except Exception:
                pass
        if not best_peer:
            return None

        blocks: list = []
        received = 0
        while len(blocks) < best_len:
            offset = max(best_len - len(blocks) - PAGE, 0)
            size   = min(PAGE, best_len - len(blocks))
            try:
                r = hr.get(f"{base(best_peer)}/chain?size={size}&offset={offset}", timeout=30)
                received += len(r.content)
                if received > MAX_BYTES:
                    return None         # the peer announced an absurd chain: refuse the whole download
                page_blocks = r.json().get("blocks", [])
                if not page_blocks or len(page_blocks) > size:
                    break
                blocks = page_blocks + blocks
            except Exception:
                break
        return blocks or None
