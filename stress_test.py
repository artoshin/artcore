#!/usr/bin/env python3
"""ArtCoin stress test: sends many small TX from a genesis wallet to one
address, observing how block size/height/difficulty change.

WARNING: This chain only allows one unconfirmed TX per sender at a time
(nonce only increments once it lands in a block), so this script waits
for each TX to confirm before sending the next."""

import sys, os, time, csv
import requests

from artcoin.wallet.wallet import Wallet
from artcoin.core.models import Transaction
from artcoin.core.units import art_to_artoshi
from artcoin.core.constants import MIN_TX_FEE, FEE_PER_BYTE

NODE        = "http://localhost:5001"
WALLET_PATH = "testnet_data/miner_wallet.json"
TO_ADDR     = "ART176f0d8071f0f95ca75f473b2b7fe0987342e6e3fa36fc43d49ce3db58383f858b8a4183b"
AMOUNT      = 0.1
COUNT       = 2000
INTERVAL    = 5
LOG_PATH    = "stress_test_log.csv"
CHAIN_PATH  = "testnet_data/chain.json"
CONFIRM_TIMEOUT = 60      # seconds -- max time to wait for one TX to confirm
CONFIRM_POLL    = 1.0     # seconds -- how often to poll for confirmation


def get_json(path):
    r = requests.get(NODE + path, timeout=10)
    r.raise_for_status()
    return r.json()


def build_and_sign(wallet, nonce, chain_id, amount):
    min_fee_est = max(250 * FEE_PER_BYTE, MIN_TX_FEE)
    tx = Transaction(
        sender=wallet.address, recipient=TO_ADDR,
        amount=art_to_artoshi(amount), fee=min_fee_est, nonce=nonce,
        timestamp=int(time.time()), tx_type="transfer", memo="",
        public_key=wallet.public_key_hex, chain_id=chain_id,
    )
    tx.signature = wallet.sign(tx.tx_hash())
    min_fee_actual = tx.calc_min_fee()
    if tx.fee < min_fee_actual:
        tx.fee = min_fee_actual + 100
        tx.signature = wallet.sign(tx.tx_hash())
    return tx


def wait_for_confirmation(address, target_nonce, timeout=CONFIRM_TIMEOUT):
    """Wait until target_nonce is confirmed (account_nonces >= target_nonce)"""
    start = time.time()
    while time.time() - start < timeout:
        try:
            info = get_json(f"/address/{address}")
            if info["nonce"] >= target_nonce:
                return True, info["nonce"]
        except Exception:
            pass
        time.sleep(CONFIRM_POLL)
    return False, None


def main():
    wallet = Wallet.load(WALLET_PATH)
    print(f"From: {wallet.address}")
    print(f"To  : {TO_ADDR}")
    print(f"{COUNT} times, {AMOUNT} ART each, {INTERVAL}s apart\n")

    info = get_json(f"/address/{wallet.address}")
    confirmed_nonce = info["nonce"]
    chain_id = info.get("chain_id", "")
    print(f"Current confirmed nonce: {confirmed_nonce}, chain_id: {chain_id}\n")

    with open(LOG_PATH, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["i", "unix_ts", "tx_hash", "submit_ok", "submit_msg",
                    "confirmed", "height", "difficulty", "pending_tx", "chain_bytes"])

        for i in range(1, COUNT + 1):
            next_nonce = confirmed_nonce + 1
            tx = build_and_sign(wallet, next_nonce, chain_id, AMOUNT)

            try:
                resp = requests.post(f"{NODE}/tx/receive", json=tx.to_dict(), timeout=10)
                result = resp.json()
                submit_ok = result.get("ok", False)
                submit_msg = result.get("msg") or result.get("error", "")
            except Exception as e:
                submit_ok, submit_msg = False, str(e)

            confirmed = False
            if submit_ok:
                confirmed, new_nonce = wait_for_confirmation(wallet.address, next_nonce)
                if confirmed:
                    confirmed_nonce = new_nonce

            try:
                stats = get_json("/stats")
                height, difficulty, pending = (
                    stats.get("height"), stats.get("difficulty"), stats.get("pending_tx"))
            except Exception:
                height = difficulty = pending = None

            chain_bytes = os.path.getsize(CHAIN_PATH) if os.path.exists(CHAIN_PATH) else None

            print(f"[{i}/{COUNT}] nonce={next_nonce} submit_ok={submit_ok} "
                  f"confirmed={confirmed} msg={submit_msg} "
                  f"height={height} diff={difficulty} pending={pending} chain={chain_bytes}B")
            w.writerow([i, time.time(), tx.tx_hash(), submit_ok, submit_msg,
                        confirmed, height, difficulty, pending, chain_bytes])
            f.flush()

            if not submit_ok and "chain_id" in str(submit_msg).lower():
                # If chain_id changed, reload it (stay on the safe side)
                try:
                    chain_id = get_json(f"/address/{wallet.address}").get("chain_id", chain_id)
                except Exception:
                    pass

            time.sleep(INTERVAL)

    print(f"\n✅ Done. Log: {LOG_PATH}")


if __name__ == "__main__":
    main()
