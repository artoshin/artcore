"""A validator that stakes more on itself: /address must not show that stake as "unbonding".

Testnet finding: Mythic staked 40,000 ART on itself; the wallet extension showed "Unbonding 40,000" because its own extra
stake is kept with the delegations (staker == validator) while the extension subtracted only the registration stake."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.regtest import do_action, mine_instant
from artcoin.core.units import art_to_artoshi
from test_validator_lifecycle import _chain_at_validator_phase, _register_validator


def test_self_stake_is_not_unbonding():
    bc, w = _chain_at_validator_phase()
    for _ in range(4):
        assert bc.submit_block(mine_instant(bc, w.address))[0]
    _register_validator(bc, w, "Mythic", 50)
    ok, msg = do_action(bc, w.address, w.stake_tx(bc, w.address, 25))
    assert ok, msg
    from artcoin.explorer.server import create_explorer
    app = create_explorer([bc])
    b = app.test_client().get(f"/address/{w.address}").get_json()["breakdown"]
    assert b["unbonding"] == 0
    stakes = bc.registry.staker_balances.get(w.address, {}).get(w.address, 0)
    # what the extension now computes: registration stake + stake on itself == everything locked
    assert b["registered_validator_stake"] + art_to_artoshi(stakes) == b["locked"]
    ok, msg = do_action(bc, w.address, w.unstake_tx(bc, w.address, 5))
    assert ok, msg
    b = app.test_client().get(f"/address/{w.address}").get_json()["breakdown"]
    assert b["unbonding"] == art_to_artoshi(5)
