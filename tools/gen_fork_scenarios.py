"""Writes docs/golden_forks.json: sequences of block submissions that make a Python node (the oracle) extend,
cache, reorganise, refuse. After EVERY submission the oracle's verdict, tip, height, state hash and cache sizes
are recorded; the Rust ForkChain must reproduce all of them.

Usage: python3 tools/gen_fork_scenarios.py
"""
import copy, hashlib, importlib.util, json, os, random, shutil, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_spec = importlib.util.spec_from_file_location("gen_golden_chain", os.path.join(ROOT, "tools", "gen_golden_chain.py"))
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)

from artcoin.core import constants as C, poaw as P
import artcoin.core.blockchain as bc_mod
from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block, Transaction, merkle_root
from artcoin.core.state_hash import state_hash
from artcoin.wallet.wallet import Wallet

ZERO = "0" * 64
FIXED_NOW = 1_800_000_000          # the oracle's clock during submissions (deterministic vectors, testable drift rule)


def classify(ok, msg):
    if ok:
        return "reorg" if msg.startswith("Reorg") else "extended"
    return "orphan" if msg.startswith("Orphan") else "rejected"


class Scenario:
    def __init__(self, name):
        self.name = name
        C.INITIAL_DIFFICULTY = 4
        C.MAX_FUTURE_DRIFT = 10 ** 9
        C.LAUNCH_TIMESTAMP = 0
        C.COINBASE_MATURITY = 1      # (the vectors spend a coinbase right after mining it; tools/gen_maturity_golden.py covers the rule)   # golden vectors use fixed old timestamps
        self.oracle = Blockchain(testnet=True)
        self.wallets = [Wallet(f"fork{i}", _entropy=hashlib.sha256(b"fork%d" % i).digest()[:16]) for i in range(4)]
        self.steps = []
        self.nonce = {}

    # -- building blocks (never touches the oracle) --
    def builder(self, upto_blocks):
        """A fresh node that has accepted `upto_blocks` (list of Block)."""
        b = Blockchain(testnet=True)
        for blk in upto_blocks:
            ok, msg = b.submit_block(copy.deepcopy(blk))
            assert ok, msg
        return b

    def make(self, node, miner, gap, txs=(), submit=True):
        node.pending_tx = list(txs)
        cand = node.create_candidate(miner.address)
        ts = node.last_block.timestamp + gap
        cand.timestamp = ts
        cand.transactions[0].timestamp = ts
        cand.difficulty = node.required_difficulty(ts)
        cand = G.mine(cand)
        out = copy.deepcopy(cand)
        if submit:
            ok, msg = node.submit_block(cand)
            assert ok, msg
        return out

    def branch(self, from_height, gaps, miner_idx, txs_per_block=None):
        """Blocks mined on top of the oracle's main chain at `from_height`."""
        node = self.builder(self.oracle.chain[1:from_height + 1])
        out = []
        for k, g in enumerate(gaps):
            out.append(self.make(node, self.wallets[miner_idx], g, (txs_per_block or {}).get(k, ())))
        return out

    # -- feeding the oracle --
    def submit(self, blk, note=""):
        d = blk.to_dict()
        nbytes = len(json.dumps(d).encode())
        import time as _t
        real, _t.time = _t.time, (lambda: float(FIXED_NOW))
        try:
            ok, msg = self.oracle.submit_block(copy.deepcopy(blk))
        finally:
            _t.time = real
        self.steps.append({
            "note": note, "block": d, "bytes": nbytes, "now": FIXED_NOW,
            "py": {"ok": ok, "kind": classify(ok, msg), "msg": msg},
            "tip": self.oracle.last_block.hash, "height": self.oracle.height,
            "state_hash": state_hash(self.oracle),
            "side": len(self.oracle.side_blocks), "orphans": len(self.oracle.orphan_blocks)})
        return ok, msg

    def pay(self, node, w, to, amount, ts):
        n = max(self.nonce.get(w.address, 0), node.account_nonces[w.address]) + 1
        self.nonce[w.address] = n
        return G.transfer(w, to.address, amount, 5_000, n, ts - 5, node.chain_id)

    def result(self):
        return {"name": self.name, "params": G.params(), "chain_id": self.oracle.chain_id,
                "genesis_hash": self.oracle.chain[0].hash, "steps": self.steps}


def forks():
    C.MAX_REORG_DEPTH = 5            # small finality depth so the "too deep" case is short
    C.MAX_SIDE_BLOCKS = 64
    bc_mod.MAX_ORPHANS = 16
    S = Scenario("forks")
    W = S.wallets
    # 1. main chain: 12 blocks, steady gaps, a few transfers
    node = S.oracle
    mainline = []
    for i in range(12):
        txs = []
        if i >= 3 and i % 3 == 0:
            txs.append(S.pay(node, W[0], W[1], 2 * 10 ** 8, 1_700_000_000 + 40 * i))
        blk = S.make(Blockchain(testnet=True), W[0], 1) if False else None
        # mine on a builder that mirrors the oracle so the oracle is only fed through submit()
        b = S.builder(node.chain[1:])
        blk = S.make(b, W[i % 2], 40 if i else 1_700_000_000 - b.last_block.timestamp, txs)
        S.submit(blk, f"main {i + 1}")
    h = S.oracle.height

    # 2. longer branch from h-3 in order -> reorg when its work passes the tail's
    br = S.branch(h - 3, [35, 35, 35, 35, 35], 2)
    for k, b in enumerate(br):
        S.submit(b, f"branch longer {k + 1}/{len(br)}")
    h = S.oracle.height

    # 3. children before parents (out of order), then the missing parent -> reconsider descendants
    br = S.branch(h - 2, [30, 30, 30, 30], 3)
    for k in (3, 2, 1, 0):
        S.submit(br[k], f"out of order {k + 1}")
    h = S.oracle.height

    # 4. a short but HARD branch (tiny gaps => high difficulty) against a long but EASY tail
    easy = S.branch(h, [9000, 9000, 9000, 9000], 0)             # extend main with easy blocks (stall rule helps)
    for k, b in enumerate(easy):
        S.submit(b, f"easy tail {k + 1}")
    h = S.oracle.height
    hard = S.branch(h - 4, [1, 1, 1], 1)
    for k, b in enumerate(hard):
        S.submit(b, f"hard short branch {k + 1}")
    h = S.oracle.height

    # 5. equal work: an identical-gap branch by another miner must NOT replace the incumbent
    tail_gaps = [S.oracle.chain[i].timestamp - S.oracle.chain[i - 1].timestamp for i in range(h - 1, h + 1)]
    twin = S.branch(h - 2, tail_gaps, 3)
    for k, b in enumerate(twin):
        S.submit(b, f"equal work twin {k + 1}")
    # ... until the twin gets one more block: now it wins
    node_t = S.builder(S.oracle.chain[1:h - 1] + [Block.from_dict(b.to_dict()) for b in twin])
    extra = S.make(node_t, W[3], 30)
    S.submit(extra, "twin + 1 block wins")
    h = S.oracle.height

    # 6. a heavier branch with an INVALID block in the middle (it spends coins the sender never had); the blocks
    #    on top of it carry only valid headers, so the branch out-works the main chain and is replayed -> refused
    good = S.branch(h - 3, [30, 30, 30], 2)
    bn = S.builder(S.oracle.chain[1:h - 2] + [Block.from_dict(b.to_dict()) for b in good])
    valid = S.make(bn, W[2], 30)
    bad = copy.deepcopy(valid)
    bad_tx = S.pay(bn, W[3], W[0], 10 ** 15, bad.timestamp)
    bad.transactions = [bad.transactions[0], bad_tx]
    bad.transactions[0].amount += bad_tx.fee
    bad = G.mine(bad)
    kids = [S.make(bn, W[2], 30), S.make(bn, W[2], 30)]
    prev = bad
    for k in range(2):
        kids[k].previous_hash = prev.hash
        kids[k] = G.mine(kids[k])
        prev = kids[k]
    for k, b in enumerate(good + [bad] + kids):
        S.submit(b, f"invalid branch {k + 1}")
    S.submit(copy.deepcopy(bad), "invalid block again (now known bad)")
    h = S.oracle.height

    # 6a. blocks that EXTEND the tip delivered backwards: 3 and 2 wait in the orphan cache, block 1 connects them
    back = S.branch(S.oracle.height, [30, 30, 30], 1)
    for k in (2, 1, 0):
        S.submit(back[k], f"extension delivered backwards: block {k + 1}")
    h = S.oracle.height

    # 6b. a heavier branch that forks EXACTLY at the finality depth is accepted (the limit is "deeper than")
    boundary = len(S.oracle.chain) - C.MAX_REORG_DEPTH           # a fork_at below this is "deeper than the finality depth"
    tail = len(S.oracle.chain) - boundary
    one_too_deep = S.branch(boundary - 2, [32] + [30] * (tail + 3), 2)  # fork_at = boundary - 1: refused
    for k, b in enumerate(one_too_deep):
        S.submit(b, f"one block too deep {k + 1}")
    edge = S.branch(boundary - 1, [33] + [30] * (tail + 2), 3)          # fork_at = boundary: allowed
    for k, b in enumerate(edge):
        S.submit(b, f"fork exactly at the depth limit {k + 1}")
    h = S.oracle.height

    # 6c. a child whose index does not follow its (cached) parent must not be chained to it
    tipnode = S.builder(S.oracle.chain[1:h])                     # fork after block h-1: the tail is block h
    sib = S.make(tipnode, W[1], 40)
    S.submit(sib, "sibling X (same work as the tail)")
    odd = copy.deepcopy(sib)
    odd.previous_hash, odd.index = sib.hash, sib.index + 2
    odd.timestamp += 40
    odd.transactions = [Transaction(ZERO, W[1].address, 0, 0, odd.index, odd.timestamp, tx_type="coinbase")]
    odd.difficulty = tipnode.required_difficulty(odd.timestamp)
    odd = G.mine(odd)
    S.submit(odd, "child with a skipped index")
    S.submit(copy.deepcopy(odd), "child with a skipped index, again")

    # 7. reorg deeper than the finality depth is refused
    deep = S.branch(h - 7, [20] * 9, 1)
    for k, b in enumerate(deep):
        S.submit(b, f"too deep {k + 1}")
    h = S.oracle.height

    # 8. junk: duplicates, wrong index, bad PoW, unknown parent, far future
    S.submit(copy.deepcopy(S.oracle.chain[-1]), "resubmit the tip")
    S.submit(copy.deepcopy(S.oracle.chain[-3]), "resubmit an old main block")
    S.submit(copy.deepcopy(deep[0]), "resubmit a side block")
    stray = copy.deepcopy(S.oracle.last_block)
    stray.previous_hash = "ab" * 32
    stray.index += 1
    stray = G.mine(stray)
    S.submit(stray, "unknown parent")
    nopow = copy.deepcopy(stray)
    nopow.nonce += 1
    nopow.hash = nopow.compute_hash()
    for n in range(10000):
        nopow.nonce = n
        nopow.hash = nopow.compute_hash()
        if not P.meets_difficulty(nopow.hash, nopow.difficulty):
            break
    S.submit(nopow, "insufficient PoW")
    # timestamps beyond now + MAX_FUTURE_DRIFT: refused both as a side block and as an extension
    far = copy.deepcopy(stray)
    far.timestamp = FIXED_NOW + C.MAX_FUTURE_DRIFT + 100
    far.difficulty = S.oracle.required_difficulty(far.timestamp)
    S.submit(G.mine(far), "unknown parent, far future timestamp")
    ext = copy.deepcopy(S.oracle.last_block)
    ext.previous_hash, ext.index = S.oracle.last_block.hash, S.oracle.height + 1
    ext.timestamp = FIXED_NOW + C.MAX_FUTURE_DRIFT + 100
    ext.transactions = [Transaction(ZERO, W[0].address, 0, 0, ext.index, ext.timestamp, tx_type="coinbase")]
    ext.difficulty = S.oracle.required_difficulty(ext.timestamp)
    S.submit(G.mine(ext), "extends the tip, far future timestamp")
    for name, diff in (("claims difficulty 0", 0), ("claims an impossible-to-fail target", 0x2100FFFF), ("claims difficulty 1", 1)):
        weak = copy.deepcopy(stray)
        weak.difficulty = diff
        weak.hash = weak.compute_hash()
        S.submit(weak, f"unknown parent, {name}")

    return S.result()


def cache_pressure():
    """Tiny caches: junk with different claimed work fills them; the least-work block is evicted, an equal or
    weaker newcomer is refused, and a legitimate heavier branch still wins when it can be cached."""
    C.MAX_REORG_DEPTH = 5
    C.MAX_SIDE_BLOCKS = 6
    bc_mod.MAX_ORPHANS = 3
    S = Scenario("cache")
    W = S.wallets
    for i in range(10):
        b = S.builder(S.oracle.chain[1:])
        S.submit(S.make(b, W[i % 2], 40 if i else 1_700_000_000 - b.last_block.timestamp), f"main {i + 1}")
    rnd = random.Random(11)
    junk_blocks = []
    for k in range(20):
        j = copy.deepcopy(S.oracle.last_block)
        j.previous_hash = hashlib.sha256(b"junk%d" % k).hexdigest()
        j.index = S.oracle.height + 2 + (k % 3)
        j.timestamp = S.oracle.last_block.timestamp + rnd.choice([1, 30, 600, 9000])
        j.transactions = [Transaction(ZERO, W[k % 4].address, 0, 0, j.index, j.timestamp, tx_type="coinbase")]
        j.difficulty = S.oracle.required_difficulty(j.timestamp)
        j = G.mine(j)
        junk_blocks.append(j)
        S.submit(j, f"junk {k}")
        if k == 12:                                           # a real branch arrives while the caches are full
            h = S.oracle.height
            for n, b in enumerate(S.branch(h - 2, [25, 25, 25, 25], 2)):
                S.submit(b, f"real branch {n + 1}")
    # who is still cached? resubmitting everything shows which blocks were evicted (and in which order)
    for k, j in enumerate(junk_blocks):
        S.submit(copy.deepcopy(j), f"junk {k} again")
    for k, j in enumerate(junk_blocks):
        S.submit(copy.deepcopy(j), f"junk {k} once more")
    return S.result()


def random_scenario(seed, n_main=10, rounds=5):
    """A random fork history: branches of random length / work, delivered in random order (children first,
    duplicates), sometimes with an invalid block, plus junk. Used by the Python <-> Rust fuzz test."""
    rnd = random.Random(seed)
    C.MAX_REORG_DEPTH = rnd.choice([4, 6, 1000])
    C.MAX_SIDE_BLOCKS = rnd.choice([3, 4, 5, 8, 64])
    bc_mod.MAX_ORPHANS = rnd.choice([2, 3, 16])
    S = Scenario(f"random-{seed}")
    W = S.wallets
    gaps = [1, 20, 30, 30, 30, 600, 9000]
    for i in range(n_main):
        b = S.builder(S.oracle.chain[1:])
        S.submit(S.make(b, W[i % 2], rnd.choice(gaps) if i else 1_700_000_000 - b.last_block.timestamp), f"main {i + 1}")
    for r in range(rounds):
        h = S.oracle.height
        k = h - rnd.randrange(0, min(8, h))
        n = rnd.randrange(1, 7)
        node = S.builder(S.oracle.chain[1:k + 1])
        blocks = []
        for j in range(n):
            txs = []
            if rnd.random() < 0.4:
                sender = W[rnd.randrange(2)]
                if node.get_balance(sender.address) > 5 * 10 ** 8:
                    txs.append(S.pay(node, sender, W[rnd.randrange(4)], 10 ** 8, node.last_block.timestamp + 30))
            blocks.append(S.make(node, W[rnd.randrange(4)], rnd.choice(gaps), txs))
        if rnd.random() < 0.25 and blocks:                      # make one block of the branch invalid
            idx = rnd.randrange(len(blocks))
            bad = copy.deepcopy(blocks[idx])
            bt = S.pay(node, W[3], W[0], 10 ** 15, bad.timestamp)
            bad.transactions = [bad.transactions[0], bt]
            bad.transactions[0].amount += bt.fee
            bad = G.mine(bad)
            old = blocks[idx].hash
            blocks[idx] = bad
            for j in range(idx + 1, len(blocks)):                # re-link the rest on top of the bad block
                blocks[j].previous_hash = blocks[j - 1].hash
                blocks[j] = G.mine(blocks[j])
        order = list(range(len(blocks)))
        mode = rnd.choice(["in order", "reversed", "shuffled", "dup"])
        if mode == "reversed":
            order.reverse()
        elif mode == "shuffled":
            rnd.shuffle(order)
        elif mode == "dup":
            order = order + [rnd.randrange(len(blocks))] if blocks else order
        def junk_block(tag):
            junk = copy.deepcopy(S.oracle.last_block)
            junk.previous_hash = hashlib.sha256(b"junk%d-%d-%s" % (seed, r, tag.encode())).hexdigest()
            junk.index = S.oracle.height + 2
            junk.timestamp = S.oracle.last_block.timestamp + rnd.choice(gaps)
            junk.transactions = [Transaction(ZERO, W[0].address, 0, 0, junk.index, junk.timestamp, tx_type="coinbase")]
            junk.difficulty = S.oracle.required_difficulty(junk.timestamp)
            return G.mine(junk)
        for pos, j in enumerate(order):
            if rnd.random() < 0.45:                              # junk of random work between the branch blocks
                S.submit(junk_block(f"{pos}"), f"round {r} junk before {pos}")
            S.submit(copy.deepcopy(blocks[j]), f"round {r} {mode} block {j}")
        if rnd.random() < 0.5:
            S.submit(junk_block("end"), f"round {r} junk")
        if rnd.random() < 0.5 and blocks:                        # late re-delivery of the whole branch
            for j in range(len(blocks)):
                S.submit(copy.deepcopy(blocks[j]), f"round {r} again {j}")
    return S.result()


def cache_tiebreak():
    """Side cache of 3 holds three siblings A, B, C of EQUAL work; a harder sibling D arrives and evicts the FIRST of
    the equal minima (A). When A's child then comes, its parent is gone, so there is no reorg. (An implementation
    that evicts the last of the minima would still hold A and reorganise.)"""
    C.MAX_REORG_DEPTH = 6
    C.MAX_SIDE_BLOCKS = 3
    bc_mod.MAX_ORPHANS = 16
    S = Scenario("cache-tiebreak")
    W = S.wallets
    for i in range(10):
        b = S.builder(S.oracle.chain[1:])
        S.submit(S.make(b, W[i % 2], 40 if i else 1_700_000_000 - b.last_block.timestamp), f"main {i + 1}")
    base = S.oracle.chain[1:10]                                  # fork after block 9: the tail is block 10 only
    sibs = []
    for k in range(3):
        n = S.builder(base)
        sibs.append((S.make(n, W[k], 9000), n))                  # equal work (stall-eased, low): same gap, different miners
    hard = S.make(S.builder(base), W[3], 40)                     # a normal block: more work than the eased siblings
    for k, (blk, _) in enumerate(sibs):
        S.submit(blk, f"sibling {'ABC'[k]}")
    S.submit(hard, "harder sibling D evicts A")
    # child of C: C survived (A, the FIRST of the equal minima, was evicted), so C + child out-work the tail -> reorg.
    # An implementation that evicts the LAST minimum would have dropped C and refuse the reorganisation.
    c_node = sibs[2][1]
    S.submit(S.make(c_node, W[2], 40), "child of C (parent still cached)")
    a_node = sibs[0][1]
    S.submit(S.make(a_node, W[0], 40), "child of A (parent was evicted)")
    return S.result()


def run():
    out = {"scenarios": [forks(), cache_pressure(), cache_tiebreak()] + [random_scenario(sd, n_main=9, rounds=6) for sd in range(100, 125)]}
    path = os.path.join(ROOT, "docs", "golden_forks.json")
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    shutil.copy(path, os.path.join(ROOT, "artcoin-rs", "vectors"))
    from collections import Counter
    for sc in out["scenarios"]:
        print("wrote", sc["name"], len(sc["steps"]), "steps", dict(Counter(s["py"]["kind"] for s in sc["steps"])))


if __name__ == "__main__":
    run()
