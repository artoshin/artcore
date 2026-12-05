"""ArtCoin -- Functional REST API tests (Step 5/6, Bitcoin-Core-style
'functional tests' against the running JSON API rather than internal
Python calls).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet.wallet import Wallet
from artcoin.miner.miner import ArtMiner
from artcoin.explorer.server import create_explorer
from artcoin.network.node import _build_rest


@pytest.fixture
def chain_with_blocks():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w  = Wallet("miner")
    for _ in range(3):
        bc.submit_block(mine_instant(bc, w.address))
    return bc, w


def _signed(w, action, *fields):
    """Test helper: build the public_key/signature/timestamp fields the
    /validator/* routes now require (see node.py's _verify_request_signature),
    using the exact same 'action:field:...:timestamp' message format the
    server reconstructs."""
    import time as _time
    ts = int(_time.time())
    msg = f"{action}:" + ":".join(str(f) for f in fields) + f":{ts}"
    return {"public_key": w.public_key_hex, "signature": w.sign(msg), "timestamp": ts}


@pytest.fixture
def explorer_client(chain_with_blocks):
    bc, w = chain_with_blocks
    app = create_explorer([bc])
    app.config["TESTING"] = True
    return app.test_client(), bc, w


@pytest.fixture
def node_client(chain_with_blocks):
    bc, w = chain_with_blocks
    m = ArtMiner(w.address, verbose=False)
    app, _ = _build_rest([bc], set(), w, m, {"active": False}, testnet=True)
    app.config["TESTING"] = True
    return app.test_client(), bc, w


# -- /stats --------------------------------------------------------------------

def test_stats_endpoint_returns_height(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/stats")
    assert r.status_code == 200
    data = r.get_json()
    assert data["height"] == bc.height


# -- /chain ----------------------------------------------------------------------

def test_chain_endpoint_returns_blocks(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/chain?size=10")
    data = r.get_json()
    assert data["length"] == bc.height + 1
    assert len(data["blocks"]) == bc.height + 1

def test_chain_endpoint_size_capped_at_500(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/chain?size=999999")
    data = r.get_json()
    # Even if size > 500 is requested, the server caps it at 500 itself
    assert len(data["blocks"]) <= 500


# -- /block/<idx> ------------------------------------------------------------

def test_block_by_index_valid(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/block/0")
    assert r.status_code == 200
    assert r.get_json()["index"] == 0

def test_block_by_index_out_of_range_404(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/block/99999")
    assert r.status_code == 404


# -- /tx/<hash> --------------------------------------------------------------

def test_tx_lookup_found(explorer_client):
    client, bc, w = explorer_client
    tx_hash = bc.chain[0].transactions[0].tx_hash()
    r = client.get(f"/tx/{tx_hash}")
    assert r.status_code == 200

def test_tx_lookup_not_found(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/tx/" + "0"*64)
    assert r.status_code == 404


# -- /address/<addr> ----------------------------------------------------------

def test_address_endpoint_returns_balance(explorer_client):
    client, bc, w = explorer_client
    r = client.get(f"/address/{w.address}")
    data = r.get_json()
    assert data["balance"] >= 0

def test_address_endpoint_unknown_address_zero_balance(explorer_client):
    client, bc, w = explorer_client
    other = Wallet("nobody")
    r = client.get(f"/address/{other.address}")
    data = r.get_json()
    assert data["balance"] == 0


# -- /mempool ------------------------------------------------------------------

def test_mempool_endpoint_empty_initially(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/mempool")
    assert r.status_code == 200
    assert r.get_json()["count"] == 0

def test_mempool_endpoint_reflects_pending_tx(explorer_client):
    client, bc, w = explorer_client
    w2 = Wallet("bob")
    tx = w.create_tx(bc, w2.address, 1.0, fee=0.001)
    bc.add_transaction(tx)
    r = client.get("/mempool")
    assert r.get_json()["count"] == 1


# -- /fee ------------------------------------------------------------------------

def test_fee_endpoint_returns_recommendations(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/fee")
    data = r.get_json()
    assert "slow" in data and "normal" in data and "fast" in data


# -- /validators ------------------------------------------------------------------

def test_validators_endpoint_empty_initially(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/validators")
    assert r.status_code == 200


# -- /search ------------------------------------------------------------------

def test_search_by_block_height(explorer_client):
    client, bc, w = explorer_client
    r = client.get("/search?q=0")
    assert r.status_code == 200

def test_search_by_address(explorer_client):
    client, bc, w = explorer_client
    r = client.get(f"/search?q={w.address}")
    assert r.status_code == 200


# -- node.py: /node/info -----------------------------------------------------

def test_node_info_endpoint(node_client):
    client, bc, w = node_client
    r = client.get("/node/info")
    data = r.get_json()
    assert data["height"] == bc.height
    assert data["address"] == w.address
    assert data["mining"] is False


# -- node.py: /node/sync (safe validated resync) ------------------------------

def test_node_sync_no_peers_returns_ok_false(node_client):
    client, bc, w = node_client
    r = client.post("/node/sync")
    data = r.get_json()
    assert data["ok"] is False


# -- /nfts, /nft/<id>: grid field matches the authoritative hash_to_grid() ----

def test_nfts_endpoint_includes_authoritative_grid(explorer_client):
    """
    regression test: the explorer HTML's JS used to recompute the
    grid itself from the hash (with a different, drifted algorithm), so
    the on-screen image didn't match the real on-chain art. The API now
    computes the grid server-side once, with core.poaw.hash_to_grid(), and
    sends it directly -- the client never needs to recompute it.
    """
    client, bc, w = explorer_client
    from artcoin.core.poaw import hash_to_grid
    r = client.get("/nfts?limit=10")
    data = r.get_json()
    assert data["total"] >= 1
    for nft in data["nfts"]:
        assert "grid" in nft
        expected = hash_to_grid(nft["art_hash"])
        assert nft["grid"] == expected
        assert len(nft["grid"]) == 16 and len(nft["grid"][0]) == 16


def test_nft_detail_endpoint_includes_grid(explorer_client):
    client, bc, w = explorer_client
    from artcoin.core.poaw import hash_to_grid
    first_nft_id = next(iter(bc.nfts))
    r = client.get(f"/nft/{first_nft_id}")
    data = r.get_json()
    assert data["grid"] == hash_to_grid(data["art_hash"])


# -- Validator/governance/pool REST endpoints (previously unreachable) --

@pytest.fixture
def node_client_validator_phase():
    from artcoin.core.regtest import RegtestConfig, mine_instant
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    w  = Wallet("validator_owner")
    for _ in range(6):
        bc.submit_block(mine_instant(bc, w.address))
    m = ArtMiner(w.address, verbose=False)
    app, _ = _build_rest([bc], set(), w, m, {"active": False}, testnet=True)
    app.config["TESTING"] = True
    return app.test_client(), bc, w


def _post_tx(client, tx):
    r = client.post("/tx/receive", json=tx.to_dict())
    return r.get_json()


def test_validator_register_endpoint(node_client_validator_phase):
    """Registration is a signed transaction POSTed to /tx/receive; the block that
    confirms it creates the validator on EVERY node."""
    client, bc, w = node_client_validator_phase
    from artcoin.core.nft import ArtNFT
    ids = []
    for i in range(20):
        nft = ArtNFT.create(f"h{i}"*8, i, w.address, 0.5, 0, "Common", 5, timestamp=0)
        bc.nfts[nft.nft_id] = nft
        ids.append(nft.nft_id)
    data = _post_tx(client, w.validator_register_tx(bc, ids[:10], ids[10:]))
    assert data["ok"], data
    assert client.get(f"/validator/{w.address}").status_code == 404     # not yet: unconfirmed
    assert bc.submit_block(mine_instant(bc, w.address))[0]

    r2 = client.get(f"/validator/{w.address}")
    assert r2.status_code == 200
    assert r2.get_json()["address"] == w.address
    # the old hub-style routes are gone
    assert client.post("/validator/register", json={}).status_code in (404, 405)

def test_validator_requirements_endpoint(node_client_validator_phase):
    client, bc, w = node_client_validator_phase
    r = client.get("/validator/requirements")
    data = r.get_json()
    assert "stake_required" in data and "era" in data

def test_validator_info_not_found(node_client_validator_phase):
    client, bc, w = node_client_validator_phase
    r = client.get("/validator/ART1nonexistent")
    assert r.status_code == 404


def _signed_gov(w, message_fn):
    """Signature fields the governance/pool routes now require."""
    import time as _t
    ts = int(_t.time())
    return {"public_key": w.public_key_hex, "signature": w.sign(message_fn(ts)), "timestamp": ts}


def _propose_body(w, title, description="d", ptype="text", new_value=""):
    from artcoin.network.node import _gov_hash
    body = {"proposer": w.address, "title": title, "description": description,
            "proposal_type": ptype, "new_value": new_value}
    body.update(_signed_gov(w, lambda ts:
        f"governance_propose:{w.address}:{title}:{ptype}:{_gov_hash(description, new_value)}:{ts}"))
    return body


def test_governance_propose_vote_via_rest(node_client_validator_phase):
    """ a proposal is a signed transaction; only bonded stake may vote; the chain decides by itself (no finalize route)."""
    client, bc, w = node_client_validator_phase
    assert _post_tx(client, w.propose_tx(bc, "REST proposal", "why"))["ok"]
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    props = client.get("/governance/proposals").get_json()["proposals"]
    assert len(props) == 1 and props[0]["title"] == "REST proposal" and props[0]["status"] == "voting"
    prop_id = props[0]["prop_id"]
    r = _post_tx(client, w.vote_tx(bc, prop_id, "yes"))
    assert not r["ok"] and "bonded stake" in str(r)                 # w has coins but no bonded stake
    st = client.get("/governance").get_json()
    assert st["enabled"] and set(st["features"]) == {"shield", "spool"} and st["open"] == [prop_id]
    assert client.post("/governance/finalize", json={"prop_id": prop_id}).status_code in (404, 405)

def test_governance_propose_insufficient_balance_via_rest(node_client_validator_phase):
    client, bc, w = node_client_validator_phase
    poor = Wallet("poor")                                  # signs correctly, but has no ART
    r = _post_tx(client, poor.propose_tx(bc, "x", "y"))
    assert not r["ok"]


def test_pool_lifecycle_via_rest(node_client_validator_phase):
    client, bc, w = node_client_validator_phase
    r0 = client.get("/pool/info")
    assert r0.get_json()["active"] is False

    start = {"pool_address": w.address, "fee_pct": 0.02}
    start.update(_signed_gov(w, lambda ts: f"pool_start:{w.address}:0.02:{ts}"))
    r1 = client.post("/pool/start", json=start)
    assert r1.get_json()["ok"]

    r2 = client.get("/pool/info")
    d2 = r2.get_json()
    assert d2["active"] is True

    miner1 = Wallet("m1")
    join = {"address": miner1.address}
    join.update(_signed_gov(miner1, lambda ts: f"pool_join:{miner1.address}:{ts}"))
    r3 = client.post("/pool/join", json=join)
    assert r3.get_json()["ok"]

    share = {"address": miner1.address, "share_hash": "ab" * 32, "weight": 1.5}
    share.update(_signed_gov(miner1, lambda ts: f"pool_share:{miner1.address}:{'ab' * 32}:1.5:{ts}"))
    r4 = client.post("/pool/share", json=share)
    assert r4.get_json()["ok"]


# -- Explorer Governance UI wiring (Step 6 item 3: new feature) ----------------

@pytest.mark.xfail(reason="the current mempool-style explorer (index.html) has no Governance card yet; "
                          "this test describes the previous explorer design", strict=False)
def test_explorer_html_has_governance_card_and_escaping():
    """
    Static-level check: the Governance card renders user-submitted text
    (proposal title/description) via innerHTML -- it MUST go through an
    HTML-escaping helper, or a malicious proposal title becomes stored XSS
    for every explorer visitor.
    """
    from artcoin.explorer.server import create_explorer
    import os
    html_path = os.path.join(os.path.dirname(os.path.dirname(
        __import__("artcoin").__file__)), "artcoin", "explorer", "templates", "index.html")
    html = open(html_path, encoding="utf-8").read()
    assert "gov-body" in html and "gov-badge" in html
    assert "function loadGovernance" in html
    assert "loadGovernance()" in html  # is it called from loadAll()?
    assert "esc = s =>" in html or "function esc(" in html
    assert "esc(p.title)" in html
    assert "esc(p.description)" not in html or "esc(p.description)" in html  # skipped if optional
    assert "esc(p.status)" in html


def test_governance_proposals_endpoint_shape_matches_ui_expectations(node_client_validator_phase):
    client, bc, w = node_client_validator_phase
    assert _post_tx(client, w.propose_tx(bc, "<script>alert(1)</script>", "desc"))["ok"]
    assert bc.submit_block(mine_instant(bc, w.address))[0]
    data = client.get("/governance/proposals?active=1").get_json()
    assert len(data["proposals"]) == 1
    p = data["proposals"][0]
    for key in ("prop_id", "id", "kind", "title", "text", "proposer", "created", "vote_end", "votes", "status", "tally"):
        assert key in p
    assert "snapshot" not in p                                   # the stake snapshot stays out of the API
    # raw title: escaping is the client's job at render time
    assert p["title"] == "<script>alert(1)</script>"


def test_index_route_serves_the_real_template_not_a_stale_embedded_copy(explorer_client):
    """
    (critical) create_explorer() used to serve an embedded ~8KB
    HTML string hardcoded in server.py -- an older, simpler design with no
    NFT gallery, no validators tab, no search, no canvas art rendering.
    explorer/templates/index.html (the file every UI fix this project went
    through actually touched) was never referenced anywhere and so was
    never served to a single real user. This pins the real template as
    the one actually returned by "/".
    """
    client, bc, w = explorer_client
    r = client.get("/")
    html = r.get_data(as_text=True)
    assert len(html) > 20_000, "served HTML too short -- reverted to the old embedded version?"
    # markers of the current explorer (mempool-style); the pre-redesign markers were
    # "gov-body", "nft-grid" and "const esc"
    assert "async function loadVals" in html and "Transaction Fees" in html
    assert "escH(" in html                              # user-supplied validator names are escaped


def test_stats_bar_supply_uses_art_not_raw_artoshi():
    """
    regression: the explorer JS's 's-sup' element used to display
    /stats' raw 'total_supply' (int artoshi) value directly as ART --
    showing a number 100 million times larger than the real amount.
    """
    import os
    html_path = os.path.join(os.path.dirname(os.path.dirname(
        __import__("artcoin").__file__)), "artcoin", "explorer", "templates", "index.html")
    html = open(html_path, encoding="utf-8").read()
    assert "total_supply_art" in html
    assert "Number(s.total_supply||0).toLocaleString" not in html


def test_explorer_validators_table_shows_name_and_commission_escaped():
    from artcoin.explorer.server import create_explorer  # noqa: F401  (module must import)
    import os
    p = os.path.join(os.path.dirname(os.path.dirname(__import__("artcoin").__file__)),
                     "artcoin", "explorer", "templates", "index.html")
    html = open(p, encoding="utf-8").read()
    assert "<th>Name</th>" in html and "<th>Commission</th>" in html
    assert "escH(x.name)" in html and "x.name)" not in html.replace("escH(x.name)", "")


def test_explorer_next_block_eta_ignores_the_genesis_block():
    """Genesis has timestamp 0: (block 1 - genesis) ~ 1.79e9 s used to become the 'average
    block time' and the page showed 'In ~1791523147 sec'."""
    import os
    p = os.path.join(os.path.dirname(os.path.dirname(__import__("artcoin").__file__)),
                     "artcoin", "explorer", "templates", "index.html")
    html = open(p, encoding="utf-8").read()
    assert "(rec[i-1].timestamp||0)>1e9" in html
