"""ArtCoin -- shielded staking pools (docs/24-shielded-staking.md).

Every validator V can have a pool of shielded stake. Three actions, applied by the block state transition like every other native asset
action (no VM, no user code):

    spool_deposit   {"validator": V, "denom": <shares>, "pk": <33-byte point, hex>}
        tx.amount == denom * price(V) (exact). The ART moves into custody, `denom` shares are created and a note owned by `pk` is appended to
        the pool's notes of that denomination. The note is ACTIVE at once (no waiting): see "Rewards" for why nobody can profit from that.

    spool_withdraw  {"validator", "denom", "ring", "image", "to", "rfee", "c0", "s"}
        A linkable ring signature (core/ringsig.py) over the pool's notes of that denomination proves the signer owns one of them; the key image
        is the nullifier. The note is worth denom shares: `denom * a // shares` of principal (paid at once to `to`, minus the relayer fee `rfee`
        paid to tx.sender) and `denom * r // shares` of accrued rewards (MINTED to `to`; like a claim it matures for COINBASE_MATURITY blocks).
        The ring has min(SHIELD_RING_SIZE, notes deposited) members: a pool that holds fewer notes than a full ring still lets every owner out
        (a ring of one is a plain signature, with no anonymity, but nobody is ever trapped).

    spool_transfer  {"validator", "denom", "ring", "image", "new_pk", "c0", "s"}
        Spends a note and creates an active note for `new_pk` in the SAME pool: shares and the pool's money do not change, nothing is paid out.

Rewards. At the settlement of an epoch the registry gives the pool its part of the validator's staker pool (weight = the fewest shares the
pool held at any moment of the epoch, at most those at its start, x the price at the start: late money cannot earn the epoch; rules v15). That amount is not credited at once: it STREAMS
into the pool's reserve, 1/N of what is left each block for EPOCH_BLOCKS blocks, shared by the shares present in that block. So a deposit made
one block before the settlement earns one block's worth, and a withdrawal forfeits only the part not yet streamed: nobody needs a waiting
period. What this alone does NOT do (before rules v16): the stream goes to whoever holds shares while it runs, not to those who held them while it was earned.
A large deposit right after a settlement takes most of the previous epoch's reward (at the price of being locked in for the stream), and
whoever deposits first into a pool that was emptied with a stream left takes the rest of it. Rules v16 close both: a deposit waits until
the epoch it was made in is settled, then joins at a price that includes everything still to stream (activate_deposits); the stream of a
pool without shares goes back to the validator pool (return_orphans).

State (table `spool`, flat, JSON primitives; left out of the state view while empty):
    pools                      "V1,V2,..." (sorted) every validator that has a pool
    streaming                  "V1,..." pools with a stream in progress
    s:V shares   a:V principal in custody   r:V reserve already streamed in   t:V reward still to stream   l:V blocks left of the stream
    w:V fewest shares held in the epoch in progress (only after a withdrawal; rules v15)
    Rules v16: f:V:D first note a ring may use (all earlier ones were spent when the pool last had no note of this size)
    qc / qd deposits ever queued / processed   q:i "validator|denom|pk|sender|amount|height" of a waiting deposit
    x:V ART waiting   y:V shares waiting   g:V those of them that count from the epoch that began at the last boundary
    c:V:D notes ever created   m:V:D live notes   n:V:D:i pk of note i   p:pk 1   k:image block index of the spend
price(V) = (a + r) // shares  (SPOOL_INITIAL_PRICE while the pool is empty).
Safety net (turnstile): custody includes every unspent note's principal, a withdrawal needs m >= 1, shares always equal the sum of the live notes.
"""
import hashlib
import json
import os
from typing import Dict, List, Optional, Sequence, Tuple

from . import constants as C
from . import ringsig
from .assets import check_keys, is_int, pay, valid_holder_address
from .shield import _hex

TABLE = "spool"
_DOM_MSG = b"artcoin-spool-v1"


# -- reading the state ------------------------------------------------------------------------------------------------------------

def _i(st, key: str, default: int = 0) -> int:
    return st.get(TABLE, key, default)


def price(st, v: str) -> int:
    s = _i(st, f"s:{v}")
    if s <= 0:
        return C.SPOOL_INITIAL_PRICE
    return max((_i(st, f"a:{v}") + _i(st, f"r:{v}")) // s, 1)


def pool_list(st) -> List[str]:
    t = st.get(TABLE, "pools", "")
    return t.split(",") if t else []


def v16(block_index: int) -> bool:
    return block_index >= C.RULES_V16_HEIGHT


def entry_price(st, v: str) -> int:
    """Rules v16: what a NEW share costs. It includes the rewards still to stream (they were earned by the shares already there, so
    whoever joins pays for his part of them) and is rounded up, so nobody who is in the pool loses anything to a newcomer."""
    s = _i(st, f"s:{v}")
    if s <= 0:
        return C.SPOOL_INITIAL_PRICE
    return max(-(-(_i(st, f"a:{v}") + _i(st, f"r:{v}") + _i(st, f"t:{v}")) // s), 1)


def pool_value(st, v: str) -> int:
    """Artoshi the pool of validator `v` is worth (shares x price, and the deposits waiting to join): its stake as far as the cap is
    concerned."""
    return _i(st, f"s:{v}") * price(st, v) + _i(st, f"x:{v}")


def pool_snapshot(st) -> Dict[str, Tuple[int, int]]:
    """{validator: (shares, price)} of the pools that hold shares (taken at every epoch boundary)."""
    out = {}
    for v in pool_list(st):
        n = _i(st, f"s:{v}") + _i(st, f"y:{v}")      # (rules v16) deposits waiting now are active a few blocks later, for all of the next epoch
        if n > 0:
            out[v] = (n, price(st, v))
    return out


def mark_waiting(st, block_index: int) -> None:
    """Rules v16, at an epoch's last block: remember how many waiting shares count from the next epoch on (see spool_withdraw)."""
    if (block_index + 1) % C.EPOCH_BLOCKS == 0:
        for v in pool_list(st):
            _put0(st, f"g:{v}", _i(st, f"y:{v}"), {})


def take_low(st, block_index: int) -> Dict[str, int]:
    """Rules v15: {validator: fewest shares its pool held since the epoch began} for pools somebody left, forgotten at the epoch's last
    block. (Shares that left during the epoch and came back, bought again at another price, used to count for all of it at the
    price of its start.)"""
    if (block_index + 1) % C.EPOCH_BLOCKS:
        return {}
    out = {}
    for v in pool_list(st):
        if st.get(TABLE, f"w:{v}") is not None:
            out[v] = st.get(TABLE, f"w:{v}")
            st.drop(TABLE, f"w:{v}", {})
    return out


def message(chain_id: str, kind: str, validator: str, denom: int, target: str, rfee: int, relayer: str) -> bytes:
    """The 32 bytes a withdrawal / transfer signature commits to (consensus: Rust computes the same)."""
    payload = json.dumps([chain_id, kind, validator, int(denom), target, int(rfee), relayer], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(_DOM_MSG + payload.encode("utf-8")).digest()


def _put0(st, key: str, val: int, u: dict) -> None:
    """Store a counter; a zero is not kept."""
    if val:
        st.put(TABLE, key, val, u)
    elif st.get(TABLE, key) is not None:
        st.drop(TABLE, key, u)


def _add_to_list(st, key: str, v: str, u: dict) -> None:
    cur = st.get(TABLE, key, "")
    names = set(cur.split(",")) if cur else set()
    names.add(v)
    st.put(TABLE, key, ",".join(sorted(names)), u)


def _remove_from_list(st, key: str, v: str, u: dict) -> None:
    cur = st.get(TABLE, key, "")
    names = set(cur.split(",")) if cur else set()
    names.discard(v)
    if names:
        st.put(TABLE, key, ",".join(sorted(names)), u)
    elif cur:
        st.put(TABLE, key, "", u)


# -- consensus handlers -----------------------------------------------------------------------------------------------------------

def deposit_amount(bc, d) -> Optional[int]:
    if (not isinstance(d, dict) or not is_int(d.get("denom")) or d["denom"] not in C.SPOOL_DENOMS
            or not isinstance(d.get("validator"), str)):
        return None
    if v16(bc.height + 1):
        return d["denom"] * entry_price(bc.assets, d["validator"])
    return d["denom"] * price(bc.assets, d["validator"])


def budget_ok(bc, d, amount: int) -> Optional[str]:
    """Rules v16: a deposit carries at least the price of its shares now and at most C.SPOOL_BUDGET_MAX times that. The price is fixed when it becomes
    active; what is not needed comes back."""
    need = deposit_amount(bc, d)
    if need is None or not (need <= amount <= C.SPOOL_BUDGET_MAX * need):
        return f"spool_deposit must carry {need} to {C.SPOOL_BUDGET_MAX * (need or 0)} artoshi (got {amount})"
    return None


def _note_ok(st, pk_hex) -> Optional[str]:
    b = _hex(pk_hex, 33)
    if b is None or ringsig.parse_point(b) is None:
        return "Invalid pool note key"
    if st.get(TABLE, f"p:{pk_hex}") is not None:
        return "Pool note key already used"
    return None


def _append_note(st, v: str, denom: int, pk: str, u: dict) -> None:
    count = _i(st, f"c:{v}:{denom}")
    st.put(TABLE, f"n:{v}:{denom}:{count}", pk, u)
    st.put(TABLE, f"p:{pk}", 1, u)
    st.put(TABLE, f"c:{v}:{denom}", count + 1, u)


def spool_deposit(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("validator", "denom", "pk")):
        return "Invalid spool_deposit payload"
    v, denom = d["validator"], d["denom"]
    if not is_int(denom) or denom not in C.SPOOL_DENOMS:
        return "Invalid pool denomination"
    info = bc.registry.get_info(v) if isinstance(v, str) else None
    if info is None or info.exited or not info.active:
        return "Validator is not available for staking"
    # the per-validator stake cap (STAKE_CAP_PCT of all stake) covers pool money too: a pool cannot be a way around it
    room = bc.registry._stake_room_sat(v, lambda a: pool_value(st, a))
    if room is not None and tx.amount > room:
        return "Validator is at its stake cap"
    err = _note_ok(st, d["pk"])
    if err:
        return err
    from . import private_cap
    if private_cap.spool_exceeds(st, bc.height + 1, tx.amount):
        return private_cap.SPOOL_CAP_MESSAGE
    if v not in pool_list(st):
        _add_to_list(st, "pools", v, u)
    if v16(bc.height + 1):
        i = _i(st, "qc")
        st.put(TABLE, f"q:{i}", "|".join((v, str(denom), d["pk"], tx.sender, str(tx.amount), str(bc.height + 1))), u)
        st.put(TABLE, "qc", i + 1, u)
        st.put(TABLE, f"p:{d['pk']}", 1, u)           # the key is taken from now on
        st.put(TABLE, f"x:{v}", _i(st, f"x:{v}") + tx.amount, u)
        st.put(TABLE, f"y:{v}", _i(st, f"y:{v}") + denom, u)
        st.add_meta("custody_art", tx.amount, u)
        return None
    st.put(TABLE, f"s:{v}", _i(st, f"s:{v}") + denom, u)
    st.put(TABLE, f"a:{v}", _i(st, f"a:{v}") + tx.amount, u)
    st.put(TABLE, f"m:{v}:{denom}", _i(st, f"m:{v}:{denom}") + 1, u)
    _append_note(st, v, denom, d["pk"], u)
    st.add_meta("custody_art", tx.amount, u)
    return None


def _ring_and_sig(st, d, v: str, denom: int, target_msg_fn, tx):
    """Common checks of withdraw / transfer: ring, key image, signature. -> (error, image_hex)."""
    count = _i(st, f"c:{v}:{denom}")
    if _i(st, f"m:{v}:{denom}") <= 0:
        return "Pool has no such note", None
    first = _i(st, f"f:{v}:{denom}")
    n = min(C.SHIELD_RING_SIZE, count - first)
    ring, sigs = d["ring"], d["s"]
    if not isinstance(ring, list) or len(ring) != n or not all(is_int(i) and i >= 0 for i in ring):
        return "Invalid pool ring", None
    if any(ring[i] >= ring[i + 1] for i in range(n - 1)):
        return "Pool ring must be strictly ascending", None
    if ring[0] < first:
        return "Pool ring uses a note from before the pool was last empty", None
    if ring[-1] >= count:
        return "Pool ring refers to a note that does not exist", None
    image = _hex(d["image"], 33)
    if image is None or ringsig.parse_point(image) is None:
        return "Invalid key image", None
    if st.get(TABLE, f"k:{d['image']}") is not None:
        return "Pool note already spent", None
    c0b = _hex(d["c0"], 32)
    if c0b is None or not isinstance(sigs, list) or len(sigs) != n:
        return "Invalid pool signature", None
    sb = [_hex(x, 32) for x in sigs]
    if any(x is None for x in sb):
        return "Invalid pool signature", None
    pks = []
    for i in ring:
        pk = st.get(TABLE, f"n:{v}:{denom}:{i}")
        if pk is None:
            return "Pool ring refers to a note that does not exist", None
        pks.append(bytes.fromhex(pk))
    if not ringsig.verify(pks, target_msg_fn(), image, int.from_bytes(c0b, "big"), [int.from_bytes(x, "big") for x in sb]):
        return "Invalid pool ring signature", None
    return None, d["image"]


def spool_withdraw(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("validator", "denom", "ring", "image", "to", "rfee", "c0", "s")):
        return "Invalid spool_withdraw payload"
    v, denom, to, rfee = d["validator"], d["denom"], d["to"], d["rfee"]
    if not isinstance(v, str) or not is_int(denom) or denom not in C.SPOOL_DENOMS:
        return "Invalid pool denomination"
    shares = _i(st, f"s:{v}")
    if shares < denom:
        return "Pool is empty"
    if not valid_holder_address(to):
        return "Invalid pool recipient"
    a, r = _i(st, f"a:{v}"), _i(st, f"r:{v}")
    principal, reward = denom * a // shares, denom * r // shares
    if not is_int(rfee) or not (0 <= rfee <= principal):
        return "Invalid relayer fee"
    err, image = _ring_and_sig(st, d, v, denom, lambda: message(tx.chain_id, "withdraw", v, denom, to, rfee, tx.sender), tx)
    if err:
        return err
    st.put(TABLE, f"k:{image}", bc.height + 1, u)
    live = _i(st, f"m:{v}:{denom}") - 1
    st.put(TABLE, f"m:{v}:{denom}", live, u)
    if live == 0 and v16(bc.height + 1):
        st.put(TABLE, f"f:{v}:{denom}", _i(st, f"c:{v}:{denom}"), u)
    st.put(TABLE, f"s:{v}", shares - denom, u)
    if bc.height + 1 >= C.EPOCH_LOW_HEIGHT:
        now = shares - denom + _i(st, f"g:{v}")       # (g: deposits about to become active, already counted at the epoch's start)
        st.put(TABLE, f"w:{v}", min(_i(st, f"w:{v}", now), now), u)
    st.put(TABLE, f"a:{v}", a - principal, u)
    st.put(TABLE, f"r:{v}", r - reward, u)
    st.add_meta("custody_art", -principal, u)
    pay(ctx, tx, to, principal - rfee, delayed=True)   # unshield: spendable after C.UNSHIELD_DELAY blocks
    pay(ctx, tx, tx.sender, rfee, delayed=True)
    if reward > 0:                                   # rewards are minted here, like a claim (supply cap + maturity apply)
        key = hashlib.sha256(f"spoolmint:{tx.tx_hash()}".encode()).hexdigest()
        ctx["mints"].append((key, to, reward))
    return None


def spool_transfer(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("validator", "denom", "ring", "image", "new_pk", "c0", "s")):
        return "Invalid spool_transfer payload"
    v, denom = d["validator"], d["denom"]
    if not isinstance(v, str) or not is_int(denom) or denom not in C.SPOOL_DENOMS:
        return "Invalid pool denomination"
    err = _note_ok(st, d["new_pk"])
    if err:
        return err
    err, image = _ring_and_sig(st, d, v, denom, lambda: message(tx.chain_id, "transfer", v, denom, d["new_pk"], 0, tx.sender), tx)
    if err:
        return err
    st.put(TABLE, f"k:{image}", bc.height + 1, u)
    _append_note(st, v, denom, d["new_pk"], u)       # shares, principal and the live-note count do not change
    return None


# -- the reward stream (called by the block state transition, not by a transaction) ----------------------------------------------------

def stream_add(st, v: str, amount: int, u: dict) -> None:
    """The settlement of an epoch gives pool V `amount` artoshi: they stream in over the next EPOCH_BLOCKS blocks."""
    if amount <= 0:
        return
    st.put(TABLE, f"t:{v}", _i(st, f"t:{v}") + amount, u)
    st.put(TABLE, f"l:{v}", int(C.EPOCH_BLOCKS), u)
    _add_to_list(st, "streaming", v, u)


def activate_deposits(st, block_index: int, is_live) -> List[Tuple[str, int]]:
    """Rules v16, at the settlement of an epoch (after its rewards joined the streams): the deposits made up to that epoch's last block
    become active, all of them at one price per pool. So nobody gets a part of a reward earned before he joined, whether it is still
    streaming or was just settled, and a deposit never fails because the price moved by a block. A deposit whose budget does not reach
    the price, or whose validator left, comes back whole. -> [(address, artoshi)] to pay back, in order."""
    boundary = block_index - C.ATTEST_WINDOW          # the last block of the settled epoch
    refunds, prices, failed, i = [], {}, set(), _i(st, "qd")
    end = _i(st, "qc")
    while i < end:
        v, denom, pk, sender, amount, height = st.get(TABLE, f"q:{i}").split("|")
        if int(height) > boundary:
            break
        denom, amount = int(denom), int(amount)
        if v not in prices:
            prices[v] = entry_price(st, v)
        st.drop(TABLE, f"q:{i}", {})
        i += 1
        _put0(st, f"x:{v}", _i(st, f"x:{v}") - amount, {})
        _put0(st, f"y:{v}", _i(st, f"y:{v}") - denom, {})
        need = denom * prices[v]
        if is_live(v) and need <= amount:
            st.put(TABLE, f"s:{v}", _i(st, f"s:{v}") + denom, {})
            st.put(TABLE, f"a:{v}", _i(st, f"a:{v}") + need, {})
            st.put(TABLE, f"m:{v}:{denom}", _i(st, f"m:{v}:{denom}") + 1, {})
            _append_note(st, v, denom, pk, {})
            back = amount - need
        else:
            st.drop(TABLE, f"p:{pk}", {})
            failed.add(v)
            back = amount
        if back:
            st.add_meta("custody_art", -back, {})
            refunds.append((sender, back))
    if i != _i(st, "qd"):
        st.put(TABLE, "qd", i, {})
    for v in pool_list(st):
        _put0(st, f"g:{v}", 0, {})
    for v in sorted(failed):                          # they were counted at the start of the epoch, but never came
        now = _i(st, f"s:{v}")
        st.put(TABLE, f"w:{v}", min(_i(st, f"w:{v}", now), now), {})
    return refunds


def return_orphans(st) -> int:
    """Rules v16: what a pool without shares still had to stream belongs to nobody in it. Artoshi that go back to the validator pool
    of the running epoch (they used to wait for whoever deposited next, who got all of it for one share)."""
    total = 0
    for v in [x for x in st.get(TABLE, "streaming", "").split(",") if x]:
        if _i(st, f"s:{v}") <= 0:
            total += _i(st, f"t:{v}")
            st.put(TABLE, f"t:{v}", 0, {})
            st.put(TABLE, f"l:{v}", 0, {})
            _remove_from_list(st, "streaming", v, {})
    return total


def active_at(height: int) -> int:
    """The block in which a deposit made in block `height` becomes active (or comes back)."""
    return (height // C.EPOCH_BLOCKS + 1) * C.EPOCH_BLOCKS + C.ATTEST_WINDOW - 1


def refund_key(block_index: int, i: int) -> str:
    return hashlib.sha256(f"spoolrefund:{block_index}:{i}".encode()).hexdigest()


def block_hook(st, u: dict) -> None:
    """Once per block: every pool with a stream releases 1/left of what is still to come into its reserve (paused while it holds no shares)."""
    for v in [x for x in st.get(TABLE, "streaming", "").split(",") if x]:
        left, shares = _i(st, f"l:{v}"), _i(st, f"s:{v}")
        if left <= 0:
            _remove_from_list(st, "streaming", v, u)
            continue
        if shares <= 0:
            continue
        t = _i(st, f"t:{v}")
        x = t // left
        st.put(TABLE, f"t:{v}", t - x, u)
        st.put(TABLE, f"r:{v}", _i(st, f"r:{v}") + x, u)
        st.put(TABLE, f"l:{v}", left - 1, u)
        if left - 1 <= 0:
            _remove_from_list(st, "streaming", v, u)


# -- invariants -----------------------------------------------------------------------------------------------------------------

def custody_total(table: dict) -> int:
    """Principal the pools hold in custody and the deposits that wait to join (used by the invariant check)."""
    return sum(v for k, v in table.items() if k.startswith("a:")) + sum(int(q[4]) for q in waiting(table))


def waiting(table: dict) -> List[list]:
    """The queued deposits: [validator, denom, pk, sender, amount, height] (all text)."""
    return [table[f"q:{i}"].split("|") for i in range(table.get("qd", 0), table.get("qc", 0))]


def ring_notes(table: dict, v: str, denom: int) -> Dict[int, str]:
    """{index: pk} of the notes a ring may use (client side)."""
    return {i: table[f"n:{v}:{denom}:{i}"] for i in range(table.get(f"f:{v}:{denom}", 0), table.get(f"c:{v}:{denom}", 0))}


def check_invariants(table: dict) -> List[str]:
    errs = []
    pools = [x for x in table.get("pools", "").split(",") if x]
    for v in pools:
        live = sum(d * table.get(f"m:{v}:{d}", 0) for d in C.SPOOL_DENOMS)
        if table.get(f"s:{v}", 0) != live:
            errs.append(f"spool {v}: shares != live notes")
        if min(table.get(f"a:{v}", 0), table.get(f"r:{v}", 0), table.get(f"t:{v}", 0)) < 0:
            errs.append(f"spool {v}: negative amount")
        for d in C.SPOOL_DENOMS:
            if table.get(f"m:{v}:{d}", 0) < 0 or table.get(f"m:{v}:{d}", 0) > table.get(f"c:{v}:{d}", 0):
                errs.append(f"spool {v}/{d}: live notes out of range")
        q = [w for w in waiting(table) if w[0] == v]
        if table.get(f"x:{v}", 0) != sum(int(w[4]) for w in q) or table.get(f"y:{v}", 0) != sum(int(w[1]) for w in q):
            errs.append(f"spool {v}: waiting deposits do not add up")
        if table.get(f"s:{v}", 0) == 0 and (table.get(f"a:{v}", 0) or table.get(f"r:{v}", 0)):
            errs.append(f"spool {v}: value without shares")
    if sum(1 for k in table if k.startswith("n:")) + len(waiting(table)) != sum(1 for k in table if k.startswith("p:")):
        errs.append("spool: note count != key marks")
    return errs


# -- client side (wallet / CLI): never used by consensus --------------------------------------------------------------------------------

def pick_ring(notes_pks: Dict[int, str], my_index: int, rng=None) -> List[int]:
    """The ring a note owner must use: every note when the pool holds at most SHIELD_RING_SIZE of them, else a random selection including
    `my_index`. `notes_pks` = index -> pk of ALL notes of the pool's denomination."""
    total = len(notes_pks)
    if total <= C.SHIELD_RING_SIZE:
        return sorted(notes_pks)
    import random
    from .shield import recent_biased_decoys
    r = rng or random.SystemRandom()
    others = [i for i in notes_pks if i != my_index]
    return sorted(recent_biased_decoys(others, C.SHIELD_RING_SIZE - 1, r) + [my_index])


def _sign(note: dict, notes_pks: Dict[int, str], msg_fn, ring=None, my_index=None):
    if my_index is None:
        found = [i for i, pk in notes_pks.items() if pk == note["pk"]]
        if not found:
            raise ValueError("this note is not in the pool (deposit not confirmed yet?)")
        my_index = found[0]
    ring = list(ring) if ring is not None else pick_ring(notes_pks, my_index)
    if my_index not in ring:
        raise ValueError("ring must contain the note")
    pks = [bytes.fromhex(notes_pks[i]) for i in ring]
    image, c0, s = ringsig.sign(pks, ring.index(my_index), int(note["secret"], 16), msg_fn)
    return ring, image, c0, s


def build_withdraw(note: dict, validator: str, notes_pks: Dict[int, str], chain_id: str, to: str, rfee: int, relayer: str,
                   ring=None, my_index=None) -> dict:
    ring, image, c0, s = _sign(note, notes_pks, message(chain_id, "withdraw", validator, note["denom"], to, rfee, relayer), ring, my_index)
    return {"validator": validator, "denom": note["denom"], "ring": ring, "image": image.hex(), "to": to, "rfee": int(rfee),
            "c0": ringsig.scalar_bytes(c0).hex(), "s": [ringsig.scalar_bytes(x).hex() for x in s]}


def build_transfer(note: dict, validator: str, notes_pks: Dict[int, str], chain_id: str, new_pk: str, relayer: str,
                   ring=None, my_index=None) -> dict:
    ring, image, c0, s = _sign(note, notes_pks, message(chain_id, "transfer", validator, note["denom"], new_pk, 0, relayer), ring, my_index)
    return {"validator": validator, "denom": note["denom"], "ring": ring, "image": image.hex(), "new_pk": new_pk,
            "c0": ringsig.scalar_bytes(c0).hex(), "s": [ringsig.scalar_bytes(x).hex() for x in s]}
