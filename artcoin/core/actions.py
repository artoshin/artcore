"""ArtCoin -- on-chain actions (the state transition for everything that is not
a plain transfer).

Principle: consensus state (NFT ownership, validator registry, stakes,
governance, nonces) is a PURE FUNCTION OF THE CHAIN. Every state change is a
transaction signed by the address it acts for; every node applies the same
transaction in the same order inside the block and reaches the identical state.
Nothing here depends on "which node issued it", the wall clock, or randomness.

tx_type        | recipient | amount (burned)   | memo
---------------+-----------+-------------------+---------------------------------
nft_transfer   | new owner | 0                 | nft_id
nft_merge      | ZERO      | MERGE_FEE[rarity] | {"nfts":[id,...]}
validator_register | ZERO  | VALIDATOR_BURN    | {"burn":[10 ids],"lock":[10 ids],"name":""}
validator_set_name | ZERO  | 0                 | the name
validator_exit | ZERO      | 0                 | ""
validator_commission | ZERO| 0                 | {"bps": 0..5000}
validator_slash | ZERO     | 0                 | {"validator","height","pk","a":{"hash","sig"},"b":{"hash","sig"}}  (v4, anyone)
stake / unstake| ZERO      | 0                 | {"validator": addr, "amount": artoshi}
claim          | ZERO      | 0                 | ""   (mints the caller's rewards)
gov_propose    | ZERO      | GOV_DEPOSIT       | {"kind":"feature","feature","action","title"} | {"kind":"text","title","text"}
gov_vote       | ZERO      | 0                 | {"prop": id, "choice": "yes"|"no"|"veto"}

Amounts of stake / unstake travel in the memo (staking is a lock, not a
transfer). All of them also pay the normal transaction fee to the miner.

`check_apply` validates ONE action and, if it is fine, applies it. It is
check-then-mutate; the block-level undo (ctx) lets the caller roll everything
back if a later transaction of the same block turns out to be invalid.
"""
import copy
import hashlib
import json
import re
from typing import Optional

from . import constants as C
from .models import ASSET_ACTION_TYPES, SHIELD_ACTION_TYPES, SPOOL_ACTION_TYPES
from .units import art_to_artoshi, artoshi_to_art

ZERO_ADDR = "0" * 64
ADDR_RE = re.compile(r"ART1[0-9a-f]{72}")
# gov_propose's deposit is burned by the transaction itself (checked in
# required_amount); the proposal registry must not check the balance a second time.
_DEPOSIT_ALREADY_BURNED = float(C.MAX_SUPPLY)
MAX_ACTION_MEMO = 4096          # chars (validator_register carries 20 NFT ids)


def memo_limit(tx_type: str) -> int:
    """Most memo characters a transaction of this type may carry (consensus)."""
    from .models import BATCH_ACTION_TYPES
    if tx_type == "transfer":
        return 256
    return C.MAX_BATCH_MEMO if tx_type in BATCH_ACTION_TYPES else MAX_ACTION_MEMO


# -- block-level undo -----------------------------------------------------------

def new_undo() -> dict:
    # assets: key-level undo log of the native asset ledger (core/assets.py); payouts: (key, address, artoshi) outputs
    # created after the block's transactions; pool_fees: protocol fees (artoshi) for the validator pool of the block
    return {"backup": None, "nft": {}, "mints": [], "assets": {}, "payouts": [], "pool_fees": 0}


def _backup(bc, ctx) -> None:
    if ctx["backup"] is None:
        ctx["backup"] = (bc.registry.fast_copy(), bc.governance.fast_copy())


def _touch_nft(bc, ctx, nft_id) -> None:
    """Remember the pre-block state of an NFT the first time it is touched."""
    if nft_id in ctx["nft"]:
        return
    n = bc.nfts.get(nft_id)
    ctx["nft"][nft_id] = copy.copy(n) if n is not None else None


def rollback(bc, ctx) -> None:
    if ctx["backup"] is not None:
        bc.registry, bc.governance = ctx["backup"]
        ctx["backup"] = None
    for nid, prior in ctx["nft"].items():
        if prior is None:
            bc.nfts.pop(nid, None)
        else:
            bc.nfts[nid] = prior
    ctx["nft"].clear()
    ctx["mints"].clear()
    bc.assets.rollback(ctx["assets"])
    ctx["payouts"].clear()
    ctx["pool_fees"] = 0


# -- payload helpers ------------------------------------------------------------

MAX_JSON_DEPTH = 16


def _nesting_depth(text: str) -> int:
    """Deepest [ / { nesting OUTSIDE strings. Iterative, so a hostile memo cannot hit the
    interpreter's recursion limit (whose value depends on the caller's stack depth and
    therefore must never decide consensus)."""
    depth = deepest = 0
    in_str = esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif ch in "]}":
            depth -= 1
    return deepest


def _has_surrogate(v) -> bool:
    if isinstance(v, str):
        return any("\ud800" <= c <= "\udfff" for c in v)
    if isinstance(v, list):
        return any(_has_surrogate(x) for x in v)
    if isinstance(v, dict):
        return any(_has_surrogate(k) or _has_surrogate(x) for k, x in v.items())
    return False


def _has_big_int(v) -> bool:
    if isinstance(v, int):
        return not -(1 << 127) <= v < 1 << 127
    if isinstance(v, list):
        return any(_has_big_int(x) for x in v)
    return isinstance(v, dict) and any(_has_big_int(x) for x in v.values())


def _pairs(pairs) -> dict:
    """A JSON object from its (key, value) pairs, the last of a repeated key winning. The surrogate rule holds for EVERY string of the
    memo, also one in a value that a later key replaces: the Rust core refuses it while reading, so {"name": "\\ud800", "name": "x"}
    was valid here and invalid there."""
    if any(_has_surrogate(k) or _has_surrogate(v) for k, v in pairs):
        raise ValueError("lone surrogate")
    return dict(pairs)


def _json(tx) -> Optional[dict]:
    """The memo as a JSON object, or None. Consensus rules on top of json.loads (the Rust core
    implements exactly these): nesting depth <= MAX_JSON_DEPTH, no string may contain a lone
    UTF-16 surrogate (it cannot be stored as UTF-8 text), and every integer fits 128 bits (a fair mint with "end": 10^40 was
    valid here and invalid in Rust: one transaction split the network)."""
    try:
        if _nesting_depth(tx.memo) > MAX_JSON_DEPTH:
            return None
        d = json.loads(tx.memo, object_pairs_hook=_pairs)
    except (ValueError, TypeError):
        return None
    if _has_surrogate(d) or _has_big_int(d):
        return None
    return d if isinstance(d, dict) else None


def _ids(x, n=None) -> Optional[list]:
    if not isinstance(x, list) or not all(isinstance(i, str) and 0 < len(i) <= 128 for i in x):
        return None
    if n is not None and len(x) != n:
        return None
    return x


def required_amount(bc, tx) -> Optional[int]:
    """Artoshi the action must burn (None = not decidable -> caller reports)."""
    t = tx.tx_type
    if t in ASSET_ACTION_TYPES:
        from . import assets
        d = _json(tx)
        return assets.required_amount(bc, tx, d) if d is not None else None
    if t == "validator_register":
        return C.VALIDATOR_BURN
    if t == "gov_propose":
        return C.GOV_DEPOSIT
    if t == "nft_merge":
        d = _json(tx)
        ids = _ids(d.get("nfts")) if d else None
        if not ids:
            return None
        first = bc.nfts.get(ids[0])
        if first is None:
            return None
        from .nft import MERGE_FEE
        return MERGE_FEE.get(first.rarity, 0)
    return 0


_HEX64 = re.compile(r"[0-9a-f]{64}")
_SENDER = re.compile(r"[A-Za-z0-9]{1,128}")


def evidence_attestation(chain_id: str, validator: str, height: int, block_hash: str, pk: str, sig: str):
    """The attestation a validator signed (Wallet.create_attestation): rebuilt from the evidence fields."""
    from .models import Transaction
    return Transaction(sender=validator, recipient=ZERO_ADDR, amount=0, fee=0, nonce=int(height), timestamp=0,
                       tx_type="attestation", memo=block_hash, public_key=pk, chain_id=chain_id, signature=sig)


def _int0(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def _slash_target_problem(bc, validator: str, lowest_height: int) -> Optional[str]:
    v = bc.registry.get_info(validator)
    if v is None:
        return "Validator not found"
    if v.slash_count > 0:
        return "Validator already slashed"
    if lowest_height < v.registered_at:
        return "Slash evidence is older than the validator's registration"
    return None


def _ilock_part_problem(e, keys) -> bool:
    return (not isinstance(e, dict) or set(e) != set(keys)
            or any(not _int0(e[k]) for k in ("height", "nonce") if k in keys)
            or ("sig" in keys and (not isinstance(e["sig"], str) or not e["sig"]))
            or ("from" in keys and (not isinstance(e["from"], str) or not _SENDER.fullmatch(e["from"])))
            or any(not isinstance(e[k], str) or not _HEX64.fullmatch(e[k]) for k in ("tx", "hash") if k in keys))


def ilock_evidence_problem(bc, chain_id: str, d, block_index: int) -> Optional[str]:
    """Rules v12 InstantLock evidence (docs/31-instant-lock.md section 6).
    kind "ilock": two ilocks of one validator for the same (sender, nonce) naming two different transactions.
    kind "ilock_attest": an ilock of V for (S, N, T) and V's attestation of block A of THIS chain (within MAX_REORG_DEPTH of
    the tip), where a block of this chain from the ilock's height up to A contains a user transaction of S with nonce N whose
    hash is not T. Both are decided from the evidence and the chain alone."""
    from .instantlock import ilock_signature_ok
    if block_index < C.ILOCK_ACTIVATION_HEIGHT:
        return f"InstantLock evidence is not active before block {C.ILOCK_ACTIVATION_HEIGHT}"
    kind = d.get("kind")
    if kind == "ilock":
        if set(d) != {"kind", "validator", "pk", "from", "nonce", "a", "b"} or not isinstance(d["validator"], str) \
                or not isinstance(d["pk"], str) or not isinstance(d["from"], str) or not _SENDER.fullmatch(d["from"]) \
                or not _int0(d["nonce"]):
            return "Invalid validator_slash payload"
        if any(_ilock_part_problem(d[k], ("height", "tx", "sig")) for k in ("a", "b")):
            return "Invalid validator_slash payload"
        if chain_id != bc.chain_id:
            return "Chain ID mismatch"
        if d["a"]["tx"] == d["b"]["tx"]:
            return "Slash evidence must name two different transactions"
        err = _slash_target_problem(bc, d["validator"], min(d["a"]["height"], d["b"]["height"]))
        if err:
            return err
        for e in (d["a"], d["b"]):
            if not ilock_signature_ok(chain_id, d["validator"], d["pk"], e["height"], d["from"], d["nonce"], e["tx"], e["sig"]):
                return "Invalid slash evidence signature"
        return None
    if kind == "ilock_attest":
        # rules v13 (ILOCK_PROOF_HEIGHT): the evidence also carries "lock", the other validators' ilocks for the same
        # transaction, and is valid only if they and the accused held > 2/3 of the lock weight at the promise's height.
        # A promise that never became a lock was relied on by nobody; slashing it stopped every validator that had promised
        # the losing transaction of a double spend from attesting for MAX_REORG_DEPTH blocks (testnet 3, 19 December).
        proof = block_index >= C.ILOCK_PROOF_HEIGHT
        want = {"kind", "validator", "pk", "ilock", "attest"} | ({"lock"} if proof else set())
        if set(d) != want or not isinstance(d["validator"], str) or not isinstance(d["pk"], str):
            return "Invalid validator_slash payload"
        il, at = d["ilock"], d["attest"]
        if _ilock_part_problem(il, ("height", "from", "nonce", "tx", "sig")) or _ilock_part_problem(at, ("height", "hash", "sig")):
            return "Invalid validator_slash payload"
        if proof:
            lk = d["lock"]
            if not isinstance(lk, list) or not 1 <= len(lk) <= C.ILOCK_PROOF_MAX_SIGS or any(
                    _ilock_part_problem(e, ("validator", "pk", "height", "sig")) or not isinstance(e["validator"], str)
                    or not isinstance(e["pk"], str) or not _SENDER.fullmatch(e["validator"]) for e in lk):
                return "Invalid validator_slash payload"
        if chain_id != bc.chain_id:
            return "Chain ID mismatch"
        err = _slash_target_problem(bc, d["validator"], min(il["height"], at["height"]))
        if err:
            return err
        if not ilock_signature_ok(chain_id, d["validator"], d["pk"], il["height"], il["from"], il["nonce"], il["tx"], il["sig"]):
            return "Invalid slash evidence signature"
        from .sigscheme import verify_sender
        att = evidence_attestation(chain_id, d["validator"], at["height"], at["hash"], d["pk"], at["sig"])
        if not verify_sender(att.sender, att.public_key, att.signature, att.tx_hash())[0]:
            return "Invalid slash evidence signature"
        tip, a = block_index - 1, at["height"]
        if not (tip - C.MAX_REORG_DEPTH <= a <= tip) or a >= len(bc.chain) or bc.chain[a].hash != at["hash"]:
            return "The attested block is not in this chain"
        from .blockchain import USER_TYPES
        found = any(t.tx_type in USER_TYPES and t.sender == il["from"] and t.nonce == il["nonce"] and t.tx_hash() != il["tx"]
                    for c in range(max(il["height"], tip - C.MAX_REORG_DEPTH, 1), a + 1) for t in bc.chain[c].transactions[1:])
        if not found:
            return "No transaction of the attested chain contradicts the ilock"
        if not proof:
            return None
        if il["height"] < tip - 2 * C.MAX_REORG_DEPTH:
            return "The ilock is too old to weigh its lock"
        ws = bc.lock_weights_at(il["height"])
        if not ws:
            return f"The lock weights at block {il['height']} are not known"
        signers = {d["validator"]}
        for e in d["lock"]:
            if e["validator"] in signers:
                return "The lock names a validator twice"
            if not ilock_signature_ok(chain_id, e["validator"], e["pk"], e["height"], il["from"], il["nonce"], il["tx"], e["sig"]):
                return "Invalid lock signature"
            signers.add(e["validator"])
        if 3 * sum(ws.get(v, 0) for v in signers) <= 2 * sum(ws.values()):
            return "The evidence does not show a formed lock (its signers held at most 2/3 of the lock weight)"
        return None
    return "Invalid validator_slash payload"


def slash_evidence_problem(bc, chain_id: str, d, block_index: int = 0) -> Optional[str]:
    """v4 equivocation evidence (docs/27-chainlocks.md): two attestations by ONE registered, not yet slashed validator for two
    DIFFERENT blocks at the SAME height, both validly signed for this chain. Anyone may submit it (it is the reporter's reward).
    Rules v12 adds InstantLock evidence (a "kind" key): see `ilock_evidence_problem`."""
    if isinstance(d, dict) and "kind" in d:
        return ilock_evidence_problem(bc, chain_id, d, block_index)
    if (not isinstance(d, dict) or set(d) != {"validator", "height", "pk", "a", "b"}
            or not isinstance(d["validator"], str) or not isinstance(d["pk"], str)
            or not isinstance(d["height"], int) or isinstance(d["height"], bool) or d["height"] < 0):
        return "Invalid validator_slash payload"
    if chain_id != bc.chain_id:
        return "Chain ID mismatch"
    items = []
    for k in ("a", "b"):
        e = d[k]
        if (not isinstance(e, dict) or set(e) != {"hash", "sig"} or not isinstance(e["hash"], str)
                or not isinstance(e["sig"], str) or not _HEX64.fullmatch(e["hash"])):
            return "Invalid validator_slash payload"
        items.append(e)
    if items[0]["hash"] == items[1]["hash"]:
        return "Slash evidence must name two different blocks"
    v = bc.registry.get_info(d["validator"])
    if v is None:
        return "Validator not found"
    if v.slash_count > 0:
        return "Validator already slashed"
    if d["height"] < v.registered_at:
        return "Slash evidence is older than the validator's registration"
    from .sigscheme import verify_sender
    for e in items:
        att = evidence_attestation(chain_id, d["validator"], d["height"], e["hash"], d["pk"], e["sig"])
        ok, _kind, _msg = verify_sender(att.sender, att.public_key, att.signature, att.tx_hash())
        if not ok:
            return "Invalid slash evidence signature"
    return None


_NAME_TYPES = ("name_register", "name_renew", "name_transfer", "name_set_primary")
FAIR_TYPES = ("token_fair_create", "token_fair_mint", "token_fair_close", "token_fair_unlock")
_SALE_FOLLOWUPS = ("listing_buy", "listing_cancel", "auction_bid", "auction_settle", "auction_cancel")


def activation_height(t: str, d) -> int:
    """First block an asset action is valid in (rules v10): ArtNames and the sale of names from
    ARTNAMES_ACTIVATION_HEIGHT, the sale of ArtNFTs from ARTNFT_TRANSFER_HEIGHT, art_multisend from block 1, the rest
    (tokens, collections, market, order book, pools, vaults) from ASSETS_ACTIVATION_HEIGHT. Buying, bidding on, settling
    and cancelling work as soon as anything can be offered (they need an existing listing / auction anyway)."""
    if t == "art_multisend":
        return 1
    if t in FAIR_TYPES:
        return C.FAIR_MINT_ACTIVATION_HEIGHT
    if t in _NAME_TYPES:
        return C.ARTNAMES_ACTIVATION_HEIGHT
    if t in ("listing_create", "auction_create") and isinstance(d, dict):
        if (t == "listing_create" and d.get("kind") == "name") or (t == "auction_create" and "name" in d and "nft" not in d):
            return C.ARTNAMES_ACTIVATION_HEIGHT
        if (t == "listing_create" and d.get("kind") == "artnft") or (t == "auction_create" and "nft" in d):
            return C.ARTNFT_TRANSFER_HEIGHT
    if t in _SALE_FOLLOWUPS:
        return min(C.ASSETS_ACTIVATION_HEIGHT, C.ARTNAMES_ACTIVATION_HEIGHT, C.ARTNFT_TRANSFER_HEIGHT)
    return C.ASSETS_ACTIVATION_HEIGHT


def check_apply(bc, tx, ctx, block_index: int, block_ts: int, bal_fn) -> Optional[str]:
    """Validate and apply one action. `bal_fn(addr)` -> spendable ART (float)
    AFTER this tx's burn and fee. Returns an error string or None."""
    t, who = tx.tx_type, tx.sender
    if len(tx.memo) > memo_limit(t):
        return "Memo too long"
    if t in ASSET_ACTION_TYPES:
        if t in SHIELD_ACTION_TYPES or t in SPOOL_ACTION_TYPES:
            from ..governance.proposals import feature_problem
            err = feature_problem(bc.governance, t, block_index)       # earliest height + the governance switch
            if err:
                return err
        else:
            h = activation_height(t, _json(tx))
            if block_index < h:
                return f"{t} is not active before block {h}"
    if t == "nft_transfer" and block_index < C.ARTNFT_TRANSFER_HEIGHT:
        return f"ArtNFTs cannot be transferred before block {C.ARTNFT_TRANSFER_HEIGHT}"
    want = required_amount(bc, tx)
    if want is None:
        return f"Invalid {t} payload"
    if t == "spool_deposit" and block_index >= C.RULES_V16_HEIGHT:
        from . import spool
        err = spool.budget_ok(bc, _json(tx), tx.amount)
        if err:
            return err
    elif tx.amount != want:
        return f"{t} must burn exactly {want} artoshi (got {tx.amount})"
    if t != "nft_transfer" and tx.recipient != ZERO_ADDR:
        return f"{t} recipient must be the zero address"
    reg = bc.registry

    if t in ASSET_ACTION_TYPES:
        from . import assets
        return assets.apply(bc, tx, _json(tx), ctx, block_index, block_ts)

    if t == "nft_transfer":
        from .security import is_valid_address
        if not is_valid_address(tx.recipient) or tx.recipient == who:
            return "Invalid nft_transfer recipient"
        nft = bc.nfts.get(tx.memo)
        if nft is None:
            return "NFT not found"
        if nft.owner != who:
            return "Not your NFT"
        if nft.staked_to:
            return "NFT is locked by a validator"
        _touch_nft(bc, ctx, nft.nft_id)
        nft.owner = tx.recipient
        return None

    if t == "nft_merge":
        from .nft_ops import validate_merge, execute_merge
        ids = _ids(_json(tx).get("nfts"))
        if len(set(ids)) != len(ids):
            return "Duplicate NFT in merge"
        nfts = [bc.nfts.get(i) for i in ids]
        if any(n is None for n in nfts):
            return "NFT not found"
        ok, msg = validate_merge(nfts, who, want)      # fee itself was already burned
        if not ok:
            return msg
        for n in nfts:
            _touch_nft(bc, ctx, n.nft_id)
        ok, msg, merged = execute_merge(nfts, who, bc.nfts, seed=tx.tx_hash(),
                                        timestamp=block_ts)
        if not ok:
            return msg
        ctx["nft"].setdefault(merged.nft_id, None)        # created: undo = delete
        return None

    # everything below touches the registry / governance
    _backup(bc, ctx)

    if t == "validator_register":
        d = _json(tx)
        burn, lock = _ids(d.get("burn")), _ids(d.get("lock"))
        name = d.get("name", "")
        if burn is None or lock is None or not isinstance(name, str):
            return "Invalid validator_register payload"
        for nid in burn + lock:
            _touch_nft(bc, ctx, nid)
        ok, msg = reg.register(who, burn, lock, bc.nfts, bc.height + 0, bal_fn, name=name)
        return None if ok else msg

    if t == "validator_set_name":
        ok, msg = reg.set_name(who, tx.memo)
        return None if ok else msg

    if t == "validator_exit":
        v = reg.get_info(who)
        if v is not None:
            for nid in v.nft_ids:
                _touch_nft(bc, ctx, nid)
        ok, msg = reg.exit_validator(who, bc.height, bc.nfts)
        return None if ok else msg

    if t == "validator_slash":
        d = _json(tx)
        err = slash_evidence_problem(bc, tx.chain_id, d, block_index)
        if err:
            return err
        v = reg.get_info(d["validator"])
        for nid in (v.nft_ids if v else []):
            _touch_nft(bc, ctx, nid)
        ok, msg = reg.slash(d["validator"], who, bc.height, bc.nfts)
        return None if ok else msg

    if t == "validator_commission":
        d = _json(tx)
        bps = d.get("bps") if d else None
        if not isinstance(bps, int) or isinstance(bps, bool) or not (0 <= bps <= 10000):
            return "Invalid commission payload"
        ok, msg = reg.set_commission(who, bps / 10000.0, bc.height)
        return None if ok else msg

    if t in ("stake", "unstake"):
        d = _json(tx)
        val, amt = (d.get("validator"), d.get("amount")) if d else (None, None)
        if not isinstance(val, str) or not isinstance(amt, int) or isinstance(amt, bool) or amt <= 0:
            return f"Invalid {t} payload"
        art = float(artoshi_to_art(amt))
        if t == "stake":
            ok, msg = reg.stake(who, val, art, bc.height, bal_fn)
        else:
            ok, msg = reg.unstake(who, val, art, bc.height)
        return None if ok else msg

    if t == "claim":
        a1 = reg.staker_rewards.get(who, 0.0)
        v = reg.get_info(who)
        a2 = v.total_earned if v else 0.0
        sat = int(round(a1 * 1e8)) + int(round(a2 * 1e8))
        if sat <= 0:
            return "Nothing to claim"
        reg.staker_rewards[who] = 0.0
        if v:
            v.total_earned = 0.0
        key = hashlib.sha256(f"claim:{tx.tx_hash()}".encode()).hexdigest()
        ctx["mints"].append((key, who, sat))
        return None

    if t in ("gov_propose", "gov_vote") and not C.GOVERNANCE_ENABLED:
        return "Governance is disabled in this version"

    if t == "gov_propose":                      # v5 feature-switch governance (docs/28-governance.md); the deposit is burned by the tx
        _backup(bc, ctx)
        return bc.governance.propose(_json(tx), who, tx.tx_hash(), bc.height, block_index, reg._snapshot(None))

    if t == "gov_vote":
        _backup(bc, ctx)
        return bc.governance.vote(_json(tx), who, block_index, reg.has_bonded_stake(who))

    return f"Unknown action {t!r}"
