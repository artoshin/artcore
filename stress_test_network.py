#!/usr/bin/env python3
"""
ArtCoin high-throughput stress test:
- Uses many wallets in parallel, attempting a 0.01 ART tx every 0.01 seconds
- Measures how many tx fit per block (for comparison against Bitcoin's 1000-2000)
"""

import sys, os, time, csv, threading, queue
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from artcoin.wallet.wallet import Wallet
from artcoin.core.models import Transaction
from artcoin.core.units import art_to_artoshi
from artcoin.core.constants import MIN_TX_FEE, FEE_PER_BYTE

# ── Config ────────────────────────────────────────────
NODE           = "http://localhost:5001"
GENESIS_WALLET = "testnet_data/miner_wallet.json"   # or a wallet holding 74000+ ART
RECIPIENT      = "ART176f0d8071f0f95ca75f473b2b7fe0987342e6e3fa36fc43d49ce3db58383f858b8a4183b"
N_WALLETS      = 20          # verify with a small number first
FUND_PER_WALLET = 5.0        # ART given to each wallet (0.01 * enough for many tx)
TX_AMOUNT      = 0.01
TICK_INTERVAL  = 0.01        # attempt 1 tx every this many seconds
DURATION_SEC   = 60          # how many seconds to run
LOG_PATH       = "stress_v2_log.csv"
STATS_LOG_PATH = "stress_v2_stats.csv"
# ──────────────────────────────────────────────────────


def get_json(path):
    r = requests.get(NODE + path, timeout=10)
    r.raise_for_status()
    return r.json()


def gen_wallet():
    w = Wallet()
    return w


def build_and_sign(wallet, nonce, chain_id, amount):
    min_fee_est = max(250 * FEE_PER_BYTE, MIN_TX_FEE)
    tx = Transaction(
        sender=wallet.address, recipient=RECIPIENT,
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


def wait_for_confirmation(address, target_nonce, timeout=120):
    start = time.time()
    while time.time() - start < timeout:
        try:
            info = get_json(f"/address/{address}")
            if info["nonce"] >= target_nonce:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False

def wait_for_balance(address, min_artoshi, timeout=120):
    """Wait for an address's balance to reach at least min_artoshi -- a more
    reliable confirmation of actual usability than the nonce alone."""
    start = time.time()
    while time.time() - start < timeout:
        try:
            info = get_json(f"/address/{address}")
            if info.get("balance", 0) >= min_artoshi:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


# ── Setup: create and fund N wallets from the genesis wallet ──
def setup_wallets():
    print(f"[SETUP] Creating {N_WALLETS} wallets, sending {FUND_PER_WALLET} ART to each...")
    genesis = Wallet.load(GENESIS_WALLET)
    info = get_json(f"/address/{genesis.address}")
    nonce = info["nonce"]
    chain_id = info.get("chain_id", "")

    wallets = []
    for i in range(N_WALLETS):
        w = gen_wallet()
        nonce += 1
        tx = build_and_sign(genesis, nonce, chain_id, FUND_PER_WALLET)
        resp = requests.post(f"{NODE}/tx/receive", json=tx.to_dict(), timeout=10).json()
        if not resp.get("ok"):
            print(f"  [{i+1}/{N_WALLETS}] ❌ {resp}")
            nonce -= 1  # roll back since the nonce wasn't consumed
            continue
        # check that the NEW wallet's actual balance has arrived,
        # not the genesis wallet's nonce -- a more reliable confirmation of
        # "ready to use" (the nonce can arrive while the UTXO update is
        # still lagging behind).
        min_needed = art_to_artoshi(FUND_PER_WALLET * 0.99)  # slight discount for the fee difference
        ok = wait_for_balance(w.address, min_needed, timeout=60)
        status = "✅" if ok else "⏱️ timeout"
        print(f"  [{i+1}/{N_WALLETS}] {status} {w.address}")
        wallets.append({"wallet": w, "nonce": 0, "pending": False, "balance_ok": ok})

    print(f"[SETUP] Done: {len(wallets)}/{N_WALLETS} wallets ready")
    return [w for w in wallets if w["balance_ok"]]


# ── Confirmation poller (background thread) ──
def confirm_poller(states, chain_id_holder, stop_event):
    while not stop_event.is_set():
        for st in states:
            if st["pending"]:
                try:
                    info = get_json(f"/address/{st['wallet'].address}")
                    if info["nonce"] >= st["nonce"]:
                        st["pending"] = False
                        st["confirmed_at"] = time.time()
                except Exception:
                    pass
        time.sleep(0.2)


# ── Main test loop ──
def run_test(states):
    genesis_info = get_json(f"/address/{states[0]['wallet'].address}")
    chain_id = genesis_info.get("chain_id", "")

    stop_event = threading.Event()
    poller = threading.Thread(target=confirm_poller, args=(states, chain_id, stop_event), daemon=True)
    poller.start()

    log_f = open(LOG_PATH, "w", newline="")
    log_w = csv.writer(log_f)
    log_w.writerow(["tick_ts", "wallet_idx", "submitted", "ok", "msg", "skipped_no_free_wallet"])

    stats_f = open(STATS_LOG_PATH, "w", newline="")
    stats_w = csv.writer(stats_f)
    stats_w.writerow(["ts", "height", "difficulty", "pending_tx"])

    n = len(states)
    idx = 0
    submitted = 0
    accepted = 0
    skipped = 0
    start_height = get_json("/stats")["height"]
    start_time = time.time()
    next_tick = start_time
    last_stats_log = 0

    print(f"\n[TEST] Running for {DURATION_SEC}s, target rate: 1 tx / {TICK_INTERVAL}s ({1/TICK_INTERVAL:.0f} tx/sec)")
    print(f"[TEST] Starting height: {start_height}\n")

    try:
        while time.time() - start_time < DURATION_SEC:
            now = time.time()
            if now >= next_tick:
                next_tick += TICK_INTERVAL

                # find a free wallet (round robin)
                found = None
                for _ in range(n):
                    st = states[idx]
                    idx = (idx + 1) % n
                    if not st["pending"]:
                        found = st
                        break

                if found is None:
                    skipped += 1
                    log_w.writerow([now, -1, False, False, "no free wallet", True])
                else:
                    found["nonce"] += 1
                    tx = build_and_sign(found["wallet"], found["nonce"], chain_id, TX_AMOUNT)
                    try:
                        resp = requests.post(f"{NODE}/tx/receive", json=tx.to_dict(), timeout=5).json()
                        ok = resp.get("ok", False)
                        msg = resp.get("msg") or resp.get("error", "")
                    except Exception as e:
                        ok, msg = False, str(e)

                    submitted += 1
                    if ok:
                        found["pending"] = True
                        accepted += 1
                    else:
                        found["nonce"] -= 1  # roll back, retry later
                    log_w.writerow([now, states.index(found), True, ok, msg, False])

                if now - last_stats_log >= 1.0:
                    s = get_json("/stats")
                    stats_w.writerow([now, s["height"], s["difficulty"], s["pending_tx"]])
                    elapsed = now - start_time
                    print(f"  t={elapsed:5.1f}s | submitted={submitted:5d} accepted={accepted:5d} "
                          f"skipped={skipped:5d} | height={s['height']} pending_tx={s['pending_tx']}")
                    last_stats_log = now
                    log_f.flush(); stats_f.flush()
            else:
                time.sleep(max(0, next_tick - now))
    finally:
        stop_event.set()
        log_f.close(); stats_f.close()

    end_height = get_json("/stats")["height"]
    print(f"\n[TEST] Done. Height {start_height} -> {end_height} ({end_height-start_height} blocks)")
    print(f"[TEST] Total submitted={submitted}, accepted={accepted}, skipped(no free wallet)={skipped}")
    print(f"[TEST] Actual throughput: {accepted/DURATION_SEC:.2f} tx/sec (target: {1/TICK_INTERVAL:.0f} tx/sec)")

    return start_height, end_height


# ── Analyze tx count per block ──
def analyze_blocks(start_height, end_height):
    print(f"\n[ANALYSIS] Analyzing tx count across blocks #{start_height}-{end_height}...")
    counts = []
    for h in range(start_height, end_height + 1):
        try:
            b = get_json(f"/block/{h}")
            counts.append(len(b.get("transactions", [])))
        except Exception:
            continue
    if not counts:
        print("  No data found")
        return
    print(f"  Block count         : {len(counts)}")
    print(f"  Avg tx/block        : {sum(counts)/len(counts):.1f}")
    print(f"  Max tx/block        : {max(counts)}")
    print(f"  Min tx/block        : {min(counts)}")
    print(f"  MAX_BLOCK_BYTES     : 1,000,000 bytes (theoretical max ~2,945 tx/block)")
    print(f"  Bitcoin comparison  : 1,000-2,000 tx/block")


if __name__ == "__main__":
    states = setup_wallets()
    if not states:
        print("No wallets were ready, stopping.")
        sys.exit(1)
    start_h, end_h = run_test(states)
    analyze_blocks(start_h, end_h)
    print(f"\nLog files: {LOG_PATH}, {STATS_LOG_PATH}")
