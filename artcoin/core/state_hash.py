"""ArtCoin -- state_hash: one deterministic digest of the whole consensus state.

Why this exists
---------------
Two implementations (the Python reference and the Rust core) agree if, after
EVERY block, they hold the same state. Comparing dozens of dicts by hand does
not scale, so this module reduces the state to one SHA-256 value.

    state_hash = sha256( "artcoin-state-v2" || 0x00 || canonical_json(view) )

`view` contains ONLY consensus data, as integers and strings (no floats, no
wall-clock, no RAM-only caches such as the mempool or the attestation pool).
Canonical JSON = sorted keys, compact separators, ASCII-escaped. Sorting by
Unicode code point equals sorting UTF-8 bytes, so a Rust BTreeMap<String,_>
produces the same order.

ART float fields of the registry/governance are converted to integer artoshi
with the same `to_sat` helper the consensus code uses, so the digest does not
depend on float formatting.

Usage:   from artcoin.core.state_hash import state_hash, state_view
         h = state_hash(blockchain)
"""
import hashlib
import json

from .fixed import to_sat

STATE_HASH_VERSION = "artcoin-state-v2"
SCORE_SCALE = 10_000


def _q(x) -> int:
    """Display float (4 decimals) -> integer ten-thousandths."""
    return int(round(float(x) * SCORE_SCALE))


def _nft_view(n) -> dict:
    return {
        "nft_id": n.nft_id, "block_idx": n.block_idx, "block_height": n.block_height,
        "miner": n.miner, "art_score_q": _q(n.art_score), "art_hash": n.art_hash,
        "symmetry_q": _q(n.symmetry_score), "entropy_q": _q(n.entropy_score),
        "era": n.era, "rarity": n.rarity, "boost_pct": n.boost_pct, "owner": n.owner,
        "generation": n.generation, "parents": list(n.parent_nft_ids),
        "burned_count": n.burned_count, "timestamp": int(n.timestamp),
        "mint_timestamp": int(n.mint_timestamp), "staked_to": n.staked_to,
    }


def _validator_view(v) -> dict:
    return {
        "address": v.address, "stake_sat": to_sat(v.stake), "nft_ids": list(v.nft_ids),
        "nft_boost": int(v.nft_boost), "registered_at": int(v.registered_at),
        "active": bool(v.active), "reputation_pm": int(round(v.reputation * 1000)),
        "ema_bond_sat": to_sat(v.ema_bond), "total_earned_sat": to_sat(v.total_earned),
        "slash_count": int(v.slash_count), "exited": bool(v.exited),
        "exit_at": int(v.exit_at), "commission_bps": int(round(v.commission * 10_000)),
        "commission_updated_at": int(v.commission_updated_at), "name": v.name,
    }


def _registry_view(reg) -> dict:
    out = _registry_view_base(reg)
    if reg.boundaries:          # epoch-start bonded balances (time-weighted staking); absent while there are none
        out["boundaries"] = {str(n): {"ext": {v: dict(sorted(d.items())) for v, d in sorted(b["ext"].items())},
                                      "own": dict(sorted(b["own"].items())),
                                      **({"pool": {v: list(x) for v, x in sorted(b["pool"].items())}} if b.get("pool") else {}),
                                      **({"low": {v: dict(sorted(d.items())) for v, d in sorted(b["low"].items())}} if b.get("low") else {}),
                                      **({"pool_low": dict(sorted(b["pool_low"].items()))} if b.get("pool_low") else {})}
                             for n, b in sorted(reg.boundaries.items())}
    if getattr(reg, "low", None):       # rules v15: delegations reduced in the epoch in progress; absent while there are none
        out["low"] = {v: dict(sorted(d.items())) for v, d in sorted(reg.low.items())}
    if getattr(reg, "slashed", None):   # stake locked for ever by slashing; absent while nobody was slashed
        out["slashed"] = {a: int(x) for a, x in sorted(reg.slashed.items()) if int(x)}
    return out


def _registry_view_base(reg) -> dict:
    return {
        "validators": {a: _validator_view(v) for a, v in reg.validators.items()},
        # staker_balances[validator][staker] (see ValidatorRegistry._pay_int)
        "staker_balances": {v: {s: to_sat(x) for s, x in d.items() if to_sat(x) != 0}
                            for v, d in reg.staker_balances.items() if d},
        "staker_rewards": {a: to_sat(x) for a, x in reg.staker_rewards.items() if to_sat(x) != 0},
        "unbonding_queue": [
            {k: (to_sat(e[k]) if k == "amount" else e[k]) for k in sorted(e)}
            for e in reg.unbonding_queue],
        "epochs": {str(n): {"pool": int(e["pool"]), "heights": int(e["heights"]),
                            "attested": {a: int(c) for a, c in e["attested"].items()}}
                   for n, e in reg.epochs.items()},
    }


def state_view(bc) -> dict:
    """The consensus state of Blockchain `bc` as plain JSON-able data."""
    tip = bc.chain[-1]
    # anchor_time is None on a regtest node that never needed it (PoW off), but a
    # node restored from a snapshot back-fills it from block #1 (see
    # Blockchain._restore_difficulty_state). Normalise to the restored form so a
    # restarted node and a continuously running one hash identically.
    anchor_time = bc.anchor_time
    if anchor_time is None and len(bc.chain) > 1:
        anchor_time = next((b.timestamp for b in bc.chain if b.index == 1), None)
    # CREATION ORDER, not sorted: spending is FIFO per owner, so the order of the unspent outputs decides which
    # coins a later transaction spends. Two states with the same coins in a different order are different states.
    # (a locked output carries a 6th element: 1 = minted, locked for COINBASE_MATURITY blocks; 2 = an unshield payout, locked for UNSHIELD_DELAY blocks -- it decides what can be spent)
    utxos = [[u.tx_hash, int(u.out_idx), u.owner, int(u.amount), int(u.block_idx)] + ([int(u.mint)] if u.mint else [])
             for u in bc.utxo._utxos.values() if not u.spent]
    return {
        "tip": {"height": int(tip.index), "hash": tip.hash},
        "chain_id": bc.chain_id,
        "difficulty": int(bc.difficulty),
        "anchor_target": format(int(bc.anchor_target), "x"),
        "anchor_time": None if anchor_time is None else int(anchor_time),
        "reward_pool": int(bc.reward_pool),
        "account_nonces": {a: int(n) for a, n in bc.account_nonces.items() if n},
        "utxo": utxos,
        "nfts": {k: _nft_view(n) for k, n in bc.nfts.items()},
        "registry": _registry_view(bc.registry),
        "governance": bc.governance.view(),     # v5 feature-switch governance (governance/proposals.py)
        "attest_book": {str(h): sorted(v) for h, v in bc.attest_book.items() if v},
        "assets": bc.assets.view(),     # native tokens / collections / market / order book / pools (core/assets.py)
    }


def canonical_json(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def state_hash(bc) -> str:
    h = hashlib.sha256()
    h.update(STATE_HASH_VERSION.encode("ascii") + b"\x00")
    h.update(canonical_json(state_view(bc)))
    return h.hexdigest()
