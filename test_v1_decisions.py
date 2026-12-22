""" the four v1 decisions (docs/18-v1-decisions.md) pinned as tests.
1 no slashing  2 governance off  3 one finality depth, no dynamic checkpoints  4 a new testnet genesis."""
import importlib.util, os, sys
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from artcoin.core import constants as C

OLD_TESTNET_GENESIS = "1ca3d6ff2f350e091221ff1d8b684fff64279fdbf0f2528d7fbe0da39f3b5b77"   # the old (empty-memo) genesis
# The mainnet genesis now carries C.MAINNET_GENESIS_MEMO (the launch message). PINNED: changing a single character changes the genesis
# hash, the chain id and every transaction hash, so this test must fail loudly if the text is touched after it was agreed.
MAINNET_GENESIS = "3cf075d0f6cac1042d3a3cf0437588ea49fe44a16efc919ecb437b407b44f5e3"


def _shipped_constants():
    """constants.py as shipped (the autouse fixture of conftest.py switches governance on for the older tests)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "artcoin", "core", "constants.py")
    import artcoin.core  # the package the relative imports of constants.py resolve against
    spec = importlib.util.spec_from_file_location("artcoin.core._shipped_constants", path)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


def test_shipped_defaults():
    c = _shipped_constants()
    assert c.GOVERNANCE_ENABLED is True and c.FEATURE_GOVERNANCE is True     # v5 feature-switch governance (docs/28)
    assert c.ASSETS_ACTIVATION_HEIGHT == 52_500 and c.ARTNAMES_ACTIVATION_HEIGHT == 3_282 and c.ARTNFT_TRANSFER_HEIGHT == 6_562 and c.SHIELD_ACTIVATION_HEIGHT == c.SPOOL_ACTIVATION_HEIGHT == 210_000
    assert c.MAX_REORG_DEPTH == 144 == c.EPOCH_BLOCKS            # finality = one epoch
    assert not hasattr(c, "CHECKPOINT_INTERVAL")
    assert c.TESTNET_GENESIS_MEMO


def test_governance_transactions_are_invalid_when_it_is_off(monkeypatch):
    from artcoin.core import constants as C
    monkeypatch.setattr(C, "GOVERNANCE_ENABLED", False)
    RegtestConfig.apply()
    monkeypatch.setattr(C, "GOVERNANCE_ENABLED", False)          # apply() must not turn it back on
    bc = Blockchain(testnet=True); w = Wallet("v1gov")
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    ok, msg = bc.add_transaction(w.propose_tx(bc, "t", "d"))
    assert not ok and "Governance is disabled" in msg, msg
    monkeypatch.setattr(C, "GOVERNANCE_ENABLED", True)           # v5 default: on
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]      # past GOV_START_HEIGHT
    ok, msg = bc.add_transaction(w.propose_tx(bc, "t", "d"))
    assert ok, msg


def test_only_equivocation_is_slashed_v4():
    """v1 had no slashing. v4 (docs/27-chainlocks.md) slashes exactly one provable offence, signing two blocks at one height,
    through a `validator_slash` transaction; there are still no discretionary / uptime slashing rules."""
    from artcoin.validator import registry
    from artcoin.core.models import ACTION_TYPES
    assert not hasattr(registry, "SLASH_RULES") and hasattr(registry.ValidatorRegistry, "slash")
    assert "validator_slash" in ACTION_TYPES and C.SLASH_BPS == 1_000


def test_no_dynamic_checkpoints():
    from artcoin.core.security import CheckpointManager
    bc = Blockchain(testnet=True)
    assert set(bc.checkpoints.HARDCODED) == {0}                  # genesis only
    assert not hasattr(CheckpointManager, "add")


def test_testnet_genesis_is_new_and_mainnet_genesis_carries_the_launch_message():
    test, main = Blockchain(testnet=True), Blockchain(testnet=False)
    assert main.chain[0].hash == MAINNET_GENESIS                 # mainnet genesis: the pinned launch message
    assert main.chain[0].transactions[0].memo == C.MAINNET_GENESIS_MEMO and main.chain[0].transactions[0].memo.startswith("US debt to the penny, ")
    assert main.chain[0].hash != OLD_TESTNET_GENESIS
    assert main.chain_id == "3cf075d0f6camain"
    assert test.chain[0].hash != OLD_TESTNET_GENESIS             # a restarted testnet is a different chain ...
    assert test.chain_id != "1ca3d6ff2f35test"                   # ... with a different chain id: old transactions cannot replay
    assert test.chain_id.endswith("test") and main.chain_id.endswith("main")


# ── restart safety: a node must not mix chains (found while testing the restart procedure) ─────────────────────────────
def test_a_database_of_another_chain_is_refused(tmp_path, monkeypatch):
    """The old testnet's database (genesis without the tag) must not be opened by the restarted testnet, by either entry point."""
    import pytest
    from artcoin.core import constants as C
    db = str(tmp_path / "old.db")
    monkeypatch.setattr(C, "TESTNET_GENESIS_MEMO", "")              # what the testnet genesis was 
    old = Blockchain(testnet=True, db_path=db)
    assert old.chain[0].hash == OLD_TESTNET_GENESIS
    old.store.close()
    monkeypatch.setattr(C, "TESTNET_GENESIS_MEMO", "ArtCoin testnet 4")
    with pytest.raises(ValueError, match="another chain"):
        Blockchain.open_db(db, testnet=True)
    with pytest.raises(ValueError, match="another chain"):
        Blockchain(testnet=True, db_path=db)
    fresh = Blockchain.open_db(str(tmp_path / "new.db"), testnet=True)   # an empty database is fine
    assert fresh.height == 0


class _Cap:
    """records what a P2P peer is sent (no sockets)"""
    sent = []


def _handshake_net(monkeypatch):
    from artcoin.network import p2p as P
    sent = []

    class Peer(P.PeerConnection):
        def start(self): pass
        def send(self, command, payload):
            if not self.connected: return False
            sent.append((command, payload)); return True

    class Sock:
        def shutdown(self, *a): pass
        def close(self): pass
    monkeypatch.setattr(P, "PeerConnection", Peer)
    bc = Blockchain(testnet=True)
    net = P.P2PNetwork("127.0.0.1", 0, chain_ref=[bc], testnet=True)
    return P, net, bc, sent, Sock


def test_handshake_refuses_a_peer_on_another_chain(monkeypatch):
    P, net, bc, sent, Sock = _handshake_net(monkeypatch)
    for payload in ({"version": 3, "chain_id": "1ca3d6ff2f35test"},      # the OLD testnet
                    {"version": 3, "chain_id": "3cf075d0f6camain"},      # mainnet
                    {"version": 3, "chain_id": bc.chain_id, "params_hash": "0" * 16},    # same chain, other consensus parameters
                    {"version": 3, "chain_id": bc.chain_id},             # software that sends no parameter hash
                    {"version": 3}):                                     # software that sends no chain id
        del sent[:]
        peer = net._add_peer(Sock(), ("10.0.0.9", 1000), outbound=False, listen=None)
        net._on_version(peer, dict(payload))
        assert sent == [("reject", {"reason": "wrong chain"})], sent
        assert not peer.connected and not peer.handshaked and peer not in net.peers.values()
    del sent[:]
    peer = net._add_peer(Sock(), ("10.0.0.9", 1001), outbound=False, listen=None)
    from artcoin.network import auth
    me = auth.NodeIdentity()                       # protocol v3: a peer introduces its identity key; it is handshaked after its `auth`
    net._on_version(peer, {"version": 3, "chain_id": bc.chain_id, "params_hash": bc.params_hash, "node_id": me.node_id,
                           "nonce": "ab" * 16, "pubkey": me.pubkey})
    assert sent[0][0] == "verack" and sent[0][1]["chain_id"] == bc.chain_id and not peer.handshaked and peer.connected
    # the same rule on the answering side
    del sent[:]
    peer = net._add_peer(Sock(), ("10.0.0.9", 1002), outbound=True, listen="10.0.0.9:1002")
    net._on_verack(peer, {"height": 5, "chain_id": "other", "params_hash": bc.params_hash})
    assert sent == [("reject", {"reason": "wrong chain"})] and not peer.handshaked
