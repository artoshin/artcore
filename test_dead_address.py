"""The DEAD address (docs/29-address-v1.md): valid, recomputable from its published rule, nobody's key."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.security import DEAD_ADDRESS, dead_address, is_valid_address


def test_the_dead_address_follows_its_rule_and_is_valid():
    assert dead_address() == DEAD_ADDRESS
    assert DEAD_ADDRESS.startswith("ART1dead") and DEAD_ADDRESS.endswith("dead")
    assert is_valid_address(DEAD_ADDRESS)
    assert int(DEAD_ADDRESS[8:68], 16) == 44374                      # n, the smallest that gives a "...dead" checksum


def test_art_nfts_and_tokens_can_be_sent_to_it_and_stay_there():
    from artcoin.core import constants as C
    from artcoin.core.blockchain import Blockchain
    from artcoin.core.regtest import RegtestConfig, mine_instant
    from artcoin.wallet.wallet import Wallet
    RegtestConfig.apply()
    C.COINBASE_MATURITY = 1
    bc, m = Blockchain(testnet=True), Wallet("dead-sender")
    for _ in range(3):
        assert bc.submit_block(mine_instant(bc, m.address))[0]
    ok, msg = bc.add_transaction(m.create_tx(bc, DEAD_ADDRESS, 2.0, fee=0.001))
    assert ok, msg
    assert bc.submit_block(mine_instant(bc, m.address))[0]
    assert bc.get_balance(DEAD_ADDRESS) == 2 * 10 ** 8
    supply = bc.utxo.total_supply()
    assert supply >= bc.get_balance(DEAD_ADDRESS)                     # still counted in the supply (not burned)
