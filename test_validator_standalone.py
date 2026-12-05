"""ArtCoin -- validator/standalone.py compatibility tests (Step 6).

this tool called /stake, /unstake, /claim_rewards (with a wrong
payload key) which never existed as REST endpoints, and displayed
block_reward as if it were still ART-float (now int artoshi) -- and used a
locally-hardcoded STAKER_CUT (0.30) that didn't match the real 80/20 split
in core/apy.py, producing APY estimates less than half of the real payout.
"""
import sys, os, importlib.util
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.core.nft import ArtNFT
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest
from artcoin.core.regtest import do_action
import test_validator_lifecycle as T


def _load_standalone():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "artcoin", "validator", "standalone.py")
    spec = importlib.util.spec_from_file_location("standalone_validator", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _ResponseAdapter:
    def __init__(self, resp): self._resp = resp
    def json(self): return self._resp.get_json()


class _FlaskAsRequests:
    def __init__(self, client): self.client = client
    def get(self, url, timeout=None):
        path = url.split("://")[-1].split("/", 1)[-1]
        return _ResponseAdapter(self.client.get("/" + path))
    def post(self, url, json=None, timeout=None):
        path = url.split("://")[-1].split("/", 1)[-1]
        return _ResponseAdapter(self.client.post("/" + path, json=json))


def _rest_client():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    server_w = Wallet("server")
    m = ArtMiner(server_w.address, verbose=False)
    app, _ = _build_rest([bc], set(), server_w, m, {"active": False}, testnet=True)
    app.config["TESTING"] = True
    return app.test_client(), bc


def test_staker_cut_matches_core_apy():
    from artcoin.core.apy import STAKER_CUT as real_cut
    standalone = _load_standalone()
    assert standalone.STAKER_CUT == real_cut


def test_state_changes_are_signed_transactions_not_routes():
    """Regression: the old hub-style /validator/stake|unstake|claim routes changed
    state on ONE node only (network split). Every change is a signed tx now."""
    standalone = _load_standalone()
    import inspect
    src = inspect.getsource(standalone)
    assert '"/tx/receive"' in src
    for old in ('"/validator/stake"', '"/validator/unstake"', '"/validator/claim"',
                '"/validator/register"', '"/validator/exit"', '"/governance/propose"'):
        assert old not in src, old





def test_cmd_stake_and_claim_end_to_end():
    client, bc = _rest_client()
    standalone = _load_standalone()
    standalone.hr = _FlaskAsRequests(client)

    validator_w = Wallet("val")
    for _ in range(6):
        bc.submit_block(mine_instant(bc, validator_w.address))
    T._register_validator(bc, validator_w)

    staker_w = Wallet("staker")
    assert bc.add_transaction(validator_w.create_tx(bc, staker_w.address, 30.0, fee=0.001))[0]
    other_miner = Wallet("other")
    bc.submit_block(mine_instant(bc, other_miner.address))

    sw = {"address": staker_w.address, "public_key_hex": staker_w.public_key_hex,
          "private_key_hex": staker_w.private_key_hex}
    ok, msg = standalone.submit_action("http://node", sw, "stake", memo=standalone._j(
        {"validator": validator_w.address, "amount": 20 * standalone.ARTOSHI}))
    assert ok, msg
    bc.submit_block(mine_instant(bc, other_miner.address))
    assert bc.registry.staker_balances[validator_w.address][staker_w.address] == 20.0

    ok, msg = standalone.submit_action("http://node", sw, "unstake", memo=standalone._j(
        {"validator": validator_w.address, "amount": 5 * standalone.ARTOSHI}))
    assert ok, msg
    bc.submit_block(mine_instant(bc, other_miner.address))
    assert bc.registry.staker_balances[validator_w.address][staker_w.address] == 15.0

    # nothing earned yet: the node refuses the claim with a clear reason
    ok, msg = standalone.submit_action("http://node", sw, "claim")
    assert not ok and "nothing" in msg.lower()


def test_address_endpoint_includes_pending_rewards_and_validator():
    client, bc = _rest_client()
    w = Wallet("x")
    r = client.get(f"/address/{w.address}")
    data = r.get_json()
    assert "pending_rewards" in data
    assert "validator" in data


# -- Full CLI command coverage (Step 6, item 2: standalone CLI testing) --------

def _setup_validator_env():
    """An environment ready with a wallet file and a node, at validator phase."""
    client, bc = _rest_client()
    standalone = _load_standalone()
    standalone.hr = _FlaskAsRequests(client)
    w = Wallet("cliuser")
    for _ in range(6):
        bc.submit_block(mine_instant(bc, w.address))
    return standalone, client, bc, w


def _save_plain_wallet(w, path):
    """standalone.py's load_wallet() uses a plain json.load, so
    Wallet.save()'s unencrypted format fits directly."""
    w.save(str(path))


def test_cmd_status_end_to_end(tmp_path, capsys):
    standalone, client, bc, w = _setup_validator_env()
    wallet_path = tmp_path / "w.json"
    _save_plain_wallet(w, wallet_path)

    standalone.cmd_status("http://node", str(wallet_path))
    out = capsys.readouterr().out
    assert w.address[:16] in out or "Wallet" in out
    assert "ART" in out


def test_cmd_status_missing_wallet_flag(capsys):
    standalone = _load_standalone()
    standalone.cmd_status("http://node", None)
    out = capsys.readouterr().out
    assert "--wallet" in out


def test_cmd_register_insufficient_nft(tmp_path, capsys):
    standalone, client, bc, w = _setup_validator_env()
    wallet_path = tmp_path / "w.json"
    _save_plain_wallet(w, wallet_path)
    standalone.cmd_register("http://node", str(wallet_path))
    out = capsys.readouterr().out
    assert "Insufficient" in out


def test_cmd_register_confirms_and_registers(tmp_path, capsys, monkeypatch):
    standalone, client, bc, w = _setup_validator_env()
    T.inject_nfts(bc, w, 20, tag="r")
    wallet_path = tmp_path / "w.json"
    _save_plain_wallet(w, wallet_path)

    monkeypatch.setattr("builtins.input", lambda *_: "y")
    standalone.cmd_register("http://node", str(wallet_path))
    out = capsys.readouterr().out
    assert "✅" in out
    assert bc.registry.get_info(w.address) is None          # only in the mempool so far
    assert bc.submit_block(mine_instant(bc, w.address))[0]  # the block confirms it
    v = bc.registry.get_info(w.address)
    assert v is not None and len(v.nft_ids) == 10


def test_cmd_register_declined_by_user(tmp_path, capsys, monkeypatch):
    standalone, client, bc, w = _setup_validator_env()
    T.inject_nfts(bc, w, 20, tag="d")
    wallet_path = tmp_path / "w.json"
    _save_plain_wallet(w, wallet_path)

    monkeypatch.setattr("builtins.input", lambda *_: "n")
    standalone.cmd_register("http://node", str(wallet_path))
    out = capsys.readouterr().out
    assert "Cancelled" in out
    assert bc.pending_tx == [] and bc.registry.get_info(w.address) is None


def test_cmd_stake_shows_real_total_staked_not_zero(tmp_path, capsys, monkeypatch):
    """regression: /validator/<addr> used to not provide a
    total_staked field at all, so the APY calculation always compared
    against 0."""
    standalone, client, bc, w = _setup_validator_env()
    T._register_validator(bc, w)

    staker_w = Wallet("staker")
    wallet_path = tmp_path / "staker.json"
    _save_plain_wallet(staker_w, wallet_path)
    tx = w.create_tx(bc, staker_w.address, 50.0, fee=0.001)
    bc.add_transaction(tx)
    other = Wallet("other")
    bc.submit_block(mine_instant(bc, other.address))

    monkeypatch.setattr("builtins.input", lambda *_: "n")   # only checks the preview
    standalone.cmd_stake("http://node", str(wallet_path), w.address, 10.0)
    out = capsys.readouterr().out
    assert "Total stake: 0.00 ART" not in out   # must show the real amount, not 0


def test_cmd_unstake_end_to_end(tmp_path, capsys):
    standalone, client, bc, w = _setup_validator_env()
    T._register_validator(bc, w)
    assert do_action(bc, w.address, w.stake_tx(bc, w.address, 5.0))[0]

    wallet_path = tmp_path / "w.json"
    _save_plain_wallet(w, wallet_path)
    standalone.cmd_unstake("http://node", str(wallet_path), w.address, 2.0)
    out = capsys.readouterr().out
    assert "✅" in out
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    assert bc.registry.staker_balances[w.address][w.address] == 3.0


def test_cmd_rewards_and_claim_no_crash(tmp_path, capsys):
    standalone, client, bc, w = _setup_validator_env()
    wallet_path = tmp_path / "w.json"
    _save_plain_wallet(w, wallet_path)
    standalone.cmd_rewards("http://node", str(wallet_path))
    standalone.cmd_claim("http://node", str(wallet_path))
    out = capsys.readouterr().out
    assert "ART" in out


def test_cmd_apy_no_crash(capsys):
    standalone, client, bc, w = _setup_validator_env()
    standalone.cmd_apy("http://node")
    out = capsys.readouterr().out
    assert "APY" in out


def test_cmd_validators_shows_exited_validators_too(tmp_path, capsys):
    """regression: /validators used to return ONLY active
    validators, so an exited validator NEVER appeared in the list at all."""
    standalone, client, bc, w = _setup_validator_env()
    T._register_validator(bc, w)
    assert do_action(bc, w.address, w.validator_exit_tx(bc))[0]

    standalone.cmd_validators("http://node")
    out = capsys.readouterr().out
    assert w.address[:16] in out
    assert "Inactive" in out or "Unbonding" in out


def test_main_dispatch_status(tmp_path, capsys, monkeypatch):
    standalone, client, bc, w = _setup_validator_env()
    wallet_path = tmp_path / "w.json"
    _save_plain_wallet(w, wallet_path)
    monkeypatch.setattr(sys, "argv",
        ["standalone.py", "status", "--wallet", str(wallet_path), "--node", "http://node"])
    standalone.main()
    out = capsys.readouterr().out
    assert "ART" in out
