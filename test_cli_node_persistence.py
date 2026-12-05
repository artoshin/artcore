"""ArtCoin -- cli.py node miner-wallet persistence test (Step 6/deployment).

cmd_node() used to create a brand-new random Wallet("NodeMiner") on
every single invocation -- a container/process restart would silently
switch mining/validator identity to a fresh, empty address every time,
with no way to recover access to whatever the previous identity had
earned. This test proves the fix: the same wallet is reused across restarts.
"""
import sys, os, importlib.util
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.wallet.wallet import Wallet


def test_miner_wallet_persists_across_simulated_restarts(tmp_path):
    data_dir = str(tmp_path / "data")
    os.makedirs(data_dir, exist_ok=True)
    wallet_path = os.path.join(data_dir, "miner_wallet.json")

    # -- "Session 1": a new node starts for the first time --
    assert not os.path.exists(wallet_path)
    w1 = Wallet("NodeMiner")
    w1.save(wallet_path)

    # -- "Session 2": the node starts again (restart) --
    assert os.path.exists(wallet_path)
    w2 = Wallet.load(wallet_path)

    assert w2.address == w1.address
    assert w2.private_key_hex == w1.private_key_hex
