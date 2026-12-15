"""Explorer address page: the NFT gallery a page at a time (/address/<a>/nfts) and the staking section
(/address/<a>/validator)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.regtest import do_action, mine_instant
from artcoin.core.nft import RARITY_ORDER
from artcoin.explorer.server import create_explorer
from artcoin.wallet.wallet import Wallet
from test_validator_lifecycle import _chain_at_validator_phase, _register_validator


def test_validator_section_nft_gallery_and_stakes():
    bc, w = _chain_at_validator_phase()
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    _register_validator(bc, w, "Mythic", 50)
    d = Wallet("delegator")
    assert do_action(bc, w.address, w.create_tx(bc, d.address, 40))[0]
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    ok, msg = do_action(bc, d.address, d.stake_tx(bc, w.address, 15))
    assert ok, msg
    c = create_explorer([bc]).test_client()

    v = c.get(f"/address/{w.address}/validator").get_json()["validator"]
    assert v["address"] == w.address and v["delegator_count"] == 1 and v["delegators"][0]["staker"] == d.address
    assert v["delegated_stake"] == 15 and len(v["locked_nfts"]) == len(v["nft_ids"]) > 0
    assert v["active_from"] == v["registered_at"] + 100 and v["epoch"]["threshold_pct"] == 80
    s = c.get(f"/address/{d.address}/validator").get_json()
    assert s["validator"] is None and s["stakes"] == [{"validator": w.address, "name": v["name"], "amount": 15,
                                                         "active": s["stakes"][0]["active"]}]

    g = c.get(f"/address/{w.address}/nfts?limit=5").get_json()
    assert g["all"] == len(bc.get_nfts(w.address)) == g["total"] and sum(g["counts"].values()) == g["all"]
    assert g["locked"] == len(v["nft_ids"]) and len(g["nfts"]) == min(5, g["all"]) and "grid" in g["nfts"][0]
    ranks = [RARITY_ORDER.index(n["rarity"]) for n in g["nfts"]]
    assert ranks == sorted(ranks, reverse=True)                                  # rarest first
    lk = c.get(f"/address/{w.address}/nfts?rarity=locked&limit=96").get_json()
    assert lk["total"] == g["locked"] and all(n["staked_to"] for n in lk["nfts"])
    common = c.get(f"/address/{w.address}/nfts?rarity=Common&offset=2&limit=3").get_json()
    assert common["total"] == g["counts"]["Common"] and all(n["rarity"] == "Common" for n in common["nfts"])
    assert c.get(f"/address/{w.address}/nfts?rarity=Gold").status_code == 400
