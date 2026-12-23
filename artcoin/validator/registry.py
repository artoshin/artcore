"""ArtCoin — Validator Registry (DPoS + Yuma consensus)

Unit note: this subsystem works in plain ART amounts (float), not artoshi.
It is the one part of ArtCoin that predates the artoshi/int-ledger fix
elsewhere  -- rebuilding it to match the existing, fully-specified
test suite (test_validator.py) turned out to be the only way to make an
unambiguous, checkable implementation, since the artoshi-based rewrite in
an earlier pass silently invented a different API (reputation,
emission_weight, era_requirements, unbonding_queue) that the tests never
exercised. blockchain.py converts ART <-> artoshi at the boundary (see
core/blockchain.py's `_bal_art` helper and every registry.* call site)
so the core ledger (Transaction/Block/UTXO) stays int-artoshi throughout.
"""

import hashlib, time
import math
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple
from collections import defaultdict

from ..core import constants as C
from ..core.units import artoshi_to_art
from ..core.fixed import to_sat as _sat, from_sat as _art, to_bps as _bps, BPS

MIN_ACTIVE_BLOCKS = 100    # minimum blocks before becoming active

MIN_COMMISSION = 0.0
MAX_COMMISSION = 0.50
COMMISSION_CHANGE_COOLDOWN = 1000   # blocks -- prevents a validator from
                                     # advertising a low commission to attract
                                     # stakers, then immediately jacking it up

# NO SLASHING in v1 (docs/18-v1-decisions.md): validators do not vote on consensus (blocks are PoW, fork choice is by work);
# an attestation only proves liveness for rewards, and a validator that misses epochs (< 80% uptime) simply earns nothing.
# `reputation` and `slash_count` stay in the record (and the state hash) for a future version; nothing changes them.


# -- Validator display names -------------------------------------------------
# A validator may register under a name (e.g. a company or brand) so stakers can
# recognise it. Names are first-come-first-served and UNIQUE, and can be set
# only once (no bait-and-switch after building a reputation). The chain does not
# verify that a name is really owned by that company -- it only prevents two
# validators from using the same (or a look-alike) name.
NAME_MIN_LEN, NAME_MAX_LEN = 3, 32
_NAME_PUNCT    = set(" -_.&'")
_RESERVED_KEYS = {"artcoin", "artcoinfoundation", "artcoinofficial", "official",
                  "admin", "administrator", "genesis", "validator", "foundation",
                  "team", "support"}


# The name rules are CONSENSUS (they decide whether a registration is valid), so they must not depend on a
# Unicode database that differs between Python versions and from other implementations (str.isalnum,
# unicodedata.name, NFKC, casefold all do). They are an explicit table instead:
#   letters: ASCII A-Z a-z, and the Cyrillic of Russian + Mongolian (U+0410-044F, Ёё, Өө, Үү)
#   digits : ASCII 0-9          punctuation: space - _ . & '
# Latin and Cyrillic letters may not be mixed (look-alike protection). Other scripts can be added later by
# extending these tables -- together with the Rust core (artcoin-rs/consensus/src/names.rs).
_CYR_RANGES = ((0x0410, 0x044F),)
_CYR_SINGLE = {0x0401, 0x0451, 0x04E8, 0x04E9, 0x04AE, 0x04AF}
# str.split() separators (== str.isspace()); listed explicitly so the rule is not tied to a Unicode version
_SPACE_CPS = {0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x85, 0xA0, 0x1680,
              *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000}


def _is_latin(ch: str) -> bool:
    return "a" <= ch <= "z" or "A" <= ch <= "Z"


def _is_cyrillic(ch: str) -> bool:
    o = ord(ch)
    return o in _CYR_SINGLE or any(a <= o <= b for a, b in _CYR_RANGES)


def _fold(ch: str) -> str:
    """Case folding for the allowed alphabet only."""
    o = ord(ch)
    if "A" <= ch <= "Z":
        return chr(o + 32)
    if 0x0410 <= o <= 0x042F:
        return chr(o + 32)
    return {0x0401: "\u0451", 0x04E8: "\u04E9", 0x04AE: "\u04AF"}.get(o, ch)


def _collapse_ws(raw: str) -> str:
    out, cur = [], []
    for ch in raw:
        if ord(ch) in _SPACE_CPS:
            if cur:
                out.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return " ".join(out)


def _name_key(clean: str) -> str:
    """Uniqueness 'skeleton': case-folded with separators removed, so
    'Acme Corp', 'acme-corp' and 'ACME_CORP' are the same name."""
    return "".join(f for f in map(_fold, clean) if f not in _NAME_PUNCT)


def validate_validator_name(raw) -> Tuple[bool, str]:
    """(ok, cleaned_name) or (False, error message)."""
    if not isinstance(raw, str):
        return False, "Name must be text"
    clean = _collapse_ws(raw)                        # trim + collapse whitespace
    if not (NAME_MIN_LEN <= len(clean) <= NAME_MAX_LEN):
        return False, f"Name must be {NAME_MIN_LEN}-{NAME_MAX_LEN} characters"
    for ch in clean:
        if not (_is_latin(ch) or _is_cyrillic(ch) or "0" <= ch <= "9" or ch in _NAME_PUNCT):
            return False, (f"Character {ch!r} is not allowed "
                           f"(Latin or Cyrillic letters, digits, space and - _ . & ' only)")
    alnum = lambda c: _is_latin(c) or _is_cyrillic(c) or "0" <= c <= "9"
    if not (alnum(clean[0]) and alnum(clean[-1])):
        return False, "Name must start and end with a letter or digit"
    if "".join(map(_fold, clean)).startswith("art1"):
        return False, "Name must not look like an address"
    if any(map(_is_latin, clean)) and any(map(_is_cyrillic, clean)):
        return False, "Name must not mix Latin and Cyrillic letters (look-alike protection)"
    if _name_key(clean) in _RESERVED_KEYS:
        return False, "That name is reserved"
    return True, clean


@dataclass
class ValidatorInfo:
    address:       str
    stake:         float
    nft_ids:       List[str]  = field(default_factory=list)
    nft_boost:     int        = 0        # total NFT boost %
    registered_at: int        = 0        # block height
    active:        bool       = True
    reputation:    float      = 100.0    # 0-100, decreases on a slash
    ema_bond:      float      = 1.0      # Yuma EMA bond weight
    total_earned:  float      = 0.0      # total reward earned (ART)
    slash_count:   int        = 0
    exited:        bool       = False
    exit_at:       int        = 0        # exit block height
    commission:    float      = 0.20     # validator's own cut (0.0-0.50)
    commission_updated_at: int = 0       # block height, used for cooldown tracking
    name:          str        = ""       # optional unique display name (set once)

    def is_active(self, current_height: int) -> bool:
        if not self.active or self.exited:
            return False
        if current_height < self.registered_at + MIN_ACTIVE_BLOCKS:
            return False
        return True

    def emission_weight(self) -> float:
        """
        A validator's relative weight, used for reward distribution.
        (1 + nft_boost/100) * ema_bond * (reputation/100)
        -- NFT boost amplifies stake effectiveness, EMA bond reflects
        historical participation, and reputation reflects reliability. At
        reputation 0 a validator earns nothing (a misbehaving validator is
        immediately cut out).
        """
        return (1 + self.nft_boost / 100) * self.ema_bond * (self.reputation / 100)

    def weight_int(self, extra_bond_sat: int = 0) -> int:
        """emission_weight() as an exact integer: (100 + boost) * ema_bond(artoshi)
        * reputation(per mille). Same ratio between validators as the float
        version, but computed without any float arithmetic (fits u128)."""
        # (`extra_bond_sat`: the shielded pool's time-weighted stake of the epoch being settled)
        return (100 + self.nft_boost) * (_sat(self.ema_bond) + int(extra_bond_sat)) * max(int(round(self.reputation * 1000)), 0)

    def effective_stake(self) -> float:
        return self.stake * (1 + self.nft_boost / 100)

    def to_dict(self) -> dict:
        return asdict(self)

    def set_commission(self, new_rate: float, current_height: int) -> Tuple[bool, str]:
        """
        Change the commission rate. Bounds: between MIN_COMMISSION and
        MAX_COMMISSION, and at least COMMISSION_CHANGE_COOLDOWN blocks must
        have passed since the last change (prevents advertising a low
        commission to attract stakers, then immediately jacking it up).
        """
        bps = _bps(new_rate)
        if bps < _bps(MIN_COMMISSION) or bps > _bps(MAX_COMMISSION):
            return False, (f"Commission must be between {MIN_COMMISSION*100:.0f}%-"
                           f"{MAX_COMMISSION*100:.0f}%")
        blocks_since = current_height - self.commission_updated_at
        if self.commission_updated_at > 0 and blocks_since < COMMISSION_CHANGE_COOLDOWN:
            wait = COMMISSION_CHANGE_COOLDOWN - blocks_since
            return False, f"Commission can only change again in {wait} blocks"
        self.commission = bps / BPS               # always a whole number of basis points
        self.commission_updated_at = current_height
        return True, f"Commission changed to {bps/100:.1f}%"

    @classmethod
    def from_dict(cls, d: dict) -> "ValidatorInfo":
        fields = set(cls.__dataclass_fields__)
        return cls(**{k: d[k] for k in d if k in fields})


class ValidatorRegistry:
    """
    DPoS Validator Registry.
    - Validator registration, stake, slash, reward distribution
    - Yuma consensus: weighs validators by reputation-weighted emission weight
    - Unbonding: flat C.VALIDATOR_UNBONDING blocks (10) in every era
    """

    def __init__(self):
        self.validators:      Dict[str, ValidatorInfo]         = {}
        self.staker_balances: Dict[str, Dict[str, float]]       = defaultdict(dict)
        self.staker_rewards:  Dict[str, float]                  = defaultdict(float)
        self.unbonding_queue: List[dict]                        = []
        # Uptime epochs (C.EPOCH_BLOCKS blocks each). epochs[n] = {"pool": int
        # artoshi, "heights": blocks that carried a pool, "attested": {addr: n}}.
        # Settled ATTEST_WINDOW-1 blocks after the epoch's last block, once the
        # last attestations are in.
        self.epochs: Dict[int, dict]                            = {}
        # Audit #2 (JIT staking): boundaries[n] = who had how much bonded at the START of epoch n (taken after the last block
        # of epoch n-1). An epoch is paid to stakers by min(balance at its start, balance at its end): stake that arrived
        # after the epoch began (e.g. just before the settlement block, which is known in advance) earns nothing for it.
        # {"ext": {validator: {staker: artoshi}}, "own": {validator: artoshi}}; only the unsettled ones are kept.
        self.boundaries: Dict[int, dict]                        = {}
        # Rules v15: {validator: {staker: least artoshi bonded since the epoch began}} of the delegations that were reduced in the
        # epoch in progress. The two snapshots alone paid a full epoch to whoever was bonded at its two ends only: unstake right
        # after one (10 blocks to unlock), stake again right before the next, and the honest delegators paid for it.
        self.low: Dict[str, Dict[str, int]]                     = {}
        self.pool_rewards_out: Dict[str, int]                   = {}   # artoshi the last settlement gave to shielded pools (taken by the chain)
        # v4 slashing: artoshi of an address locked FOR EVER (SLASH_BPS of a slashed validator's own stake). It stays in the address's
        # UTXOs but can never be spent again: burned, without touching the coins themselves.
        self.slashed: Dict[str, int]                            = {}

    # -- Locked money ------------------------------------------------

    @staticmethod
    def _sat(x: float) -> int:
        return int(round(float(x) * 1e8))

    def _external_sat(self, validator_addr: str) -> int:
        return sum(_sat(a) for a in self.staker_balances.get(validator_addr, {}).values())

    def _self_stake_sat(self, v: "ValidatorInfo") -> int:
        return max(_sat(v.stake) - self._external_sat(v.address), 0)

    def external_stake(self, validator_addr: str) -> float:
        return _art(self._external_sat(validator_addr))

    def self_stake(self, v: "ValidatorInfo") -> float:
        return _art(self._self_stake_sat(v))

    def locked_of(self, address: str) -> int:
        """Artoshi of `address` that are locked right now: its validator stake,
        what it delegated to anyone, and what is still unbonding. Spendable
        balance = UTXO balance - this. Pure function of the registry."""
        tot = 0
        v = self.validators.get(address)
        if v is not None and not v.exited:
            tot += self._sat(self.self_stake(v))
        for d in self.staker_balances.values():
            a = d.get(address)
            if a:
                tot += self._sat(a)
        for e in self.unbonding_queue:
            if e["staker"] == address:
                tot += self._sat(e["amount"])
        tot += int(getattr(self, "slashed", {}).get(address, 0))
        return tot

    def _stake_room_sat(self, validator_addr: str, extra=None) -> Optional[int]:
        """Artoshi the validator may still take before it hits the cap
        (C.STAKE_CAP_PCT of all stake). None = no cap yet (fewer than
        C.STAKE_CAP_MIN_VALIDATORS validators: with a handful of nodes a 15%
        cap could not even be satisfied). Exact integer form of
            a <= (c*total - stake) / (1 - c)     (c in basis points)."""
        live = [x for x in self.validators.values() if not x.exited and x.active]
        if len(live) < C.STAKE_CAP_MIN_VALIDATORS:
            return None
        v = self.validators.get(validator_addr)
        if v is None:
            return None
        # `extra(address)`: stake a validator holds outside the registry (its shielded pool): it counts against the cap too
        add = extra or (lambda a: 0)
        total = sum(_sat(x.stake) + add(x.address) for x in live)
        c = _bps(C.STAKE_CAP_PCT)
        return (c * total - BPS * (_sat(v.stake) + add(v.address))) // (BPS - c)

    def stake_room(self, validator_addr: str) -> Optional[float]:
        room = self._stake_room_sat(validator_addr)
        return None if room is None else _art(room)

    # -- Era requirements ----------------------------------------------

    def era_requirements(self, current_height: int) -> dict:
        """
        The minimum stake and NFT count required for each era.
        Era advances every 210,000 blocks (same as the halving interval).
        stake_required doubles each era, capped at 16x C.VALIDATOR_STAKE_MIN
        (prevents it from becoming impossibly strict as the era grows).

        the base amount is now read from C.VALIDATOR_STAKE_MIN (a
        module attribute, overridable by testnet.py/regtest.py) -- it used
        to be hardcoded to 1024.0 here, so setting a lower stake for
        testnet/regtest mode had no effect at all.
        """
        era  = current_height // C.HALVING_INTERVAL
        base_sat = C.VALIDATOR_STAKE_MIN
        return {
            # constant: 10 burned + 10 locked (no longer grows with the era)
            "nft_burn":       C.VALIDATOR_NFT_BURN,
            "nft_lock":       C.VALIDATOR_NFT_LOCK,
            "nft_required":   C.VALIDATOR_NFT_BURN + C.VALIDATOR_NFT_LOCK,
            "stake_required": _art(min(base_sat << min(era, 4), base_sat * 16)),
            "era":            era,
        }

    # -- Register -----------------------------------------------

    # -- Validator names -------------------------------------------------

    def _check_name(self, raw, address: str) -> Tuple[bool, str]:
        ok, clean = validate_validator_name(raw)
        if not ok:
            return False, clean
        key = _name_key(clean)
        for a, v in self.validators.items():
            if a != address and not v.exited and v.name and _name_key(v.name) == key:
                return False, f"Name '{clean}' is already taken"
        return True, clean

    def set_name(self, address: str, name) -> Tuple[bool, str]:
        """Give an existing validator a name -- only if it has none yet."""
        v = self.validators.get(address)
        if v is None or v.exited:
            return False, "Not a registered validator"
        if v.name:
            return False, "Name already set; it cannot be changed"
        ok, clean = self._check_name(name, address)
        if not ok:
            return False, clean
        v.name = clean
        return True, f"Validator name set to '{clean}'"

    def register(self, address: str, burn_ids: List[str], lock_ids: List[str],
                 nft_store: dict, current_height: int,
                 get_balance, name="") -> Tuple[bool, str]:
        """Become a node validator.

        Entry cost: the stake (min C.VALIDATOR_STAKE_MIN, locked), 10 NFTs
        BURNED, 10 NFTs LOCKED (they give the boost while the node runs and
        are released on exit). The ART burn is a separate on-chain payment made
        by the registration transaction itself. All checks come first; nothing
        changes unless everything is fine."""
        if current_height < C.VALIDATOR_PHASE_START:
            return False, f"Validator phase not started yet (starts at block {C.VALIDATOR_PHASE_START})"

        req = self.era_requirements(current_height)

        if address in self.validators and not self.validators[address].exited:
            return False, "Already registered"
        if address in self.validators and self.validators[address].slash_count > 0:
            return False, "This address was slashed and can never register again"

        clean_name = ""
        if name not in ("", None):
            ok, clean_name = self._check_name(name, address)
            if not ok:
                return False, clean_name              # nothing burned/changed

        bal = get_balance(address)
        if _sat(bal) < _sat(req["stake_required"]):
            return False, f"Insufficient stake: {bal:.4f} < {req['stake_required']:.4f}"

        burn_ids, lock_ids = list(burn_ids), list(lock_ids)
        if len(burn_ids) != C.VALIDATOR_NFT_BURN:
            return False, f"Exactly {C.VALIDATOR_NFT_BURN} NFTs must be burned (got {len(burn_ids)})"
        if len(lock_ids) != C.VALIDATOR_NFT_LOCK:
            return False, f"Exactly {C.VALIDATOR_NFT_LOCK} NFTs must be locked (got {len(lock_ids)})"
        every = burn_ids + lock_ids
        if len(set(every)) != len(every):
            return False, "The same NFT is listed twice"
        for nid in every:
            n = nft_store.get(nid)
            if n is None:
                return False, f"NFT {str(nid)[:12]}... not found"
            if n.owner != address:
                return False, f"NFT {nid[:12]}... is not your property"
            if n.staked_to:
                return False, f"NFT {nid[:12]}... is already locked"

        nft_boost = sum(nft_store[nid].boost_pct for nid in lock_ids)

        old = self.validators.get(address)
        v = ValidatorInfo(
            address       = address,
            name          = clean_name,
            stake         = req["stake_required"],
            nft_ids       = list(lock_ids),
            nft_boost     = nft_boost,
            registered_at = current_height,
            ema_bond      = req["stake_required"],
            total_earned  = old.total_earned if old else 0.0,   # unclaimed earnings survive a re-registration
        )
        self.validators[address] = v
        for nid in burn_ids:
            del nft_store[nid]                 # destroyed for good
        for nid in lock_ids:
            nft_store[nid].staked_to = address # locked: no transfer / merge / sale
        return True, (f"Registered as validator (stake={req['stake_required']:.4f}, "
                      f"{len(burn_ids)} NFT burned, {len(lock_ids)} NFT locked, "
                      f"boost +{nft_boost}%)")

    # -- Stake / Unstake -----------------------------------------

    def stake(self, staker: str, validator_addr: str,
              amount: float, current_height: int,
              get_balance) -> Tuple[bool, str]:
        amt = _sat(amount)                       # all maths below is integer artoshi
        v = self.validators.get(validator_addr)
        if not v:
            return False, "Validator not found"
        if amt <= 0:
            return False, "Amount must be greater than 0"
        if v.exited or not v.active:
            return False, "Validator is not accepting stake"
        if staker != validator_addr:      # a delegator (the validator's own stake is fixed at registration)
            if amt < C.DELEGATOR_MIN_STAKE:
                return False, f"Minimum delegation is {_art(C.DELEGATOR_MIN_STAKE):g} ART"
        room = self._stake_room_sat(validator_addr)
        if room is not None and amt > room:
            return False, (f"Validator is at its stake cap ({C.STAKE_CAP_PCT*100:.0f}% of all stake): "
                           f"room left {_art(max(room, 0)):.4f} ART")
        if _sat(get_balance(staker)) < amt:
            return False, "Insufficient balance"

        bal = self.staker_balances[validator_addr]
        bal[staker] = _art(_sat(bal.get(staker, 0.0)) + amt)
        v.stake = _art(_sat(v.stake) + amt)
        # a stake() call does NOT touch ema_bond any more (it used to jump 10% of the way to the new stake per call, so repeated
        # tiny stakes could pump the weight at once). The bond is time-weighted: it moves only per block, in yuma_check
        # (ema = ema*0.95 + stake*0.05*boost), and new stake earns full weight only as blocks pass.
        return True, f"Staked {_art(amt):.4f} ART -> {validator_addr[:20]}..."

    def unstake(self, staker: str, validator_addr: str,
                amount: float, current_height: int) -> Tuple[bool, str]:
        amt = _sat(amount)
        v = self.validators.get(validator_addr)
        if not v:
            return False, "Validator not found"
        staked = _sat(self.staker_balances.get(validator_addr, {}).get(staker, 0.0))
        if amt <= 0:
            return False, "Amount must be greater than 0"
        if amt > staked:
            return False, f"Exceeds stake: only {_art(staked):.4f} available"
        left = staked - amt
        if 0 < left < C.DELEGATOR_MIN_STAKE:
            return False, "Leave either nothing or at least the minimum delegation"

        if left == 0:
            self.staker_balances[validator_addr].pop(staker, None)
        else:
            self.staker_balances[validator_addr][staker] = _art(left)
        stake_before = _sat(v.stake)
        v.stake = _art(stake_before - amt)
        # weight earned by time cannot outlive the stake: ema_bond shrinks in proportion to the stake that leaves
        if stake_before > 0:
            v.ema_bond = _art(_sat(v.ema_bond) * (stake_before - amt) // stake_before)

        if current_height + 1 >= C.EPOCH_LOW_HEIGHT:        # (current_height = the tip; this transaction is in the next block)
            row = self.low.setdefault(validator_addr, {})
            row[staker] = min(row.get(staker, left), left)

        unlock = current_height + C.VALIDATOR_UNBONDING     # flat, every era
        self.unbonding_queue.append({
            "staker": staker, "validator": validator_addr,
            "amount": _art(amt), "unlock_block": unlock,
        })

        return True, (f"Unbonding started for {_art(amt):.4f} ART "
                      f"(returns at block #{unlock})")

    def process_unbonding(self, current_height: int) -> List[dict]:
        """Drop (and return) entries whose unbonding period has finished. The
        money was never moved -- it was only locked -- so nothing is minted:
        once the entry is gone the amount is simply spendable again."""
        ready, pending = [], []
        for entry in self.unbonding_queue:
            if current_height >= entry["unlock_block"]:
                ready.append({"staker": entry["staker"], "amount": entry["amount"]})
            else:
                pending.append(entry)
        self.unbonding_queue = pending
        return ready

    def get_unbonding_status(self, staker: str) -> List[dict]:
        return [e for e in self.unbonding_queue if e["staker"] == staker]

    # -- Rewards ---------------------------------------------------

    def distribute_rewards(self, block_reward: float,
                           height: int) -> float:
        """Pay the validator pool (50% of `block_reward`) to EVERY active
        validator. Kept for direct callers/tests; the chain itself uses
        distribute_pool() with the set of validators that really attested."""
        return self.distribute_pool(block_reward * C.VALIDATOR_SHARE, height, None)

    def distribute_pool(self, pool: float, height: int,
                        attesters=None) -> float:
        """
        Split `pool` (ART) between the validators that were active at `height`,
        by emission_weight(). Each validator's share is then split:
          - commission (default 20%)  -> validator.total_earned
          - the rest (staker pool)    -> everyone who has ART bonded to that
                                         validator, pro rata by stake
        "Everyone bonded" INCLUDES THE VALIDATOR'S OWN registration stake
        (self_stake = v.stake - sum(staker_balances[v]), credited to
        staker_rewards[v.address]).

        attesters: None -> every active validator is paid (legacy behaviour).
        A set of addresses -> ONLY those validators are paid ("validator
        nodes that were offline for that block get nothing"). The share of an
        absent validator is NOT redistributed to the others (so nobody gains
        by knocking a competitor offline) and is simply never minted.

        Returns the total amount distributed (ART).
        """
        active = self.get_active(height)
        if not active:
            return 0.0
        weights = {v.address: v.weight_int() for v in active}
        total_w = sum(weights.values()) or 1
        return _art(self._pay_int(_sat(pool), weights, total_w, attesters))

    def _pay_int(self, pool_sat: int, weights: Dict[str, int], total_w: int,
                 only=None, tw=None) -> int:
        """Split `pool_sat` (artoshi) pro rata to the integer `weights` and pay
        it out. EVERY step is an integer floor division, so the outcome is exact
        and identical on every implementation:
            share      = pool * weight // total_weight
            commission = share * commission_bps // 10000   -> validator.total_earned
            rest       = share - commission    -> split by bonded artoshi among the
                         validator's stakers (and its own self-stake)
        Dust left by the floors is simply not minted. `only` limits the payout
        to those addresses (the share of an absent validator is NOT handed to
        the others). Returns the artoshi actually credited."""
        distributed = 0
        for addr in sorted(weights):
            if only is not None and addr not in only:
                continue
            v = self.validators[addr]
            share = pool_sat * weights[addr] // total_w
            own_cut = share * _bps(v.commission) // BPS
            v.total_earned = _art(_sat(v.total_earned) + own_cut)
            distributed += own_cut
            staker_pool = share - own_cut
            if tw is None:                      # legacy: balances at this moment
                stakers = {st: _sat(a) for st, a in self.staker_balances.get(addr, {}).items()}
                external = sum(stakers.values())
                self_stake = max(_sat(v.stake) - external, 0)
            else:                               # audit #2: balances that were bonded for the whole epoch
                stakers = tw[0].get(addr, {})
                external = sum(stakers.values())
                self_stake = tw[1].get(addr, 0)
            pool_w = tw[2].get(addr, 0) if tw is not None else 0
            bonded = self_stake + external + pool_w
            if bonded <= 0:
                v.total_earned = _art(_sat(v.total_earned) + staker_pool)
                distributed += staker_pool
                continue
            for st in sorted(stakers):
                sh = staker_pool * stakers[st] // bonded
                self.staker_rewards[st] = _art(_sat(self.staker_rewards.get(st, 0.0)) + sh)
                distributed += sh
            own_share = staker_pool * self_stake // bonded
            if own_share > 0:
                self.staker_rewards[addr] = _art(_sat(self.staker_rewards.get(addr, 0.0)) + own_share)
                distributed += own_share
            if pool_w > 0:                      # the shielded pool's part: handed to the pool, which streams it in (core/spool.py)
                ps = staker_pool * pool_w // bonded
                if ps > 0:
                    self.pool_rewards_out[addr] = self.pool_rewards_out.get(addr, 0) + ps
                    distributed += ps
        return distributed

    def take_pool_rewards(self) -> Dict[str, int]:
        """What the last settlement gave to shielded pools: {validator: artoshi}. The chain streams it into the pools."""
        out, self.pool_rewards_out = self.pool_rewards_out, {}
        return out

    # -- Time-weighted staking (audit #2) --------------------------------

    def _snapshot(self, pools=None) -> dict:
        ext = {}
        for v, d in self.staker_balances.items():
            row = {st: _sat(x) for st, x in d.items() if _sat(x) > 0}
            if row:
                ext[v] = row
        own = {}
        for a, v in self.validators.items():
            if not v.exited:
                ss = self._self_stake_sat(v)
                if ss > 0:
                    own[a] = ss
        snap = {"ext": ext, "own": own}
        if pools:
            snap["pool"] = {v: [int(sh), int(pr)] for v, (sh, pr) in sorted(pools.items()) if sh > 0}
        return snap

    def has_bonded_stake(self, address: str) -> bool:
        """v5 governance: may `address` vote? A non-exited validator with own bonded stake, or a delegation > 0 to anyone."""
        v = self.validators.get(address)
        if v is not None and not v.exited and self._self_stake_sat(v) > 0:
            return True
        return any(_sat(d.get(address, 0.0)) > 0 for d in self.staker_balances.values())

    def epoch_boundary(self, block_index: int, pools=None, pool_low=None) -> None:
        """Call after block `block_index` was applied: if it was the last block of an epoch, remember the bonded balances
        that the next epoch starts with."""
        if (block_index + 1) % C.EPOCH_BLOCKS == 0:
            snap = self._snapshot(pools)
            # rules v15: what the epoch that ends here had at its lowest (the next one starts with a clean slate)
            if self.low:
                snap["low"] = {v: dict(sorted(d.items())) for v, d in sorted(self.low.items())}
                self.low = {}
            if pool_low:
                snap["pool_low"] = {v: int(x) for v, x in sorted(pool_low.items())}
            self.boundaries[(block_index + 1) // C.EPOCH_BLOCKS] = snap

    def _time_weights(self, epoch_no: int):
        """(ext_w, own_w) for `epoch_no` = min(start snapshot, end snapshot), or None when a snapshot is missing (a chain
        that was running before this rule: that one epoch is paid the legacy way, by the balances at settlement)."""
        a = {"ext": {}, "own": {}} if epoch_no == 0 else self.boundaries.get(epoch_no)
        b = self.boundaries.get(epoch_no + 1)
        if a is None or b is None:
            return None
        ext_w = {}
        for v, row in a["ext"].items():
            later, low = b["ext"].get(v, {}), b.get("low", {}).get(v, {})
            w = {st: min(x, later.get(st, 0), low.get(st, x)) for st, x in row.items()}
            w = {st: x for st, x in w.items() if x > 0}
            if w:
                ext_w[v] = w
        own_w = {v: min(x, b["own"].get(v, 0)) for v, x in a["own"].items()}
        # shielded pools: min(shares at the start, shares at the end) x the price at the start (an amount of artoshi)
        pool_w = {}
        for v, (sh_a, price_a) in a.get("pool", {}).items():
            w = min(sh_a, b.get("pool", {}).get(v, [0, 0])[0], b.get("pool_low", {}).get(v, sh_a)) * price_a
            if w > 0:
                pool_w[v] = w
        return ext_w, {v: x for v, x in own_w.items() if x > 0}, pool_w

    # -- Epoch uptime accounting ---------------------------------------

    def epoch_block(self, height: int, pool_artoshi: int) -> None:
        """A block carrying a validator pool was produced at `height`."""
        ep = self.epochs.setdefault(height // C.EPOCH_BLOCKS,
                                    {"pool": 0, "heights": 0, "attested": {}})
        ep["pool"] += int(pool_artoshi)
        ep["heights"] += 1

    def epoch_return(self, height: int, artoshi: int) -> None:
        """Rules v16: rewards nobody is left to receive join the pool of the running epoch (burned if it has none)."""
        ep = self.epochs.get(height // C.EPOCH_BLOCKS)
        if ep is not None and artoshi > 0:
            ep["pool"] += int(artoshi)

    def epoch_attest(self, validator: str, height: int) -> None:
        ep = self.epochs.get(height // C.EPOCH_BLOCKS)
        if ep is not None:
            ep["attested"][validator] = ep["attested"].get(validator, 0) + 1

    def epoch_due(self, block_index: int) -> Optional[int]:
        """Epoch number that must be settled when block `block_index` is
        processed (its last block plus C.ATTEST_WINDOW-1), else None."""
        k = block_index - (C.ATTEST_WINDOW - 1)
        if k >= C.EPOCH_BLOCKS and k % C.EPOCH_BLOCKS == 0:
            return k // C.EPOCH_BLOCKS - 1
        return None

    def settle_epoch(self, epoch_no: int) -> dict:
        """Pay the epoch pool. A validator qualifies with uptime >=
        C.UPTIME_THRESHOLD (attested / blocks of the epoch). The WHOLE pool is
        split among the qualifiers by emission_weight x uptime -- the share of a
        validator that missed the threshold goes to the qualifying ones, and if
        nobody qualifies nothing is minted. Returns {addr: uptime} of those paid."""
        tw = self._time_weights(epoch_no)
        pool_w = tw[2] if tw else {}
        self.pool_rewards_out = {}
        for n in [n for n in self.boundaries if n <= epoch_no]:      # epoch_no's start snapshot is spent, keep the rest
            del self.boundaries[n]
        ep = self.epochs.pop(epoch_no, None)
        if not ep or ep["pool"] <= 0 or ep["heights"] <= 0:
            return {}
        # attested >= ceil(heights * threshold), in integer basis points
        need = -(-ep["heights"] * _bps(C.UPTIME_THRESHOLD) // BPS)
        weights = {}
        for addr in sorted(ep["attested"]):
            n = ep["attested"][addr]
            v = self.validators.get(addr)
            if v is None or v.exited or not v.active or n < need:
                continue
            # weight x uptime, uptime = min(n / heights, 1): every qualifier is
            # divided by the same `heights`, so the integer n_eff is enough
            weights[addr] = v.weight_int(pool_w.get(addr, 0)) * min(n, ep["heights"])
        if not weights:
            return {}
        self._pay_int(ep["pool"], weights, sum(weights.values()) or 1, tw=tw)
        return {a: min(ep["attested"][a] / ep["heights"], 1.0) for a in weights}

    def _pay_weighted(self, pool: float, weights: Dict[str, float]) -> float:
        """Compatibility wrapper (float pool/weights, e.g. from tests): the
        weights are quantised to integers and the exact integer split is used."""
        w = {a: int(round(x * 10**12)) for a, x in weights.items()}
        return _art(self._pay_int(_sat(pool), w, sum(w.values()) or 1))

    def claim_rewards(self, staker: str) -> Tuple[bool, float]:
        amt = self.staker_rewards.get(staker, 0.0)
        if amt <= 0:
            return False, 0.0
        self.staker_rewards[staker] = 0.0
        return True, amt

    def claim_validator_earnings(self, address: str) -> Tuple[bool, float]:
        """
        Claim the validator's OWN 20% cut (total_earned).
        This is a fully separate dict/field from staker_rewards, so it can
        never touch the rewards of the people who staked with it.
        """
        v = self.validators.get(address)
        if not v:
            return False, 0.0
        amt = v.total_earned
        if amt <= 0:
            return False, 0.0
        v.total_earned = 0.0
        return True, amt

    # -- Yuma consensus ----------------------------------------------

    def yuma_check(self, block_hash: str, art_score: float,
                   current_height: int):
        """Validators of higher art-score blocks earn more bond"""
        active = self.get_active(current_height)
        if not active:
            return
        # boost = 1 + art_score/10 as an integer per-mille. art_score is a 4-decimal
        # value (= total_q / 10000), so art_score * 100 = total_q / 100, half-up.
        score_q = int(round(art_score * 10_000))
        boost_pm = 1000 + (score_q + 50) // 100
        for v in active:
            # ema = ema*0.95 + stake*0.05*boost   (raw stake: boost counted once)
            v.ema_bond = _art((_sat(v.ema_bond) * 95 * 1000
                               + _sat(v.stake) * 5 * boost_pm) // (100 * 1000))

    # -- Slash ---------------------------------------------------------

    def exit_validator(self, address: str, current_height: int,
                       nft_store: dict) -> Tuple[bool, str]:
        """Leave. The node's own stake AND every delegator's stake start
        unbonding (they come back after C.VALIDATOR_UNBONDING blocks), the
        locked NFTs are released at once and can be sold. Unclaimed rewards stay
        claimable; the epoch in progress is forfeited."""
        v = self.validators.get(address)
        if not v:
            return False, "Validator not found"
        if v.exited:
            return False, "Already exited"

        unlock = current_height + C.VALIDATOR_UNBONDING     # flat, every era
        own = self.self_stake(v)
        for d_addr, amt in sorted(self.staker_balances.get(address, {}).items()):
            if amt > 0:
                self.unbonding_queue.append({
                    "staker": d_addr, "validator": address,
                    "amount": amt, "unlock_block": unlock})
        self.staker_balances.pop(address, None)
        if own > 0:
            self.unbonding_queue.append({
                "staker": address, "validator": address,
                "amount": own, "unlock_block": unlock})

        v.active  = False
        v.exited  = True
        v.exit_at = current_height
        v.stake   = 0.0
        for nid in v.nft_ids:
            if nid in nft_store:
                nft_store[nid].staked_to = ""
        v.nft_ids = []
        v.nft_boost = 0
        for ep in self.epochs.values():
            ep["attested"].pop(address, None)

        return True, (f"Validator exited (stake returns at block #{unlock}; "
                      f"locked NFTs are released)")

    def slash(self, address: str, reporter: str, current_height: int, nft_store: dict) -> Tuple[bool, str]:
        """v4 (docs/27-chainlocks.md): `address` signed two different blocks at one height. The evidence itself is checked by the
        caller (core/actions.py). Penalty, all integer artoshi:
          * C.SLASH_BPS of its own stake is locked for ever (`slashed`): burned. If it already exited, the cut is taken from its own
            stake that is still unbonding (nothing can be taken from money already released);
          * the rest of its own stake and every delegation unbond as on an exit (delegators are not penalised);
          * the 10 locked NFTs are BURNED instead of released;
          * its unclaimed rewards (validator earnings + own staker rewards) go to `reporter`, who submitted the evidence;
          * reputation 0, slash_count + 1: it earns nothing more and can never register again."""
        v = self.validators.get(address)
        if v is None:
            return False, "Validator not found"
        if v.slash_count > 0:
            return False, "Validator already slashed"
        if not v.exited:
            locked = list(v.nft_ids)
            ok, msg = self.exit_validator(address, current_height, nft_store)
            if not ok:
                return False, msg
            for nid in locked:                       # burned, not released
                nft_store.pop(nid, None)
        cut = 0
        for e in self.unbonding_queue:               # the validator's own stake, unbonding since the exit above (or an earlier one)
            if e["staker"] == address and e["validator"] == address:
                amt = self._sat(e["amount"])
                take = amt * C.SLASH_BPS // BPS
                e["amount"] = _art(amt - take)
                cut += take
        self.unbonding_queue = [e for e in self.unbonding_queue if self._sat(e["amount"]) > 0]
        if cut:
            self.slashed[address] = int(self.slashed.get(address, 0)) + cut
        forfeit = self._sat(v.total_earned) + self._sat(self.staker_rewards.get(address, 0.0))
        v.total_earned = 0.0
        self.staker_rewards.pop(address, None)
        if forfeit > 0:
            self.staker_rewards[reporter] = _art(self._sat(self.staker_rewards.get(reporter, 0.0)) + forfeit)
        v.slash_count += 1
        v.reputation = 0.0
        v.active = False
        for ep in self.epochs.values():
            ep["attested"].pop(address, None)
        return True, f"Validator slashed: {_art(cut):.8f} ART burned, {_art(forfeit):.8f} ART of rewards to the reporter"

    # -- Queries -----------------------------------------------------

    def get_info(self, address: str) -> Optional[ValidatorInfo]:
        return self.validators.get(address)

    def set_commission(self, address: str, new_rate: float,
                       current_height: int) -> Tuple[bool, str]:
        v = self.validators.get(address)
        if not v:
            return False, "Validator not found"
        return v.set_commission(new_rate, current_height)

    def get_active(self, current_height: int) -> List[ValidatorInfo]:
        return [v for v in self.validators.values()
                if v.is_active(current_height)]

    # -- Cheap snapshot -----------------------------------------------

    def fast_copy(self) -> "ValidatorRegistry":
        """An independent copy of the whole registry, ~30x cheaper than
        copy.deepcopy (which dominated the cost of dry-running an action
        transaction). Every mutable container is copied down to the leaf level
        the registry ever writes to."""
        import copy as _copy
        r = ValidatorRegistry.__new__(ValidatorRegistry)
        vals = {}
        for k, v in self.validators.items():
            nv = _copy.copy(v)
            nv.nft_ids = list(v.nft_ids)
            vals[k] = nv
        r.validators = vals
        r.staker_balances = defaultdict(dict, {k: dict(d) for k, d in self.staker_balances.items()})
        r.staker_rewards = defaultdict(float, self.staker_rewards)
        r.unbonding_queue = [dict(e) for e in self.unbonding_queue]
        r.epochs = {n: {**ep, "attested": dict(ep.get("attested", {}))} for n, ep in self.epochs.items()}
        r.boundaries = {n: {"ext": {v: dict(d) for v, d in b["ext"].items()}, "own": dict(b["own"]),
                            **({"pool": {v: list(x) for v, x in b["pool"].items()}} if b.get("pool") else {}),
                            **({"low": {v: dict(d) for v, d in b["low"].items()}} if b.get("low") else {}),
                            **({"pool_low": dict(b["pool_low"])} if b.get("pool_low") else {})}
                        for n, b in self.boundaries.items()}
        r.low = {v: dict(d) for v, d in self.low.items()}
        # any attribute a future version adds is carried over by reference-copy
        for k, v in self.__dict__.items():
            if k not in r.__dict__:
                r.__dict__[k] = _copy.deepcopy(v)
        return r

    # -- Serialization -------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "validators":      {k: v.to_dict() for k, v in self.validators.items()},
            "staker_balances": {k: dict(v) for k, v in self.staker_balances.items()},
            "staker_rewards":  dict(self.staker_rewards),
            "unbonding_queue": list(self.unbonding_queue),
            "epochs":          {str(k): v for k, v in self.epochs.items()},
            "boundaries":      {str(k): v for k, v in self.boundaries.items()},
            "slashed":         dict(getattr(self, "slashed", {})),
            **({"low": {v: dict(d) for v, d in self.low.items()}} if self.low else {}),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ValidatorRegistry":
        reg = cls()
        reg.validators = {
            k: ValidatorInfo.from_dict(v)
            for k, v in d.get("validators", {}).items()
        }
        reg.staker_balances = defaultdict(dict, {
            k: {sk: float(sv) for sk, sv in v.items()}
            for k, v in d.get("staker_balances", {}).items()
        })
        reg.staker_rewards = defaultdict(float, {
            k: float(v) for k, v in d.get("staker_rewards", {}).items()
        })
        reg.unbonding_queue = list(d.get("unbonding_queue", []))
        reg.epochs = {int(k): {"pool": int(v["pool"]), "heights": int(v["heights"]),
                               "attested": dict(v["attested"])}
                      for k, v in d.get("epochs", {}).items()}
        reg.boundaries = {int(k): {"ext": {v: {st: int(x) for st, x in row.items()} for v, row in b["ext"].items()},
                                   "own": {v: int(x) for v, x in b["own"].items()},
                                   **({"pool": {v: [int(x[0]), int(x[1])] for v, x in b["pool"].items()}} if b.get("pool") else {}),
                                   **({"low": {v: {st: int(x) for st, x in row.items()} for v, row in b["low"].items()}} if b.get("low") else {}),
                                   **({"pool_low": {v: int(x) for v, x in b["pool_low"].items()}} if b.get("pool_low") else {})}
                          for k, b in d.get("boundaries", {}).items()}
        reg.low = {v: {st: int(x) for st, x in row.items()} for v, row in d.get("low", {}).items()}
        reg.slashed = {k: int(v) for k, v in d.get("slashed", {}).items()}
        return reg
