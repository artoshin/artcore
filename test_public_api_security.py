"""The REST API is reachable from the internet in the single-server setup.
 - /node/* (admin) answers only to a process on the node machine itself
 - pool state changes require the acting address's signature; everything else is a signed tx
 - a signed request cannot be replayed
 - /mine/candidate rejects garbage addresses"""
import sys, os, time, builtins
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
import cli
from artcoin.miner.miner import ArtMiner
from artcoin.network.node import _build_rest
from artcoin.core.regtest import mine_instant
from artcoin.wallet.wallet import Wallet
import artcoin.validator.standalone as S
import test_validator_lifecycle as T

REMOTE = {"REMOTE_ADDR": "203.0.113.9"}
LOCAL_ROUTES = [("get", "/node/info"), ("get", "/node/peers"), ("get", "/node/stats"), ("get", "/node/state_hash"),
                ("post", "/node/mine/start"), ("post", "/node/mine/stop"),
                ("post", "/node/peers/add"), ("post", "/node/sync"), ("post", "/node/save")]


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                        # /node/save writes ./data/...
    bc, w = T._chain_at_validator_phase()
    state = {"active": True}
    app, _ = _build_rest([bc], set(), w, ArtMiner(w.address, verbose=False), state, testnet=True)
    app.config["TESTING"] = True
    return app.test_client(), bc, w, state


def _call(client, method, path, **kw):
    return getattr(client, method)(path, json={"peer": "10.0.0.1:5001"} if method == "post" else None, **kw)


# -- /node/* : localhost only ---------------------------------------------------------

@pytest.mark.parametrize("method,path", LOCAL_ROUTES)
def test_node_admin_routes_refuse_remote_clients(api, method, path):
    client, bc, w, state = api
    r = _call(client, method, path, environ_overrides=REMOTE)
    assert r.status_code == 403, path
    assert state["active"] is True                      # /node/mine/stop did nothing


@pytest.mark.parametrize("method,path", LOCAL_ROUTES)
def test_node_admin_routes_refuse_requests_that_came_through_the_proxy(api, method, path):
    """Caddy/nginx run on the same machine, so the socket peer is 127.0.0.1 --
    but the proxy always adds X-Forwarded-For, which must disqualify the request."""
    client, bc, w, state = api
    r = _call(client, method, path, headers={"X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 403
    r = _call(client, method, path, headers={"X-Real-IP": "203.0.113.9"})
    assert r.status_code == 403
    assert state["active"] is True


@pytest.mark.parametrize("method,path", LOCAL_ROUTES)
def test_remote_client_cannot_fake_localhost_with_a_forwarded_header(api, method, path):
    client, bc, w, state = api
    r = _call(client, method, path, environ_overrides=REMOTE, headers={"X-Forwarded-For": "127.0.0.1"})
    assert r.status_code == 403
    assert state["active"] is True


@pytest.mark.parametrize("method,path", [("get", "/node/info"), ("get", "/node/peers"),
                                         ("get", "/node/stats"), ("post", "/node/peers/add"),
                                         ("post", "/node/mine/stop"), ("post", "/node/mine/start")])
def test_node_admin_routes_work_from_the_node_machine(api, method, path):
    client, bc, w, state = api
    assert _call(client, method, path).status_code == 200                  # 127.0.0.1
    assert _call(client, method, path, environ_overrides={"REMOTE_ADDR": "::1"}).status_code == 200
    assert _call(client, method, path, environ_overrides={"REMOTE_ADDR": "::ffff:127.0.0.1"}).status_code == 200


def test_public_routes_stay_public(api):
    client, bc, w, state = api
    for path in ("/stats", "/validators", "/chain", "/fee", f"/address/{w.address}",
                 "/validator/requirements", "/governance/proposals", "/pool/info"):
        assert client.get(path, environ_overrides=REMOTE).status_code == 200, path
    assert client.get(f"/mine/candidate?miner={w.address}", environ_overrides=REMOTE).status_code == 200


def test_mine_candidate_rejects_garbage_addresses(api):
    client, bc, w, state = api
    for bad in ("", "x", "ART1abc", "../../etc/passwd", "ART1" + "g" * 40, w.address + "0"):
        assert client.get(f"/mine/candidate?miner={bad}").status_code == 400, bad


# -- governance / pool: signatures + replay ----------------------------------------------

def _sig(w, fn):
    ts = int(time.time())
    return {"public_key": w.public_key_hex, "signature": w.sign(fn(ts)), "timestamp": ts}


def test_pool_reject_unsigned_requests(api):
    client, bc, w, state = api
    for path, body in [("/pool/start", {"pool_address": w.address}),
                       ("/pool/join", {"address": w.address}),
                       ("/pool/leave", {"address": w.address}),
                       ("/pool/share", {"address": w.address, "share_hash": "a"})]:
        r = client.post(path, json=body, environ_overrides=REMOTE)
        assert r.status_code == 401, path
    assert bc.mining_pool is None


def test_state_changing_routes_no_longer_exist(api):
    """NFT / validator / governance operations are signed transactions
    (POST /tx/receive), not node-local routes that only one node would apply."""
    client, bc, w, state = api
    for path in ("/governance/propose", "/governance/vote", "/governance/finalize",
                 "/nft/transfer", "/nft/merge", "/validator/register", "/validator/stake",
                 "/validator/unstake", "/validator/claim", "/validator/claim_earnings",
                 "/validator/exit", "/validator/set_commission", "/validator/set_name"):
        assert client.post(path, json={}, environ_overrides=REMOTE).status_code in (404, 405), path


def test_cannot_join_pool_as_somebody_else(api):
    client, bc, w, state = api
    mallory = Wallet("mallory")
    body = {"address": w.address}
    body.update(_sig(mallory, lambda ts: f"pool_join:{w.address}:{ts}"))
    assert client.post("/pool/join", json=body).status_code == 401


def test_a_captured_proposal_transaction_cannot_be_replayed(api):
    client, bc, w, state = api
    tx = w.propose_tx(bc, "once")
    assert client.post("/tx/receive", json=tx.to_dict()).get_json()["ok"]
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    again = client.post("/tx/receive", json=tx.to_dict()).get_json()          # captured + resent
    assert not again["ok"]
    assert len(bc.governance.proposals) == 1


def test_someone_elses_signature_cannot_vote_for_you(api):
    client, bc, w, state = api
    mallory = Wallet("mallory")
    tx = mallory.vote_tx(bc, "1", "yes")
    tx.sender = w.address                                  # claims to be the rich miner
    assert not client.post("/tx/receive", json=tx.to_dict()).get_json()["ok"]


# -- governance CLI -> signed transactions, end to end -------------------------------------

def test_cli_propose_vote_and_list(api, monkeypatch, tmp_path, capsys):
    """ `validator.py propose` builds a feature or text proposal, `vote` accepts yes / no / veto and the 16-hex prefix."""
    from artcoin.validator.registry import ValidatorInfo
    client, bc, w, state = api
    wf = str(tmp_path / "w.json"); w.save(wf)

    def fake_api(node, path, method="GET", data=None, timeout=10):
        r = client.get(path) if method == "GET" else client.post(path, json=data)
        return r.get_json() or {}
    monkeypatch.setattr(S, "api", fake_api)
    monkeypatch.setattr(builtins, "input", lambda *_: "y")

    S.cmd_propose("http://x", wf, "Switch on the shield pool", "", "feature", "shield", "activate")
    assert "✅" in capsys.readouterr().out
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    prop_id = next(iter(bc.governance.proposals))
    assert bc.governance.proposals[prop_id]["feature"] == "shield"
    bc.registry.validators[w.address] = ValidatorInfo(address=w.address, stake=10.0, nft_ids=[], nft_boost=0,
                                                      registered_at=0, ema_bond=10.0)     # bonded stake to vote with
    S.cmd_vote("http://x", wf, prop_id[:16], "veto")
    assert "✅" in capsys.readouterr().out
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    S.cmd_proposals("http://x", True)
    out = capsys.readouterr().out
    assert "Switch on the shield pool" in out and "voting" in out and "shield" in out
    assert bc.governance.proposals[prop_id]["votes"] == {w.address: "veto"}
    S.cmd_finalize("http://x", prop_id)                    # nothing to do: the chain decides
    assert "chain decides" in capsys.readouterr().out


# -- --host --------------------------------------------------------------------------------

def test_node_binds_to_localhost_by_default(monkeypatch):
    calls = []
    class FakeApp:
        def run(self, **kw): calls.append(kw)
    monkeypatch.setattr(cli, "build_node_app", lambda *a, **k: (FakeApp(), 5001))
    cli.cmd_node(5001, [], True, True)
    cli.cmd_node(5001, [], True, True, "0.0.0.0")
    assert [c["host"] for c in calls] == ["127.0.0.1", "0.0.0.0"]


# -- a non-mining server must not create/print a wallet ---------------------------------------

def test_no_mine_server_creates_no_wallet_and_prints_no_seed(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    cli.build_node_app(5099, [], True, testnet=True)           # --no-mine
    out = capsys.readouterr().out
    assert "seed phrase" not in out.lower() and not os.path.exists("testnet_data/miner_wallet.json")


def test_mining_node_still_creates_its_wallet_owner_only(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    cli.build_node_app(5098, [], False, testnet=True)
    assert "seed phrase" in capsys.readouterr().out.lower()
    assert os.stat("testnet_data/miner_wallet.json").st_mode & 0o777 == 0o600


def test_a_request_resent_in_the_other_signature_encoding_is_a_replay():
    """One signature, two valid encodings (DER and raw r||s): the replay guard keyed by the signature's bytes let the second
    one through (review of release67). It is keyed by signer + message now."""
    import time as _t
    from artcoin.network import node as N
    from artcoin.wallet.wallet import Wallet
    w = Wallet("replay-enc")
    ts = int(_t.time()) + 1
    msg = f"pool_join:{w.address}:{ts}"
    der = bytes.fromhex(w.sign(msg))
    assert der[0] == 0x30
    rl = der[3]; r = der[4:4 + rl]; sl = der[5 + rl]; s_ = der[6 + rl:6 + rl + sl]
    raw = (r.lstrip(b"\0").rjust(32, b"\0") + s_.lstrip(b"\0").rjust(32, b"\0")).hex()
    N._PROC_START = 0
    base = {"public_key": w.public_key_hex, "timestamp": ts}
    ok, e = N._verify_request_signature({**base, "signature": der.hex()}, w.address, msg)
    assert ok, e
    ok, e = N._verify_request_signature({**base, "signature": raw}, w.address, msg)
    assert not ok and "Replay" in e


def test_the_rest_mining_pool_never_starts_on_mainnet(monkeypatch):
    """/pool/share cannot verify a share's proof of work: off by default since audit #12, and now refused on mainnet even
    with ARTCOIN_UNSAFE_POOL=1 (review of release67). The Stratum pool checks every share."""
    from artcoin.core import constants as C
    from artcoin.core.blockchain import Blockchain
    from artcoin.wallet.wallet import Wallet
    monkeypatch.setattr(C, "MINING_POOL_ENABLED", True)
    ok, msg = Blockchain(testnet=False).start_mining_pool(Wallet("p").address)
    assert not ok and "Stratum" in msg
    ok, _ = Blockchain(testnet=True).start_mining_pool(Wallet("q").address)
    assert ok
