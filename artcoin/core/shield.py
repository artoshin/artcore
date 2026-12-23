"""ArtCoin -- native shield pool (docs/22-shield-pool.md).

POST-QUANTUM NOTE (docs/25-post-quantum.md): note keys (`pk`) and every ring member are PUBLIC points on chain, with no hash in
front of them. The privacy and the custody of unspent notes rest on secp256k1 alone: a quantum computer (Shor) could later
spend unspent notes and, from the public keys, work out which note each past withdrawal used. Classical privacy only.

Two actions, both applied by the block state transition like every other native asset action (no VM, no user code):

    shield_deposit   {"denom": <artoshi>, "pk": <33-byte point, hex>}
        tx.amount == denom. The ART moves from the sender's UTXOs into custody (meta.custody_art) and `pk` is appended
        to the list of notes of that denomination. The depositor keeps the secret key x of pk (pk = x*G).

    shield_withdraw  {"denom", "ring": [16 ascending note indexes], "image": <key image>, "to": <address>,
                      "rfee": <artoshi>, "c0": <hex32>, "s": [16 x hex32]}
        tx.amount == 0. A linkable ring signature over the 16 notes proves that the signer owns one of them; the key
        image is the nullifier (recorded, so the same note cannot be withdrawn twice). The pool pays denom - rfee to
        `to` and rfee to tx.sender (the "relayer": whoever signs and submits the transaction and pays its network fee,
        which lets the real owner stay away from any funded address). The signed message binds denom, `to`, rfee,
        tx.sender and the chain id, so a miner or relay cannot redirect the payout or steal the relayer fee.

State (one flat table, `shield`, all values JSON primitives; the table is left out of the state view while empty so the
state hash of a chain that never used the pool is unchanged):
    c:<denom>        number of notes ever deposited
    s:<denom>        number of notes withdrawn
    n:<denom>:<i>    pk (hex) of note i
    p:<pk>           1  (a pk may be deposited once: two notes with one key would share a key image)
    k:<image>        height at which that key image (nullifier) was spent

Safety net (turnstile): custody_art includes every unspent note, a withdrawal needs s < c, so even a total break of the
ring signature can never take out more ART than was deposited.
"""
import hashlib
import json
import os
from typing import Dict, List, Optional, Sequence, Tuple

from . import constants as C
from . import ringsig
from .assets import check_keys, is_int, pay, valid_holder_address

TABLE = "shield"
_DOM_MSG = b"artcoin-shield-withdraw-v1"


def _hex(v, nbytes: int) -> Optional[bytes]:
    """Exactly 2*nbytes lowercase hex digits (no whitespace, no uppercase) or None."""
    if not isinstance(v, str) or len(v) != nbytes * 2 or any(ch not in "0123456789abcdef" for ch in v):
        return None
    return bytes.fromhex(v)


def withdraw_message(chain_id: str, denom: int, to: str, rfee: int, relayer: str) -> bytes:
    """The 32 bytes a withdrawal signature commits to (consensus: Rust computes the same)."""
    payload = json.dumps([chain_id, int(denom), to, int(rfee), relayer], separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(_DOM_MSG + payload).digest()


# -- consensus handlers --------------------------------------------------------------------------------------------

def deposit_amount(bc, d) -> Optional[int]:
    if not isinstance(d, dict) or not is_int(d.get("denom")) or d["denom"] not in C.SHIELD_DENOMS:
        return None
    return d["denom"]


def shield_deposit(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("denom", "pk")):
        return "Invalid shield_deposit payload"
    denom = d["denom"]
    if not is_int(denom) or denom not in C.SHIELD_DENOMS:
        return "Invalid shield denomination"
    pkb = _hex(d["pk"], 33)
    if pkb is None or ringsig.parse_point(pkb) is None:
        return "Invalid shield note key"
    if st.get(TABLE, f"p:{d['pk']}") is not None:
        return "Shield note key already used"
    from . import private_cap
    if private_cap.shield_exceeds(st, bc.height + 1, denom):
        return private_cap.SHIELD_CAP_MESSAGE
    count = st.get(TABLE, f"c:{denom}", 0)
    st.put(TABLE, f"n:{denom}:{count}", d["pk"], u)
    st.put(TABLE, f"p:{d['pk']}", 1, u)
    st.put(TABLE, f"c:{denom}", count + 1, u)
    st.add_meta("custody_art", denom, u)
    return None


def shield_withdraw(bc, tx, d, ctx) -> Optional[str]:
    st, u = bc.assets, ctx["assets"]
    if not check_keys(d, ("denom", "ring", "image", "to", "rfee", "c0", "s")):
        return "Invalid shield_withdraw payload"
    denom = d["denom"]
    if not is_int(denom) or denom not in C.SHIELD_DENOMS:
        return "Invalid shield denomination"
    count = st.get(TABLE, f"c:{denom}", 0)
    spent = st.get(TABLE, f"s:{denom}", 0)
    if spent >= count:
        return "Shield pool is empty"
    first = st.get(TABLE, f"f:{denom}", 0)    # rules v16: notes before it were all spent (the pool was empty once): they hide nothing
    n = min(C.SHIELD_RING_SIZE, count - first)        # the ring is every note of a small pool, 16 of a big one; never the sender's choice
    ring, sigs = d["ring"], d["s"]
    if not isinstance(ring, list) or len(ring) != n or not all(is_int(i) and i >= 0 for i in ring):
        return "Invalid shield ring"
    if any(ring[i] >= ring[i + 1] for i in range(n - 1)):
        return "Shield ring must be strictly ascending"
    if n and ring[0] < first:
        return "Shield ring uses a note from before the pool was last empty"
    if n and ring[-1] >= count:
        return "Shield ring refers to a note that does not exist"
    rfee, to = d["rfee"], d["to"]
    if not is_int(rfee) or not (0 <= rfee < denom):
        return "Invalid relayer fee"
    if not valid_holder_address(to):
        return "Invalid shield recipient"
    image = _hex(d["image"], 33)
    if image is None or ringsig.parse_point(image) is None:
        return "Invalid key image"
    if st.get(TABLE, f"k:{d['image']}") is not None:
        return "Shield note already spent"
    c0b = _hex(d["c0"], 32)
    if c0b is None or not isinstance(sigs, list) or len(sigs) != n:
        return "Invalid shield signature"
    sb = [_hex(x, 32) for x in sigs]
    if any(x is None for x in sb):
        return "Invalid shield signature"
    pks = []
    for i in ring:
        pk = st.get(TABLE, f"n:{denom}:{i}")
        if pk is None:
            return "Shield ring refers to a note that does not exist"
        pks.append(bytes.fromhex(pk))
    msg = withdraw_message(tx.chain_id, denom, to, rfee, tx.sender)
    if not ringsig.verify(pks, msg, image, int.from_bytes(c0b, "big"), [int.from_bytes(x, "big") for x in sb]):
        return "Invalid shield ring signature"
    st.put(TABLE, f"k:{d['image']}", bc.height + 1, u)
    st.put(TABLE, f"s:{denom}", spent + 1, u)
    if spent + 1 == count and bc.height + 1 >= C.RULES_V16_HEIGHT:
        st.put(TABLE, f"f:{denom}", count, u)
    st.add_meta("custody_art", -denom, u)
    pay(ctx, tx, to, denom - rfee, delayed=True)       # unshield: spendable after C.UNSHIELD_DELAY blocks
    pay(ctx, tx, tx.sender, rfee, delayed=True)
    return None


def ring_notes(table: dict, denom: int) -> Dict[int, str]:
    """{index: pk} of the notes a ring may use (client side)."""
    return {i: table[f"n:{denom}:{i}"] for i in range(table.get(f"f:{denom}", 0), table.get(f"c:{denom}", 0))}


def custody_total(table: dict) -> int:
    """ART the pool holds according to the shield table (used by the invariant check)."""
    total = 0
    for denom in C.SHIELD_DENOMS:
        total += (table.get(f"c:{denom}", 0) - table.get(f"s:{denom}", 0)) * denom
    return total


def check_invariants(table: dict) -> List[str]:
    errs = []
    for denom in C.SHIELD_DENOMS:
        c, s = table.get(f"c:{denom}", 0), table.get(f"s:{denom}", 0)
        if s > c:
            errs.append(f"shield {denom}: more withdrawals than deposits")
        for i in range(c):
            if f"n:{denom}:{i}" not in table:
                errs.append(f"shield {denom}: note {i} missing")
    notes = [k for k in table if k.startswith("n:")]
    keys = [k for k in table if k.startswith("p:")]
    if len(notes) != len(keys):
        errs.append("shield: note count != key marks")
    if sum(1 for k in table if k.startswith("k:")) != sum(table.get(f"s:{d}", 0) for d in C.SHIELD_DENOMS):
        errs.append("shield: key images != withdrawals")
    return errs


# -- client side (wallet / CLI): never used by consensus -------------------------------------------------------------

def new_note(denom: int) -> dict:
    """A fresh note: keep `secret` safe (it is the only way to withdraw); `pk` goes into shield_deposit."""
    while True:
        x = int.from_bytes(os.urandom(32), "big") % ringsig.N
        if ringsig.valid_scalar(x):
            break
    return {"denom": int(denom), "secret": ringsig.scalar_bytes(x).hex(),
            "pk": ringsig.point_from_scalar(x).format().hex()}


def deposit_payload(note: dict) -> dict:
    return {"denom": note["denom"], "pk": note["pk"]}


def split_amount(amount_artoshi: int) -> List[int]:
    """Greedy split of an amount into pool denominations (largest first). Raises if it is not a whole number of ART
    that the denominations can form (the smallest note is 1 ART)."""
    left = int(amount_artoshi)
    if left <= 0:
        raise ValueError("amount must be positive")
    out = []
    for d in sorted(C.SHIELD_DENOMS, reverse=True):
        k, left = divmod(left, d)
        out += [d] * k
    if left:
        raise ValueError("amount is not a whole number of ART")
    return out


def recent_biased_decoys(others, count, rng):
    """M3: decoys for a ring. Half of them come from the NEWEST notes (the newest max(3*count, 10 %) of the pool), the rest
    uniformly from all others. Uniform decoys alone make the real note stand out whenever it is recent (people often withdraw a
    note soon after depositing it), because uniformly drawn decoys are mostly old. Client side only: consensus accepts any ring."""
    others = sorted(others)
    recent_n = max(3 * count, len(others) // 10)
    recent = others[-recent_n:]
    k1 = min(count // 2, len(recent))
    picked = set(rng.sample(recent, k1)) if k1 else set()
    rest = [i for i in others if i not in picked]
    picked |= set(rng.sample(rest, count - len(picked)))
    return sorted(picked)


class SmallRingError(ValueError):
    """The pool is too small for a private withdrawal: the ring (= the anonymity set) has fewer than SHIELD_RING_SIZE notes."""


def check_live(live: int, allow_small_ring: bool) -> None:
    """Refuse a withdrawal from a pool with fewer than SHIELD_RING_SIZE notes still IN it (`live` = deposited - withdrawn). The
    ring may be full all the same, but its other members are then (mostly) notes that everybody knows to be spent."""
    if live < C.SHIELD_RING_SIZE and not allow_small_ring:
        raise SmallRingError(f"anonymity set is {live} of {C.SHIELD_RING_SIZE} (notes of this kind still in the pool): the "
                             f"withdrawal could be linked to your deposit. Wait for more deposits, or exit now without privacy.")


def pick_ring(notes_pks: Dict[int, str], my_index: int, size: int = None, rng=None) -> List[int]:
    """The ring consensus requires: every note of the denomination while the pool holds at most SHIELD_RING_SIZE of them, else
    SHIELD_RING_SIZE random notes including my_index. notes_pks: index -> pk hex for ALL known notes of the denomination."""
    size = size or C.SHIELD_RING_SIZE
    if len(notes_pks) <= size:
        return sorted(notes_pks)
    others = [i for i in notes_pks if i != my_index]
    import random
    r = rng or random.SystemRandom()
    return sorted(recent_biased_decoys(others, size - 1, r) + [my_index])


def build_withdraw(note: dict, notes_pks: Dict[int, str], chain_id: str, to: str, rfee: int, relayer: str,
                   ring: Optional[Sequence[int]] = None, my_index: Optional[int] = None,
                   allow_small_ring: bool = False) -> dict:
    """The shield_withdraw payload for `note`. `notes_pks` maps note index -> pk for the denomination; the note's
    own index is found by its pk unless given.

    A pool with fewer than SHIELD_RING_SIZE notes still lets you leave (consensus rule), but the withdrawal is then linked to
    your deposit with probability 1/ring-size: that is refused here unless the caller says so (`allow_small_ring`, the CLI's
    --exit-now, the web wallet's "Exit now (no privacy)")."""
    if my_index is None:
        found = [i for i, pk in notes_pks.items() if pk == note["pk"]]
        if not found:
            raise ValueError("this note is not in the pool (deposit not confirmed yet?)")
        my_index = found[0]
    ring = list(ring) if ring is not None else pick_ring(notes_pks, my_index)
    if my_index not in ring:
        raise ValueError("ring must contain the note")
    if len(ring) < C.SHIELD_RING_SIZE and not allow_small_ring:
        raise SmallRingError(f"anonymity set is {len(ring)} of {C.SHIELD_RING_SIZE}: this withdrawal would be linked to your deposit with "
                             f"probability 1/{len(ring)}, and a note known to be spent no longer hides anyone else's withdrawal. "
                             f"Wait for more deposits, or exit now without privacy.")
    pks = [bytes.fromhex(notes_pks[i]) for i in ring]
    msg = withdraw_message(chain_id, note["denom"], to, rfee, relayer)
    image, c0, s = ringsig.sign(pks, ring.index(my_index), int(note["secret"], 16), msg)
    return {"denom": note["denom"], "ring": ring, "image": image.hex(), "to": to, "rfee": int(rfee),
            "c0": ringsig.scalar_bytes(c0).hex(), "s": [ringsig.scalar_bytes(x).hex() for x in s]}
