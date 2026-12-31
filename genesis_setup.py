#!/usr/bin/env python3
"""
ArtCoin -- Genesis Setup
════════════════════════
Run once before starting the blockchain.
Creates the genesis wallet and configures the first node.
"""

import os, sys, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin.wallet.wallet import Wallet

RS="\033[0m"; BD="\033[1m"; CY="\033[96m"; GR="\033[92m"
YL="\033[93m"; RD="\033[91m"

GENESIS_WALLET_FILE = "genesis_wallet.json"
NODE_CONFIG_FILE    = "node_config.json"


def setup_genesis():
    print(f"""
{BD}{CY}╔════════════════════════════════════════╗
║   ArtCoin Genesis Setup                          ║
║   Blockchain setup configuration                 ║
╚════════════════════════════════════════{RS}
""")

    # Warn if one already exists
    if os.path.exists(GENESIS_WALLET_FILE):
        print(f"{YL}⚠  Genesis wallet already exists: {GENESIS_WALLET_FILE}{RS}")
        ans = input("Create a new one? (y/n): ").strip().lower()
        if ans != "y":
            w = Wallet.load(GENESIS_WALLET_FILE)
            print(f"\nCurrent Genesis wallet: {w.address}")
            return w

    print(f"{BD}[1/3] Creating Genesis Wallet...{RS}")
    w = Wallet("Genesis_Node")
    w.save(GENESIS_WALLET_FILE)

    # Show the seed phrase
    words = w.seed_phrase.split()
    print(f"\n{BD}💳 Genesis Wallet:{RS}")
    print(f"  Address: {BD}{CY}{w.address}{RS}")
    print(f"\n  {RD}╔════════════════════════════════════════╗{RS}")
    print(f"  {RD}║  ⚠️  SEED PHRASE -- VERY SECRET -- BE SURE TO SAVE  ║{RS}")
    print(f"  {RD}╚════════════════════════════════════════╝{RS}")
    if len(words) >= 12:
        for i in range(0, 12, 4):
            row = "   ".join(f"{i+j+1:2d}. {words[i+j]:<12}" for j in range(min(4, 12-i)))
            print(f"  {YL}{row}{RS}")
    print(f"\n  {RD}Private key: {w.private_key_hex[:32]}...{RS}")

    # Node config
    print(f"\n{BD}[2/3] Node configuration{RS}")
    port = input("  Node port (default: 5000): ").strip() or "5000"

    config = {
        "genesis_wallet":  GENESIS_WALLET_FILE,
        "node_port":       int(port),
        "network":         "mainnet",
        "version":         "2.0",
        "created_at":      __import__("time").time(),
    }
    with open(NODE_CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)

    # README
    print(f"\n{BD}[3/3] Next steps:{RS}")
    print(f"""
  {GR}1. Start the node:{RS}
     python cli.py node --port {port}

  {GR}2. Get the miner:{RS}
     miner/standalone.py  ->  anyone can download and run it

  {GR}3. Web Explorer:{RS}
     http://localhost:{port}/

  {GR}4. Become a validator (block 1001+):{RS}
     python validator/standalone.py register --wallet <wallet.json> --node http://localhost:{port}

  {GR}5. Stake:{RS}
     python validator/standalone.py stake --wallet <wallet.json> \\
       --validator <ART1...> --amount 100 --node http://localhost:{port}

  {YL}⚠  Keep genesis_wallet.json and node_config.json safe!{RS}
""")
    return w


if __name__ == "__main__":
    setup_genesis()
