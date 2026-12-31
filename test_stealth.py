"""Stealth addresses: derive, scan, spend (wallet-side feature, ordinary transfers on chain)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.core.blockchain import Blockchain
from artcoin.core.regtest import RegtestConfig, mine_instant
from artcoin.wallet import stealth
from artcoin.wallet.wallet import Wallet


def test_meta_address_roundtrip_and_checksum():
    keys = stealth.StealthKeys.from_wallet(Wallet("bob"))
    meta = keys.meta_address()
    a, b = stealth.parse_meta_address(meta)
    assert a.format() == keys.scan_pub.format() and b.format() == keys.spend_pub.format()
    bad = meta[:-1] + ("0" if meta[-1] != "0" else "1")
    try:
        stealth.parse_meta_address(bad)
        assert False
    except ValueError:
        pass


def test_each_payment_gets_a_new_address_and_only_receiver_finds_it():
    bob, eve = Wallet("bob"), Wallet("eve")
    kb, ke = stealth.StealthKeys.from_wallet(bob), stealth.StealthKeys.from_wallet(eve)
    pays = [stealth.derive_payment(kb.meta_address()) for _ in range(5)]
    assert len({p["address"] for p in pays}) == 5 and bob.address not in {p["address"] for p in pays}
    txs = [{"recipient": p["address"], "memo": p["memo"], "tx_type": "transfer"} for p in pays]
    txs.append({"recipient": bob.address, "memo": "hello", "tx_type": "transfer"})
    assert len(stealth.scan(kb, txs)) == 5
    assert stealth.scan(ke, txs) == []


def test_found_payment_is_spendable_on_chain():
    RegtestConfig.apply()
    bc = Blockchain(testnet=True)
    miner, bob, carol = Wallet("miner"), Wallet("bob"), Wallet("carol")
    for _ in range(60):
        assert bc.submit_block(mine_instant(bc, miner.address))[0]
    keys = stealth.StealthKeys.from_wallet(bob)
    pay = stealth.derive_payment(keys.meta_address())
    tx = miner.create_tx(bc, pay["address"], 5.0, fee=0.001, memo=pay["memo"])
    assert bc.add_transaction(tx)[0]
    assert bc.submit_block(mine_instant(bc, miner.address))[0]
    blk = bc.chain[-1].to_dict()
    hits = stealth.scan(keys, blk["transactions"])
    assert len(hits) == 1
    spender = Wallet.from_private_key("stealth", hits[0]["private_key_hex"])
    assert spender.address == pay["address"]
    out = spender.create_tx(bc, carol.address, 1.0, fee=0.001)
    assert bc.add_transaction(out)[0]
    assert bc.submit_block(mine_instant(bc, miner.address))[0]
    assert bc.get_balance(carol.address) == 100_000_000
