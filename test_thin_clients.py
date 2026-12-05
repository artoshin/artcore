"""Home-user tools against the central server: thin miner, wallet command and
the validator / delegator CLI (stake, unstake, rewards, claim, apy, exit ...)."""
import sys, os, builtins, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
import cli
import artcoin.miner.standalone as M
import artcoin.validator.standalone as S
from artcoin.core import constants as C
from artcoin.core.regtest import mine_instant, mine_attested
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest
from artcoin.wallet.wallet import Wallet
import test_validator_lifecycle as T


# ------------------------------------------------------------------ thin miner

class _Resp:
    def __init__(self, status, body): self.status_code, self._b = status, body
    def json(self):
        if isinstance(self._b, Exception): raise self._b
        return self._b


def test_rate_limit_reply_is_not_a_block():
    r = M._reply(_Resp(429, {"error": "Rate limit exceeded", "ok": False}))
    assert "index" not in r and r["_retry"] == 5 and "Rate" in r["msg"]
    assert M._reply(_Resp(500, ValueError("not json"))) == {}


def _loop(monkeypatch, candidates, submits):
    """Run standalone_mine until the scripted replies run out."""
    sleeps, cand, subm = [], iter(candidates), iter(submits)
    def nxt(it):
        try: return next(it)
        except StopIteration: raise KeyboardInterrupt
    monkeypatch.setattr(M, "get_stats", lambda n: {"height": 0, "difficulty": 1})
    monkeypatch.setattr(M, "get_candidate", lambda n, a: nxt(cand))
    monkeypatch.setattr(M, "mine_block_local", lambda c, d, **kw: {"block": c["index"]})
    monkeypatch.setattr(M, "submit_block", lambda n, b: nxt(subm))
    monkeypatch.setattr(M, "get_balance", lambda n, a: {"balance": 0})
    monkeypatch.setattr(M.time, "sleep", lambda s: sleeps.append(s))
    M.standalone_mine("http://x", {"address": "ART1" + "0" * 40})
    return sleeps


def test_miner_survives_rate_limit_and_does_not_count_rejected_blocks(monkeypatch, capsys):
    sleeps = _loop(monkeypatch,
        candidates=[{"error": "Rate limit exceeded", "_retry": 5},         # 429 from /mine/candidate
                    {"index": 1}, {"index": 1}],
        submits=[{"ok": False, "msg": "Timestamp: MTP requirement: 5 <= median 5"},   # rejected
                 {"ok": True, "msg": "ok"}])                                           # accepted
    out = capsys.readouterr().out
    assert sleeps[:2] == [5, 1.5]                         # waited on the 429, backed off after the rejection
    assert "Total: 1 blocks" in out and "Total: 2 blocks" not in out
    assert "KeyError" not in out and "Error: 'index'" not in out


def test_miner_backs_off_when_the_node_rate_limits_a_submission(monkeypatch):
    sleeps = _loop(monkeypatch, candidates=[{"index": 1}],
                   submits=[{"ok": False, "msg": "Rate limited by the node", "_retry": 5}])
    assert sleeps == [5]


# ------------------------------------------------------------------ wallet safety

def _main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["miner"] + list(argv))
    monkeypatch.setattr(M, "get_stats", lambda n: {"height": 0, "difficulty": 1})
    monkeypatch.setattr(M, "get_balance", lambda n, a: {"balance": 0})
    monkeypatch.setattr(M, "standalone_mine", lambda *a, **k: None)
    M.main()


def test_miner_never_overwrites_an_existing_wallet(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    _main(monkeypatch, "--new")
    first = open("miner_wallet.json").read()
    with pytest.raises(SystemExit):
        _main(monkeypatch, "--new")                         # would have silently destroyed the key
    assert open("miner_wallet.json").read() == first
    _main(monkeypatch)                                       # no flags -> reuses it
    assert open("miner_wallet.json").read() == first
    assert "Wallet loaded" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        _main(monkeypatch, "--wallet", "other.json")         # missing file, no --new
    assert not os.path.exists("other.json")
    _main(monkeypatch, "--new", "--wallet", "other.json")
    assert os.path.exists("other.json") and open("other.json").read() != first


def test_cli_wallet_is_encrypted_by_default_and_refuses_without_a_passphrase(tmp_path, capsys, monkeypatch):
    """(M6) no plaintext wallet files unless asked for with --no-encrypt."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ARTCOIN_PASSPHRASE", raising=False)
    cli.cmd_wallet("x.json")                                 # no terminal, no passphrase: nothing is written
    assert not os.path.exists("x.json") and "needs a passphrase" in capsys.readouterr().out
    monkeypatch.setenv("ARTCOIN_PASSPHRASE", "correct horse battery")
    cli.cmd_wallet("e.json")
    import json; d = json.load(open("e.json"))
    assert d["encrypted"] is True and "private_key_hex" not in d
    assert cli._load_wallet("e.json").address == d["address"]
    monkeypatch.delenv("ARTCOIN_PASSPHRASE")
    cli.cmd_wallet("p.json", encrypt=False)
    assert json.load(open("p.json"))["encrypted"] is False and "UNENCRYPTED" in capsys.readouterr().out


def test_cli_wallet_saves_private_and_never_overwrites(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ARTCOIN_PASSPHRASE", "correct horse battery")
    cli.cmd_wallet("w.json")
    out = capsys.readouterr().out
    assert os.stat("w.json").st_mode & 0o777 == 0o600
    first = open("w.json").read()
    import json
    assert json.loads(first)["encrypted"] is True and "correct horse" not in out
    cli.cmd_wallet("w.json")
    assert "not overwriting" in capsys.readouterr().out and open("w.json").read() == first
    answers = iter(["y", "w.json"]); monkeypatch.setattr(builtins, "input", lambda *_: next(answers))
    cli.cmd_wallet()                                          # interactive path also refuses
    assert open("w.json").read() == first


# ------------------------------------------------------------------ validator / delegator CLI

@pytest.fixture
def net(tmp_path, monkeypatch):
    bc, v = T._chain_at_validator_phase()
    T._register_validator(bc, v, name="Test Validator")
    staker = Wallet("staker")
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, staker.address))[0]       # staker earns ART
    app, _ = _build_rest([bc], set(), v, ArtMiner(v.address, verbose=False), {"active": False}, testnet=True)
    app.config["TESTING"] = True
    client = app.test_client()

    def api(node, path, method="GET", data=None, timeout=10):
        r = client.get(path) if method == "GET" else client.post(path, json=data)
        return r.get_json() or {}
    monkeypatch.setattr(S, "api", api)
    monkeypatch.setattr(builtins, "input", lambda *_: "y")
    fv, fs = str(tmp_path / "v.json"), str(tmp_path / "s.json")
    v.save(fv); staker.save(fs)
    return bc, v, staker, fv, fs


def _ok(capsys):
    return "✅" in capsys.readouterr().out


def test_delegator_flow_stake_earn_claim_unstake(net, capsys):
    bc, v, staker, fv, fs = net
    S.cmd_stake("n", fs, v.address, 50.0)
    assert _ok(capsys) and bc.submit_block(mine_attested(bc, v.address, v))[0] and bc.registry.staker_balances[v.address][staker.address] == 50.0

    for _ in range(115):                                       # warm-up (100 blocks) + a few rewarded blocks
        assert bc.submit_block(mine_attested(bc, v.address, v))[0]
    S.cmd_rewards("n", fs)
    out = capsys.readouterr().out
    assert "Pending staker reward" in out
    pending = float(out.split("Pending staker reward")[1].splitlines()[0].split(":")[1].split()[0])
    assert pending > 0
    S.cmd_claim("n", fs)
    assert "Submitted" in capsys.readouterr().out
    assert bc.submit_block(mine_attested(bc, v.address, v))[0]
    assert bc.registry.staker_rewards.get(staker.address, 0) == 0
    S.cmd_apy("n"); S.cmd_validators("n")
    out = capsys.readouterr().out
    assert "Test Validator" in out and "Comm" in out and "%" in out

    S.cmd_unstake("n", fs, v.address, 20.0)
    assert _ok(capsys)
    assert bc.submit_block(mine_attested(bc, v.address, v))[0]
    assert bc.registry.unbonding_queue[-1]["unlock_block"] == bc.height - 1 + C.VALIDATOR_UNBONDING   # 21 on testnet/mainnet (5 in regtest)


def test_validator_set_commission_and_exit(net, capsys):
    bc, v, staker, fv, fs = net
    S.cmd_status("n", fv)
    assert "Test Validator" in capsys.readouterr().out
    S.cmd_exit("n", fv)
    assert _ok(capsys) and bc.submit_block(mine_attested(bc, v.address, v))[0] and bc.registry.validators[v.address].exited
