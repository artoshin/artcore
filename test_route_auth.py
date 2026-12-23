"""Who may change the node's state through the REST API?  (the mainnet-checklist item "signature verification on state-changing routes")

Validator and NFT operations are NOT REST routes any more: stake / unstake / claim / commission / nft_transfer / nft_merge are signed
on-chain transactions, validated by every node. The remaining state-changing routes are pinned here, by class, and every route of the
app must be classified: a new route fails this test until somebody decides how it is protected.
"""
import os, re, sys
os.environ.setdefault("ARTCOIN_NO_RUST", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.network.node import create_node
from artcoin.wallet.wallet import Wallet

REMOTE = {"REMOTE_ADDR": "203.0.113.9"}          # not localhost

PUBLIC_READ = {"/", "/network/map", "/wallet", "/brand/<name>", "/address/<addr>", "/address/<addr>/txs", "/address/<addr>/nfts", "/address/<addr>/validator", "/attest/todo/<addr>", "/ilock/todo/<addr>", "/ilock/<txh>", "/ilock/votes/<sender>/<int:nonce>", "/block/<int:idx>", "/chain", "/fee", "/governance", "/governance/proposals", "/holders",
               "/mempool", "/mine/candidate", "/nft/<nft_id>", "/nft/license/<addr>", "/nft/merge/options/<addr>", "/nfts", "/pool/info",
               "/search", "/staker/<addr>", "/stats", "/tx/<tx_hash>", "/validator/<addr>", "/validator/requirements", "/validators", "/chainlock",
               # native assets: read-only (explorer/assets_api.py)
               "/assets", "/assets/stats", "/assets/params", "/assets/address/<addr>", "/tokens", "/token/<tid>", "/fairs", "/fair/<tid>", "/fair/<tid>/minted/<addr>", "/collections",
               "/collection/<cid>", "/collection/<cid>/items", "/collection/<cid>/minted/<addr>", "/item/<cid>/<int:n>", "/market/listings",
               "/name/<name>", "/name/resolve/<name>", "/names", "/names/primaries", "/name/primary/<addr>", "/vault/<vid>", "/vaults",
               "/market/listing/<lid>", "/market/auctions", "/market/auction/<aid>", "/market/orderbook/<tid>",
               "/market/orders", "/amm/pools", "/amm/pool/<tid>", "/amm/quote",
               "/shield/params", "/shield/pool", "/shield/notes/<int:denom>", "/shield/spent/<image>", "/shield/spent", "/spool/spent", "/spool/waiting",
               "/spool/params", "/spool/pools", "/spool/pool/<validator>", "/spool/notes/<validator>/<int:denom>", "/spool/spent/<image>"}
LOCAL_ONLY = {"/node/info", "/node/mine/start", "/node/mine/stop", "/node/p2p", "/node/peers", "/node/peers/add", "/node/save",
              "/node/state_hash", "/node/stats", "/node/sync"}
VERIFIED_POST = {"/tx/receive", "/attest", "/ilock", "/blocks/receive"}     # the body is a signed transaction / ilock / a block with proof of work
POOL_AUTH = {"/pool/join", "/pool/leave", "/pool/share", "/pool/start"}   # need the pool's own credentials


@pytest.fixture
def node():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True); w = Wallet("route-auth")
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    out = create_node([bc], set(), w, None, {"active": False}, testnet=True, port=0)
    app = out[0] if isinstance(out, tuple) else out
    return app, bc, w


def _fill(rule):
    return re.sub(r"<(?:int:)?[^>]+>", "1" if "<int:" in rule else "x", rule)


def test_every_route_is_classified(node):
    app, *_ = node
    rules = {r.rule for r in app.url_map.iter_rules() if r.endpoint != "static"}
    known = PUBLIC_READ | LOCAL_ONLY | VERIFIED_POST | POOL_AUTH
    assert rules == known, f"unclassified: {sorted(rules - known)}  gone: {sorted(known - rules)}"


def test_local_only_routes_refuse_remote_callers(node):
    app, *_ = node
    c = app.test_client()
    for rule in app.url_map.iter_rules():
        if rule.rule in LOCAL_ONLY:
            for m in rule.methods - {"HEAD", "OPTIONS"}:
                r = c.open(_fill(rule.rule), method=m, environ_base=REMOTE, json={} if m == "POST" else None)
                assert r.status_code == 403, (rule.rule, m, r.status_code)


def test_pool_routes_need_credentials(node):
    app, *_ = node
    c = app.test_client()
    for rule in POOL_AUTH:
        assert c.post(rule, json={}, environ_base=REMOTE).status_code == 401, rule


def test_state_changing_posts_accept_nothing_unsigned(node):
    app, bc, w = node
    c = app.test_client()
    for rule in VERIFIED_POST:
        assert c.post(rule, json={}, environ_base=REMOTE).status_code == 400, rule
    height, pending = bc.height, len(bc.pending_tx)

    tx = w.create_tx(bc, Wallet("payee").address, 1).to_dict()      # 1 ART
    for name, mutate in {
        "no signature": lambda d: d.update(signature=""),
        "tampered amount": lambda d: d.update(amount=d["amount"] + 1),
        "someone else's key": lambda d: d.update(public_key=Wallet("thief").public_key_hex),
        "forged sender": lambda d: d.update(sender=Wallet("victim").address),
    }.items():
        d = dict(tx); mutate(d)
        r = c.post("/tx/receive", json=d, environ_base=REMOTE)
        assert r.get_json().get("ok") is False, (name, r.status_code, r.get_json())          # refused (the REST layer answers ok:false)
    assert (bc.height, len(bc.pending_tx)) == (height, pending)               # nothing got in

    ok = c.post("/tx/receive", json=tx, environ_base=REMOTE)                    # the genuine one does
    assert ok.status_code == 200 and ok.get_json().get("ok"), ok.get_json()
    assert len(bc.pending_tx) == pending + 1

    # an attestation from an address that is not an active validator is refused too
    att = Wallet("not-a-validator").create_attestation(bc.chain_id, bc.height, bc.last_block.hash).to_dict()
    r = c.post("/attest", json=att, environ_base=REMOTE)
    assert r.get_json().get("ok") is False, (r.status_code, r.get_json())


def test_local_only_routes_need_the_admin_token_too(node, monkeypatch, tmp_path):
    """Loopback alone is not enough: nginx in its default setup forwards internet requests with Host 127.0.0.1 and no
    X-Forwarded-For, so they looked local (review of release67). The token is the operator's (admin.token, 0600)."""
    app, *_ = node
    c = app.test_client()
    c.environ_base.pop("HTTP_X_ADMIN_TOKEN", None)
    LOCAL = {"REMOTE_ADDR": "127.0.0.1"}
    for path in ("/node/info", "/node/peers", "/node/stats"):
        assert c.get(path, environ_base=LOCAL).status_code == 403
        assert c.get(path, environ_base=LOCAL, headers={"X-Admin-Token": "wrong"}).status_code == 403
        assert c.get(path, environ_base=LOCAL,
                     headers={"X-Admin-Token": app.config["ADMIN_TOKEN"]}).status_code == 200
    # a node with a database keeps its token in the data folder, readable by its owner only
    import stat
    from artcoin.network.node import admin_token_for
    monkeypatch.delenv("ARTCOIN_ADMIN_TOKEN", raising=False)
    bc = Blockchain(testnet=True, db_path=str(tmp_path / "chain.db"))
    tok, path = admin_token_for(bc)
    assert path == str(tmp_path / "admin.token") and len(tok) == 64
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert admin_token_for(bc) == (tok, path)                       # stable across restarts
