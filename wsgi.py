#!/usr/bin/env python3
"""
ArtCoin — production WSGI entrypoint
=========================================
Replaces Flask's built-in dev server (`python cli.py node`, which prints
"WARNING: This is a development server. Do not use it in a production
deployment.") with a real WSGI server. Run with gunicorn:

    gunicorn --workers 1 --threads 32 --bind 0.0.0.0:5000 \
             --timeout 120 wsgi:app

IMPORTANT -- always use `--workers 1`:
This node keeps ALL of its state in-process and in-memory: the chain
(`chain_ref`), the mempool, the P2P peer connections, and the background
mining/auto-save threads. gunicorn's normal multi-worker model forks
separate OS processes that would each load their own independent copy of
the chain, each try to bind the same P2P port, and each mine/gossip
independently -- guaranteed state divergence and port conflicts. Scale
concurrency with `--threads` (gthread worker class) instead of `--workers`.
If you need more raw throughput than one process can give, run multiple
full *nodes* on different ports/machines and let them gossip over P2P --
that's what the P2P layer is for -- not multiple gunicorn workers sharing
one node's in-memory state.

Configuration is via environment variables (systemd's `Environment=` /
`EnvironmentFile=` is the intended way to set these -- see
deploy/artcoin-node.service):

    ARTCOIN_PORT      REST port to bind (default: 5000, or 5001 if
                       ARTCOIN_TESTNET=1)
    ARTCOIN_TESTNET   "1"/"true" to run testnet config (default: off,
                       i.e. mainnet tokenomics)
    ARTCOIN_PEERS     comma-separated host:port peer list to sync/gossip
                       with on startup, e.g. "seed1.example.com:5000,
                       seed2.example.com:5000"
    ARTCOIN_ATTEST_WALLET      path of a validator wallet: this node then also signs
                               every block as that validator (validator node)
    ARTCOIN_ATTEST_PASSPHRASE  passphrase of that wallet (if encrypted)
    ARTCOIN_NO_MINE   "1"/"true" to disable this node's own mining loop
                       (e.g. for an explorer-only / seed node that just
                       relays and validates blocks without competing for
                       block rewards)
"""
import os
from cli import build_node_app

_port    = int(os.environ.get("ARTCOIN_PORT", "0") or "0")
_testnet = os.environ.get("ARTCOIN_TESTNET", "").lower() in ("1", "true", "yes")
_peers   = [p.strip() for p in os.environ.get("ARTCOIN_PEERS", "").split(",") if p.strip()]
_no_mine = os.environ.get("ARTCOIN_NO_MINE", "").lower() in ("1", "true", "yes")

# Optional: run this node as a validator node too (signs every block).
_attest_wallet     = os.environ.get("ARTCOIN_ATTEST_WALLET") or None
_attest_passphrase = os.environ.get("ARTCOIN_ATTEST_PASSPHRASE", "")

# `app` is the name gunicorn looks for by default (`wsgi:app`).
app, _resolved_port = build_node_app(_port, _peers, _no_mine, testnet=_testnet,
                                     attest_wallet=_attest_wallet,
                                     passphrase=_attest_passphrase)
