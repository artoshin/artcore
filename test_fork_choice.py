"""Competing forks resolve AUTOMATICALLY (no manual /node/sync): the branch with
more cumulative work wins, side blocks are kept, and money can only be sent to a
well-formed address."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.models import Block
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.security import is_valid_address
from artcoin.wallet.wallet import Wallet
from test_multinode_convergence import digest, relay


def _mine(bc, who):
    blk = mine_instant(bc, who)
    ok, msg = bc.submit_block(blk)
    assert ok, msg
    return blk


def test_two_miners_same_height_then_one_extends_everyone_converges():
    RegtestConfig.apply()
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    wa, wb = Wallet("ma"), Wallet("mb")
    for _ in range(3):                                   # common history
        blk = _mine(a, wa.address); assert relay(a, b, blk)[0]
    a1 = _mine(a, wa.address)                            # both mine block 4 at once
    b1 = _mine(b, wb.address)
    assert a1.hash != b1.hash
    assert relay(a, b, a1)[1] == "Orphan block" and relay(b, a, b1)[1] == "Orphan block"
    assert a.height == b.height == 4 and a.last_block.hash != b.last_block.hash
    a2 = _mine(a, wa.address)                            # A extends: A's branch has more work
    ok, msg = relay(a, b, a2)                            # B already holds a1 as a side block
    assert ok, msg                                       # ...so it reorganizes by itself
    assert b.height == 5 and digest(a) == digest(b)
    assert b.last_block.hash == a2.hash


def test_deep_fork_longer_branch_wins_even_with_many_blocks():
    RegtestConfig.apply()
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    wa, wb = Wallet("ma"), Wallet("mb")
    for _ in range(2):
        blk = _mine(a, wa.address); relay(a, b, blk)
    for _ in range(3): _mine(b, wb.address)              # B's private branch: 3 blocks
    br = [_mine(a, wa.address) for _ in range(5)]        # A's branch: 5 blocks
    res = [relay(a, b, blk) for blk in br]
    assert res[-1][0], res                               # last block completes the heavier branch
    assert b.height == a.height == 7 and digest(a) == digest(b)


def test_lighter_branch_does_not_replace_the_chain():
    RegtestConfig.apply()
    a, b = Blockchain(testnet=True), Blockchain(testnet=True)
    wa, wb = Wallet("ma"), Wallet("mb")
    blk = _mine(a, wa.address); relay(a, b, blk)
    for _ in range(3): _mine(a, wa.address)
    short = [_mine(b, wb.address) for _ in range(2)]
    tip = a.last_block.hash
    for blk in short: relay(b, a, blk)
    assert a.last_block.hash == tip and a.height == 4


def test_transfer_recipient_must_be_a_valid_address():
    RegtestConfig.apply()
    bc, w = Blockchain(testnet=True), Wallet("m")
    for _ in range(3): _mine(bc, w.address)
    good = Wallet("bob").address
    assert is_valid_address(good)
    bad = [ "hello-world", good[:-1] + ("0" if good[-1] != "0" else "1"),   # wrong checksum
            "ART1" + "0" * 40, good.upper(), good + "0", ""]
    for r in bad:
        tx = w.create_tx(bc, good, 1.0, fee=0.01)
        tx.recipient = r
        tx.signature = w.sign(tx.tx_hash())
        ok, msg = bc.add_transaction(tx)
        assert not ok and ("recipient" in msg.lower() or "Empty" in msg), (r, msg)
    ok, msg = bc.add_transaction(w.create_tx(bc, good, 1.0, fee=0.01))
    assert ok, msg


# -- a node restarted from disk must behave like a fresh one (regression: no `side_blocks` after open_db/load) --

def _chain_pair_for_restart():
    from artcoin.core.regtest import RegtestConfig, mine_instant
    RegtestConfig.apply()
    return mine_instant


def test_node_restarted_from_chain_db_has_every_runtime_attribute(tmp_path):
    from artcoin.core.blockchain import Blockchain
    _chain_pair_for_restart()
    fresh = Blockchain(testnet=True)
    db = str(tmp_path / "chain.db")
    first = Blockchain.open_db(db, testnet=True)
    first.flush_state()
    restarted = Blockchain.open_db(db, testnet=True)
    assert set(fresh.__dict__) - set(restarted.__dict__) == set()


def test_node_restarted_from_chain_db_still_follows_a_heavier_fork(tmp_path):
    """The real-life sequence: node restarts from its DB, then the network shows it a heavier branch
    (and out-of-order blocks). Before the fix this raised AttributeError in the P2P handler, the node
    'penalised' its own peers and banned them, and never re-synced."""
    import json
    from artcoin.core.blockchain import Blockchain
    from artcoin.core.models import Block
    from artcoin.wallet.wallet import Wallet
    mine_instant = _chain_pair_for_restart()
    wa, wb = Wallet("a"), Wallet("b")
    db = str(tmp_path / "chain.db")
    node = Blockchain.open_db(db, testnet=True)
    for _ in range(4):
        assert node.submit_block(mine_instant(node, wb.address))[0]       # the node's own (soon-to-lose) chain
    node.flush_state()
    node = Blockchain.open_db(db, testnet=True)                           # RESTART from disk
    assert node.height == 4
    net = Blockchain(testnet=True)
    blocks = [mine_instant(net, wa.address) for _ in range(0)]
    for _ in range(9):
        b = mine_instant(net, wa.address); assert net.submit_block(b)[0]; blocks.append(b)
    results = [node.submit_block(Block.from_dict(json.loads(json.dumps(b.to_dict()))))
               for b in reversed(blocks)]                                   # newest first = worst case ordering
    assert node.height == 9 and node.last_block.hash == net.last_block.hash
    assert any(ok for ok, _ in results)
    # and the adopted chain is what is on disk now
    again = Blockchain.open_db(db, testnet=True)
    assert again.height == 9 and again.last_block.hash == net.last_block.hash
