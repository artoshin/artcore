#!/usr/bin/env python3
"""
ArtCoin CLI
══════════════
  python cli.py demo                    demo
  python cli.py node [--testnet]        node + explorer
    --port 5000 --peer host:5000
  python cli.py wallet                  new wallet
  python cli.py mine                    mine one block
  python cli.py score <text>            art score
  python cli.py explorer                view the chain
  python cli.py testnet                 testnet node
  python cli.py send --wallet a.json --to ART1... --amount 5 [--testnet]
                                         send ART (between wallets)
  python cli.py send-nft --wallet a.json --to ART1... --nft <nft_id> [--testnet]
                                         send an NFT
"""

import sys, os, argparse, time, threading, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from artcoin import Blockchain, Wallet, ArtMiner
from artcoin.core.poaw import render_art, hash_to_grid, aesthetic_score, nft_rarity
from artcoin.core.constants import VALIDATOR_PHASE_START, VALIDATOR_STAKE_MIN, \
    VALIDATOR_NFT_MIN, DEFAULT_PORT, TESTNET_PORT
from artcoin.core.nft_ops import get_merge_options, check_mining_license
from artcoin.core.finality import confirm_status
from artcoin.core.units import artoshi_to_str, art_to_artoshi, artoshi_to_art

RS="\033[0m"; BD="\033[1m"; CY="\033[96m"; GR="\033[92m"
YL="\033[93m"; MG="\033[95m"; RD="\033[91m"; DM="\033[2m"


def banner(testnet=False, role="Node"):
    from artcoin.branding import print_banner
    print_banner(role, testnet)


def cmd_demo(testnet=False):
    banner(testnet)
    if testnet:
        from artcoin.core.testnet import TestnetConfig
        TestnetConfig.apply()

    print(f"{BD}{'═'*60}{RS}")
    print(f"  DEMO: Wallet → Mine → NFT → Merge → Validator")
    print(f"{BD}{'═'*60}{RS}\n")

    print(f"{BD}{CY}[1/7] Create wallets{RS}")
    alice   = Wallet("Alice")
    bob     = Wallet("Bob")
    miner_w = Wallet("Miner")
    print(f"  Alice : {alice.address}")
    print(f"  Bob   : {bob.address}")
    print(f"  Miner : {miner_w.address}\n")

    print(f"{BD}{CY}[2/7] Initialize blockchain{RS}")
    bc = Blockchain(testnet=testnet)
    print(f"  Genesis: {bc.chain[0].hash[:20]}...")
    print(f"  Phase  : {'testnet' if testnet else 'mainnet'}\n")

    # There is no free money: Alice gets her ART the honest way -- she mines
    # the first block herself (all state changes in ArtCoin come from blocks).
    print(f"  Alice mines block 1 to get some ART...")
    _fund = ArtMiner(alice.address, verbose=False)
    for _ in range(50):
        _cand = bc.create_candidate(alice.address)
        _res = _fund.mine(_cand, _cand.difficulty, max_nonce=500_000)
        if _res and bc.submit_block(_res)[0]:
            break
    print(f"  Alice balance: {artoshi_to_str(bc.get_balance(alice.address))} ART\n")

    print(f"{BD}{CY}[3/7] Mining (3 blocks -- genesis phase){RS}")
    miner = ArtMiner(miner_w.address, verbose=True)
    nfts_mined = []
    for i in range(3):
        print(f"\n  {YL}━━━ Block {i+1}/3 ━━━{RS}")
        if i == 1:
            tx = alice.create_tx(bc, bob.address, 10.0, fee=0.01)
            ok, msg = bc.add_transaction(tx)
            print(f"  Alice→Bob 10 ART: {msg}")
        cand = bc.create_candidate(miner_w.address)
        res  = miner.mine(cand, cand.difficulty, max_nonce=500_000)
        if res:
            ok, msg = bc.submit_block(res)
            if ok and res.nft:
                nft = bc.nfts[res.nft["nft_id"]]
                nfts_mined.append(nft)
                print(f"  NFT: {nft.rarity} | score:{nft.art_score:.4f} "
                      f"| block#{nft.block_height} | {nft.provenance_string()[:50]}")
                print(f"  Miner reward: {artoshi_to_str(bc.block_reward())} ART (genesis 100%)")

    print(f"\n{BD}{CY}[4/7] Fee market{RS}")
    rec = bc.fee_market.recommend(len(bc.pending_tx))
    print(f"  Slow  : {artoshi_to_str(rec['slow'])} ART")
    print(f"  Normal: {artoshi_to_str(rec['normal'])} ART")
    print(f"  Fast  : {artoshi_to_str(rec['fast'])} ART")

    print(f"\n{BD}{CY}[5/7] Check mining license{RS}")
    ok, msg = bc.check_mining_license(miner_w.address)
    print(f"  {'✅' if ok else '❌'} {msg}")
    merge_opts = get_merge_options(miner_w.address, bc.nfts)
    if merge_opts:
        opt = merge_opts[0]
        print(f"  Merge available: {opt['have']}x {opt['from_rarity']} -> "
              f"{opt['to_rarity']} (fee: {artoshi_to_str(opt['fee'])} ART, "
              f"can merge {opt['can_merge']}x)")

    print(f"\n{BD}{CY}[6/7] TX finality{RS}")
    for b in bc.chain[1:]:
        for tx in b.transactions:
            if tx.tx_type == "transfer":
                st = bc.get_tx_status(tx.tx_hash()[:8], tx.amount)
                print(f"  TX {tx.tx_hash()[:12]}... | "
                      f"{st['confirmations']} confirm | "
                      f"{'✅ finalized' if st['finalized'] else '⏳ pending'}")

    print(f"\n{BD}{CY}[7/7] Results{RS}")
    show_chain(bc)
    s = bc.stats()
    print(f"\n  Height     : {s['height']}")
    print(f"  Difficulty : {s['difficulty']}")
    print(f"  Total NFTs : {s['total_nfts']}")
    print(f"  Chain valid: {'✅' if s['valid'] else '❌'}")

    print(f"\n  Balances:")
    for w2, nm in [(alice,"Alice"),(bob,"Bob"),(miner_w,"Miner")]:
        b  = bc.get_balance(w2.address)
        nf = bc.get_nfts(w2.address)
        print(f"  {nm:<8}: {artoshi_to_str(b)} ART | {len(nf)} NFT")

    os.makedirs("data", exist_ok=True)
    bc.save(os.path.join("data", "chain.json"))
    print(f"\n{BD}{GR}✅ Demo finished!{RS}\n")


def show_chain(bc):
    print(f"\n  {'#':>5}  {'Hash':18}  {'Art':6}  {'NFT':12}  {'Tx':>3}")
    print(f"  {'─'*52}")
    for b in bc.chain[-6:]:
        t   = b.art_score.get("total", 0)
        nft = b.nft["rarity"] if b.nft else "-"
        g   = YL if b.index < VALIDATOR_PHASE_START else ""
        print(f"  {g}#{b.index:5d}  {b.hash[:18]}  {t:.4f}  {nft:<12}  "
              f"{len(b.transactions):>3}{RS if g else ''}")


def _passphrase(given="", confirm=False, purpose="wallet"):
    """(M6) the passphrase of an encrypted wallet. Order: --passphrase (discouraged: it stays in the shell history and in
    `ps`), the ARTCOIN_PASSPHRASE environment variable, then a hidden prompt when a terminal is attached. "" = none available."""
    if given:
        print(f"{YL}  warning: --passphrase on the command line is visible in your shell history and to other users (ps); "
              f"prefer the prompt or ARTCOIN_PASSPHRASE{RS}", file=sys.stderr)
        return given
    env = os.environ.get("ARTCOIN_PASSPHRASE", "")
    if env:
        return env
    if not sys.stdin or not sys.stdin.isatty():
        return ""
    import getpass
    while True:
        a = getpass.getpass(f"  Passphrase for the {purpose}: ")
        if not confirm:
            return a
        if len(a) < 8:
            print(f"  {YL}at least 8 characters, please{RS}"); continue
        if getpass.getpass("  Repeat the passphrase: ") == a:
            return a
        print(f"  {YL}the two entries differ, try again{RS}")


def _load_wallet(path, given=""):
    """Load a wallet file; an encrypted one asks for its passphrase (see _passphrase) instead of failing."""
    try:
        with open(path, encoding="utf-8") as f:
            encrypted = bool(json.load(f).get("encrypted"))
    except (OSError, ValueError):
        encrypted = False
    pw = _passphrase(given, purpose=os.path.basename(path)) if encrypted else (given or "")
    w = Wallet.load(path, pw)
    w._cli_passphrase = pw if encrypted else ""          # (rotate encrypts the next account with the same passphrase)
    return w


def cmd_wallet(out=None, words=12, encrypt=True, passphrase=""):
    """Create a wallet.  `cli.py wallet my.json` saves it straight to my.json
    (no questions); without a file name it asks. An existing file is never
    overwritten and nothing secret except the seed phrase is printed.
    (M6) the file is ENCRYPTED (scrypt + AES-256-GCM) by default; `--no-encrypt` writes the old plaintext file."""
    banner()
    pw = ""
    if encrypt:
        pw = _passphrase(passphrase, confirm=True, purpose="new wallet")
        if not pw:
            print(f"{RD}An encrypted wallet needs a passphrase: run this in a terminal (you will be asked), set ARTCOIN_PASSPHRASE, "
                  f"or pass --no-encrypt for a plaintext file (not recommended). Nothing was created.{RS}")
            return
    if out and os.path.exists(out):
        print(f"{RD}{out} already exists -- not overwriting it. Pick another file name.{RS}"); return
    w = Wallet("MyWallet", words=words)
    print(f"\n{'═'*60}")
    print(f"  💳 ArtCoin Wallet")
    print(f"{'═'*60}")
    print(f"  Address: {BD}{w.address}{RS}\n")
    seed_words = w.seed_phrase.split()
    n = len(seed_words)
    if n >= 12:
        print(f"  {YL}╔══ SEED PHRASE ({n} words) -- KEEP THIS SECRET! ══╗{RS}")
        for i in range(0, n, 4):
            row = "  ".join(f"{i+j+1:2d}. {seed_words[i+j]:<12}"
                            for j in range(min(4, n-i)))
            print(f"  {YL}║{RS}  {row}")
        print(f"  {YL}╚{'═'*44}╝{RS}")
    path = out
    if not path:
        ans = input("\nSave? (y/n): ").strip().lower()
        if ans != "y":
            print("  Not saved -- the seed phrase above is the only copy."); return
        path = input("File name (wallet.json): ").strip() or "wallet.json"
        if os.path.exists(path):
            print(f"{RD}{path} already exists -- not overwriting it. Wallet NOT saved.{RS}"); return
    w.save(path, pw)
    try: os.chmod(path, 0o600)                      # owner-only: the file holds the private key
    except OSError: pass
    if pw:
        print(f"  {GR}Saved (encrypted): {path}{RS}  (keep a copy + the seed phrase somewhere safe; the passphrase cannot be recovered)")
    else:
        print(f"  {YL}Saved UNENCRYPTED: {path}{RS}  (anyone who can read this file can spend from it)")


def cmd_score(text: str):
    import hashlib
    h     = hashlib.sha256(text.encode()).hexdigest() if len(text) < 64 else text
    score = aesthetic_score(h)
    grid  = hash_to_grid(h)
    print(render_art(grid, score, h))
    rarity, boost = nft_rarity(score["total"], 0)
    print(f"  NFT Rarity : {rarity}")
    print(f"  Boost      : +{boost}%\n")


def cmd_mine(testnet=False):
    banner(testnet)
    if testnet:
        from artcoin.core.testnet import TestnetConfig
        TestnetConfig.apply()
    bc    = Blockchain(testnet=testnet)
    w     = Wallet("QuickMiner")
    m     = ArtMiner(w.address, verbose=True)
    cand  = bc.create_candidate(w.address)
    res   = m.mine(cand, cand.difficulty, max_nonce=2_000_000)
    if res:
        bc.submit_block(res)
        show_chain(bc)


def cmd_explorer():
    chain_path = os.path.join("data","chain.json")
    if not os.path.exists(chain_path):
        chain_path = "/tmp/artcoin_v2.json"
    try:
        bc = Blockchain.load(chain_path)
        banner(bc.testnet)
        show_chain(bc)
        s  = bc.stats()
        print(f"\n  Era       : {s['era']}")
        print(f"  Halving in: {s['halving_in']:,} blocks")
        print(f"  Validators: {s['active_validators']}")
        print(f"  NFTs      : {s['total_nfts']}")
        print(f"  Fee slow  : {artoshi_to_str(s['fee_recommend']['slow'])} ART")
        print(f"  Supply    : {s['total_supply_art']} ART")
    except FileNotFoundError:
        print("Chain file not found. Run 'demo' first.")


def _chain_path_for(testnet):
    data_dir = "testnet_data" if testnet else "data"
    return data_dir, os.path.join(data_dir, "chain.json")


def _node_url(node, testnet):
    """Base URL of the running node. Default = the node's own port
    (testnet 5001, mainnet 5000) on this machine."""
    return (node or f"http://localhost:{TESTNET_PORT if testnet else 5000}").rstrip("/")


def _http_json(method, url, data=None, timeout=15):
    """Tiny JSON-over-HTTP helper (stdlib only). Returns (status, dict);
    status 0 = node unreachable. Kept as one function so tests can swap it."""
    import json as _json, urllib.request, urllib.error
    body = None if data is None else _json.dumps(data).encode()
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, _json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:                 # 4xx/5xx still carry JSON
        try: return e.code, _json.loads(e.read().decode() or "{}")
        except Exception: return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


def _resp_msg(resp):
    return resp.get("msg") or resp.get("error") or str(resp)


def cmd_send(wallet_path, passphrase, to_addr, amount, fee, memo, testnet=False, node=None):
    """Sign locally, submit to the RUNNING node (POST /tx/receive). No chain
    file is touched and the node does not need to be stopped."""
    banner(testnet)
    if not wallet_path:
        print(f"{RD}--wallet <file> is required{RS}"); return
    if not to_addr:
        print(f"{RD}--to <address> is required{RS}"); return
    if amount is None:
        print(f"{RD}--amount <ART amount> is required{RS}"); return

    base = _node_url(node, testnet)
    try:
        w = _load_wallet(wallet_path, passphrase)
    except Exception as e:
        print(f"{RD}Failed to load wallet: {e}{RS}"); return

    st, info = _http_json("GET", f"{base}/address/{w.address}")
    if st != 200 or "nonce" not in info:
        print(f"{RD}Cannot read the node at {base} ({info.get('error', st)}). "
              f"Is the node running? Use --node http://host:port{RS}"); return

    if to_addr.strip().lower().endswith(".art"):          # an ArtName (rules v8): pay the address it points to now
        name = to_addr.strip().lower()
        st, r = _http_json("GET", f"{base}/name/resolve/{name[:-4]}")
        if st != 200 or not r.get("address"):
            print(f"{RD}{name} does not point to an address (free, expired or for sale){RS}"); return
        print(f"  Name    : {name}")
        to_addr = r["address"]
    print(f"  From    : {w.address}")
    print(f"  To      : {to_addr}")
    print(f"  Current balance: {artoshi_to_str(info.get('balance', 0))} ART\n")

    from types import SimpleNamespace
    from collections import defaultdict
    # create_tx() only needs the sender's confirmed nonce and the chain id
    chain = SimpleNamespace(account_nonces=defaultdict(int, {w.address: info["nonce"]}),
                            chain_id=info.get("chain_id", ""),
                            # the node counts what is still waiting in its mempool
                            next_nonce=lambda _a: int(info.get("next_nonce", info["nonce"] + 1)))
    try:
        # Build the TX with the regular fee estimate, then re-check the min fee
        # against the ACTUAL size once signature/public_key/memo are included
        # (the wallet's initial estimate sometimes comes in under the real min).
        tx = w.create_tx(chain, to_addr, amount, fee=fee, memo=memo or "")
        min_fee = tx.calc_min_fee()
        if tx.fee < min_fee:
            # +100 artoshi of headroom: a larger fee changes the JSON size
            # (digit length) which bumps the min fee slightly too.
            fee = str(artoshi_to_art(min_fee + 100))
            tx = w.create_tx(chain, to_addr, amount, fee=fee, memo=memo or "")
    except Exception as e:
        print(f"{RD}Failed to build TX: {e}{RS}"); return

    st, resp = _http_json("POST", f"{base}/tx/receive", tx.to_dict())
    if not resp.get("ok"):
        print(f"{RD}❌ TX rejected: {_resp_msg(resp)}{RS}"); return
    print(f"{GR}✅ TX accepted by the node:{RS} {_resp_msg(resp)}")
    print(f"  TX hash : {tx.tx_hash()}")
    print(f"  Amount  : {amount} ART (fee: {artoshi_to_str(tx.fee)} ART)")
    print(f"\n  {YL}It is in the node's mempool and confirms in the next block "
          f"(no restart needed).{RS}")


def cmd_rotate(wallet_path, passphrase, account=None, force=False, testnet=False, node=None):
    """Move the WHOLE spendable balance to the next account of the same seed phrase (a fresh address whose public key has
    never been on chain). Use it after every spend and for payout addresses -- see docs/25-post-quantum.md.
    The new account's wallet file is written (mode 600) BEFORE the transaction is sent, so the coins can never land on
    an address you have no file for; the seed phrase restores it anyway."""
    banner(testnet)
    if not wallet_path:
        print(f"{RD}--wallet <file> is required{RS}"); return
    from artcoin.wallet.rotate import child_wallet_path, plan_sweep
    try:
        w = _load_wallet(wallet_path, passphrase)
    except Exception as e:
        print(f"{RD}Failed to load wallet: {e}{RS}"); return
    if not w.seed_phrase:
        print(f"{RD}This wallet has no seed phrase (it came from a bare private key), so it cannot derive a next account. "
              f"Create a new wallet (cli.py wallet) and send the funds there with `send`.{RS}"); return
    n = account if account is not None else getattr(w, "account", 0) + 1
    if n < 1 or n == getattr(w, "account", 0):
        print(f"{RD}--account must be a number >= 1 and different from this wallet's account ({getattr(w, 'account', 0)}){RS}"); return
    child = w.derive_account(n)

    base = _node_url(node, testnet)
    st, info = _http_json("GET", f"{base}/address/{w.address}")
    if st != 200 or "nonce" not in info:
        print(f"{RD}Cannot read the node at {base} ({info.get('error', st)}). Is the node running? Use --node http://host:port{RS}"); return
    vst, vinfo = _http_json("GET", f"{base}/validator/{w.address}")
    if vst == 200 and isinstance(vinfo, dict) and not vinfo.get("error") and not force:
        print(f"{RD}{w.address} is a registered validator. A validator's identity is its address and does NOT move with the "
              f"coins; rotate only the free balance with --force if you really want that.{RS}"); return

    child_path = child_wallet_path(wallet_path, n)
    if os.path.exists(child_path):
        try:
            existing = _load_wallet(child_path, getattr(w, "_cli_passphrase", "") or passphrase)
        except Exception as e:
            print(f"{RD}{child_path} exists and cannot be read ({e}); not touching it.{RS}"); return
        if existing.address != child.address:
            print(f"{RD}{child_path} exists but is a different wallet; not overwriting it.{RS}"); return
    else:
        child.save(child_path, getattr(w, "_cli_passphrase", "") or passphrase or "")
        try: os.chmod(child_path, 0o600)
        except OSError: pass

    from types import SimpleNamespace
    from collections import defaultdict
    chain = SimpleNamespace(account_nonces=defaultdict(int, {w.address: info["nonce"]}),
                            chain_id=info.get("chain_id", ""),
                            next_nonce=lambda _a: int(info.get("next_nonce", info["nonce"] + 1)))
    try:
        tx = plan_sweep(w, child.address, int(info.get("balance", 0)), chain)
    except Exception as e:
        print(f"{RD}Cannot build the transfer: {e}{RS}"); return

    print(f"  From    : {w.address}")
    print(f"  To      : {child.address}   (account {n}, wallet file {child_path})")
    print(f"  Moving  : {artoshi_to_str(tx.amount)} ART (fee {artoshi_to_str(tx.fee)} ART)")
    st, resp = _http_json("POST", f"{base}/tx/receive", tx.to_dict())
    if not resp.get("ok"):
        print(f"{RD}❌ TX rejected: {_resp_msg(resp)}{RS}"); return
    print(f"{GR}✅ TX accepted by the node:{RS} {_resp_msg(resp)}")
    print(f"  TX hash : {tx.tx_hash()}")
    print(f"\n  {YL}Use {child.address} from now on (miner payout address, deposits). The old address has now revealed its "
          f"public key: do not receive on it again.{RS}")


def _wait_next_block(base, address, want_nonce, timeout=180):
    """Poll until the sender's confirmed nonce reaches want_nonce."""
    end = time.time() + timeout
    while time.time() < end:
        st, inf = _http_json("GET", f"{base}/address/{address}")
        if st == 200 and inf.get("nonce", 0) >= want_nonce:
            return True
        time.sleep(0.2 if timeout < 1000 else 2)
    return False


def cmd_send_nft(wallet_path, passphrase, to_addr, nft_id, testnet=False, node=None):
    """Sign locally, submit to the RUNNING node (signed nft_transfer tx -> POST /tx/receive).
    --nft accepts one id or several separated by commas."""
    banner(testnet)
    if not wallet_path:
        print(f"{RD}--wallet <file> is required{RS}"); return
    if not to_addr:
        print(f"{RD}--to <address> is required{RS}"); return
    ids = [x.strip() for x in (nft_id or "").split(",") if x.strip()]
    if not ids:
        print(f"{RD}--nft <nft_id>[,<nft_id>...] is required{RS}"); return

    base = _node_url(node, testnet)
    try:
        w = _load_wallet(wallet_path, passphrase)
    except Exception as e:
        print(f"{RD}Failed to load wallet: {e}{RS}"); return

    st, info = _http_json("GET", f"{base}/address/{w.address}")
    if st != 200 or "nonce" not in info:
        print(f"{RD}Cannot reach the node at {base} ({info.get('error', st)}). "
              f"Is it running? Use --node http://host:port{RS}"); return
    from types import SimpleNamespace
    from collections import defaultdict
    chain = SimpleNamespace(account_nonces=defaultdict(int, {w.address: info["nonce"]}),
                            chain_id=info.get("chain_id", ""))
    print(f"  From: {w.address}\n  To  : {to_addr}\n")
    done = 0
    for i, nid in enumerate(ids):
        # a signed on-chain nft_transfer: every node applies it when the block
        # containing it arrives. The mempool holds ONE pending tx per sender, so
        # after the first one we wait for a block before sending the next.
        if i:
            if not _wait_next_block(base, w.address, info["nonce"] + i):
                print(f"  {YL}Stopped: remaining NFTs not sent (no new block yet). "
                      f"Re-run for: {','.join(ids[i:])}{RS}"); break
        st0, inf = _http_json("GET", f"{base}/address/{w.address}")
        tx = w.nft_transfer_tx(SimpleNamespace(
            account_nonces=defaultdict(int, {w.address: inf.get("nonce", info["nonce"])}),
            chain_id=chain.chain_id), to_addr, nid)
        st, resp = _http_json("POST", f"{base}/tx/receive", tx.to_dict())
        if st == 0:
            print(f"{RD}Cannot reach the node at {base} ({resp.get('error')}). "
                  f"Is it running? Use --node http://host:port{RS}"); break
        if resp.get("ok"):
            done += 1
            print(f"  {GR}✅ {nid}{RS}  {_resp_msg(resp)}")
        else:
            print(f"  {RD}❌ {nid}{RS}  {_resp_msg(resp)}")
    print(f"\n  {done}/{len(ids)} NFT transfers submitted (they take effect when "
          f"the next block is mined).")


def build_node_app(port, peer_list, no_mine, testnet=False,
                   attest_wallet=None, passphrase="", payout=""):
    """Set up chain, wallet, P2P network, sync and mining thread, and return
    the Flask `app` object plus the resolved port -- WITHOUT calling
    app.run(). Shared by the dev-server CLI path (cmd_node, below, which
    calls app.run() itself) and wsgi.py (which hands `app` to gunicorn
    instead). Keeping this split is what lets the exact same node code run
    under gunicorn in production."""
    banner(testnet)
    if testnet:
        from artcoin.core.testnet import TestnetConfig
        TestnetConfig.apply()
        port = port or TESTNET_PORT
    else:
        port = port or DEFAULT_PORT

    print(f"  Port    : {port}")
    print(f"  Peers   : {peer_list or 'none'}")
    print(f"  Mining  : {'disabled' if no_mine else 'auto'}")
    print(f"  Testnet : {testnet}\n")

    # Data dir
    data_dir = "testnet_data" if testnet else "data"
    os.makedirs(data_dir, exist_ok=True)
    chain_path = os.path.join(data_dir, "chain.json")
    db_path    = os.path.join(data_dir, "chain.db")

    # Load the chain (SQLite), migrate an old chain.json once, or start fresh
    if os.path.exists(db_path):
        print(f"  Chain loaded: {db_path} (SQLite)")
        chain_ref = [Blockchain.open_db(db_path, testnet=testnet, verify=os.environ.get('ARTCOIN_VERIFY_DB') == '1')]
    elif os.path.exists(chain_path):
        print(f"  Migrating {chain_path} -> {db_path} (one-time)...")
        _bc = Blockchain.load(chain_path, testnet=testnet)
        _bc.attach_store(db_path)
        os.replace(chain_path, chain_path + ".migrated")   # keep as a backup
        print(f"  Migrated {_bc.height + 1} blocks. Old file kept as chain.json.migrated")
        chain_ref = [_bc]
    else:
        chain_ref = [Blockchain.open_db(db_path, testnet=testnet, verify=os.environ.get('ARTCOIN_VERIFY_DB') == '1')]

    peers        = set(peer_list)
    # seeds: ARTCOIN_SEEDS / seeds.txt / the built-in lists join the peers given with --peer (deploy/SEEDS.md)
    from artcoin.network.seeds import load_seeds, seed_warning
    _seeds = load_seeds(testnet, data_dir)
    peers |= set(_seeds)
    _w = seed_warning(sorted(peers), testnet)
    if _w:
        print(f"  {YL}WARNING: {_w}{RS}")
    # Miner wallet -- this used to generate a NEW random wallet
    # every time the node started, so restarting permanently changed the
    # validator/mining identity and previous rewards became unreachable.
    # Now it's saved to data_dir/miner_wallet.json and restored next time.
    wallet_path = os.path.join(data_dir, "miner_wallet.json")
    payout = (payout or os.environ.get("ARTCOIN_PAYOUT", "")).strip()
    if payout:
        # (L6) mine to an address whose key is NOT on this server (a cold wallet / a rotated account): a compromised node
        # then cannot spend the block rewards. Only the address is needed to build blocks.
        from artcoin.core.security import is_valid_address
        if not is_valid_address(payout):
            print(f"{RD}--payout / ARTCOIN_PAYOUT is not a valid ART1 address: {payout}{RS}"); raise SystemExit(1)
        from types import SimpleNamespace
        miner_w = SimpleNamespace(address=payout)
        print(f"  Mining rewards go to {payout} (no key on this node)")
    elif os.path.exists(wallet_path):
        miner_w = Wallet.load(wallet_path)
        print(f"  Miner wallet restored: {miner_w.address}")
    elif no_mine:
        # A node that never mines (the central server) has no use for a miner
        # wallet: keep a throw-away in memory only -- nothing saved, and above all
        # no seed phrase printed into the service log / journald.
        miner_w = Wallet("NoMine")
        print("  Mining disabled: no miner wallet is created or stored on this node")
    else:
        miner_w = Wallet("NodeMiner")
        miner_w.save(wallet_path)
        try: os.chmod(wallet_path, 0o600)
        except OSError: pass
        print(f"  New miner wallet created: {miner_w.address}")
        # the seed phrase is NOT printed: stdout ends up in service logs / journald (audit)
        print(f"  ⚠️  The seed phrase is in {wallet_path} (mode 600). Back it up from there; it is not written to the log.")
        print(f"  ⚠️  This is a HOT wallet on the server: prefer --payout <your cold ART1 address> (or ARTCOIN_PAYOUT) for mainnet.")
    miner_obj    = ArtMiner(miner_w.address, verbose=False)
    mining_state = {"active": False}

    from artcoin.network.node import create_node
    app, p2p_net, syncer, sync_fn, mining_loop = create_node(
        chain_ref, peers, miner_w, miner_obj, mining_state,
        testnet=testnet, port=port)

    if peers:
        print("Syncing peers...")
        time.sleep(0.5)
    # always: a node started without peers (the seed) is dialled BY others and must still ask them for their blocks
    # every few seconds. Testnet: the seed asked only once per connection, kept a stale "block 499" for its only
    # peer and mined its own fork while that peer was 70 blocks ahead.
    sync_fn()

    if not no_mine:
        mining_state["_start"]()       # the miner waits until this node has the network's chain (network/sync.py MiningGate)
        print("Mining started (waits until the node is synced)...")

    # Validator node: sign every block this validator can still be paid for.
    if attest_wallet:
        from artcoin.network.node import run_attest_loop
        try:
            vw = _load_wallet(attest_wallet, passphrase)
        except Exception as e:
            print(f"{RD}Cannot load --attest-wallet: {e}{RS}"); raise SystemExit(1)
        from artcoin.validator.guard import AttestGuard
        guard = AttestGuard(os.path.abspath(attest_wallet) + ".attest_guard.json")   # remembers what was signed (slashing)
        threading.Thread(target=run_attest_loop,
                         args=(chain_ref, [vw], {"active": True}),
                         kwargs={"relay": p2p_net.broadcast_attestation, "guard": guard}, daemon=True).start()
        from artcoin.network.node import run_ilock_loop
        threading.Thread(target=run_ilock_loop,
                         args=(chain_ref, [vw], {"active": True}),
                         kwargs={"relay": p2p_net.broadcast_ilock, "guard": guard}, daemon=True).start()
        print(f"  Validator node: attesting blocks and locking payments as {vw.address}")

    # P2P server
    p2p_net.start_server()

    # Persistence: every block is appended to chain.db inside submit_block()
    # and the chainstate snapshot is refreshed every SNAPSHOT_INTERVAL blocks.
    # On a clean exit (Ctrl+C / SIGTERM) write the snapshot once more; after a
    # crash the few blocks since the last snapshot are replayed on startup.
    import atexit
    def _flush_on_exit():
        try:
            chain_ref[0].flush_state()
            print(f"  💾 State saved: block #{chain_ref[0].height}")
        except Exception: pass
    atexit.register(_flush_on_exit)

    print(f"\n  {BD}Web Explorer : http://localhost:{port}/{RS}")
    print(f"  API Stats    : http://localhost:{port}/stats")
    print(f"  P2P Port     : {port+1000}\n")
    from artcoin.version import VERSION, watch_releases
    _net = "testnet" if testnet else "mainnet"
    print(f"  ArtCoin {VERSION} \u00b7 {_net} \u00b7 block {chain_ref[0].height:,}\n", flush=True)
    watch_releases(_net, lambda: chain_ref[0].height, say=lambda s: print(s, flush=True))
    if no_mine and peers:
        from artcoin.network.sync import report_sync
        threading.Thread(target=report_sync, args=(chain_ref, p2p_net), daemon=True).start()

    return app, port


def cmd_node(port, peer_list, no_mine, testnet=False, host="127.0.0.1",
             attest_wallet=None, passphrase="", payout=""):
    # SIGTERM (systemd / docker stop) -> normal interpreter exit so atexit runs
    import signal
    try: signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    except ValueError: pass
    app, port = build_node_app(port, peer_list, no_mine, testnet=testnet,
                               attest_wallet=attest_wallet, passphrase=passphrase, payout=payout)
    # Dev-server only path -- production deploys use wsgi.py + gunicorn
    # instead (see deploy/DEPLOY.md), which skips this call entirely.
    app.run(host=host, port=port, debug=False, use_reloader=False)


def main():
    p = argparse.ArgumentParser(description="ArtCoin")
    p.add_argument("command", nargs="?", default="demo",
                   choices=["demo","wallet","mine","score","node",
                            "explorer","testnet","test","send","send-nft","rotate"])
    p.add_argument("extra",    nargs="*")
    p.add_argument("--port",   type=int, default=0)
    p.add_argument("--peer",   action="append", default=[])
    p.add_argument("--no-mine",action="store_true")
    p.add_argument("--testnet",action="store_true")
    p.add_argument("--wallet",     default=None, help="Sender's wallet JSON file")
    p.add_argument("--attest-wallet", default=None, dest="attest_wallet",
                   help="node: run as a validator node -- this validator wallet signs every "
                        "block (attestation) so it earns its share of the validator pool")
    p.add_argument("--passphrase", default="",   help="Passphrase for an encrypted wallet (discouraged: visible in shell history; "
                   "you are asked for it, or set ARTCOIN_PASSPHRASE)")
    p.add_argument("--payout", default="", help="node: mine to this ART1 address (its key stays OFF the server; "
                   "or set ARTCOIN_PAYOUT). Without it a hot miner wallet is kept in data/miner_wallet.json")
    p.add_argument("--signal", default="", help="node: governance proposal ids (16-hex prefix, comma separated) this miner "
                   "signals for in its coinbase (or set ARTCOIN_SIGNAL); docs/28-governance.md")
    p.add_argument("--no-encrypt", action="store_true", dest="no_encrypt",
                   help="wallet: write a PLAINTEXT wallet file (not recommended; the default is encrypted)")
    p.add_argument("--to",         default=None, help="Recipient address")
    p.add_argument("--amount",     type=float, default=None, help="ART amount (send)")
    p.add_argument("--fee",        type=float, default=None, help="TX fee, ART (optional)")
    p.add_argument("--memo",       default="",   help="TX memo (optional)")
    p.add_argument("--host",       default="127.0.0.1", help="Interface the REST API binds to "
                   "(default 127.0.0.1 = this machine only; use 0.0.0.0 to expose it)")
    p.add_argument("--nft",        default=None, help="NFT id, or several separated by commas (send-nft)")
    p.add_argument("--node",       default=None, help="Node URL for send/send-nft/rotate "
                   "(default: http://localhost:5001 with --testnet, else :5000)")
    p.add_argument("--words",      type=int, choices=[12, 24], default=12,
                   help="wallet: seed phrase length. 24 words = 256-bit seed (recommended for long-term holdings)")
    p.add_argument("--account",    type=int, default=None,
                   help="rotate: the account index of the seed to move the funds to (default: this wallet's account + 1)")
    p.add_argument("--force",      action="store_true",
                   help="rotate: also rotate a registered validator wallet (the validator identity stays on the OLD address)")
    args = p.parse_args()
    if args.signal:
        os.environ["ARTCOIN_SIGNAL"] = args.signal        # read by Blockchain.coinbase_signal_memo() for every new candidate

    testnet = args.testnet or args.command == "testnet"

    cmds = {
        "demo":     lambda: cmd_demo(testnet),
        "wallet":   lambda: cmd_wallet(args.extra[0] if args.extra else None, args.words,
                                       encrypt=not args.no_encrypt, passphrase=args.passphrase),
        "mine":     lambda: cmd_mine(testnet),
        "explorer": cmd_explorer,
        "score":    lambda: cmd_score(" ".join(args.extra) or "artcoin"),
        "node":     lambda: cmd_node(args.port, args.peer, args.no_mine, testnet, args.host,
                                     args.attest_wallet, args.passphrase, args.payout),
        "testnet":  lambda: cmd_node(args.port or TESTNET_PORT,
                                     args.peer, args.no_mine, True,
                                     attest_wallet=args.attest_wallet,
                                     passphrase=args.passphrase, payout=args.payout),
        "test":     lambda: __import__("subprocess").run(
            [sys.executable, "run_tests.py"],
            cwd=os.path.dirname(os.path.abspath(__file__))),
        "send":     lambda: cmd_send(args.wallet, args.passphrase, args.to,
                                     args.amount, args.fee, args.memo, testnet,
                                     args.node),
        "send-nft": lambda: cmd_send_nft(args.wallet, args.passphrase, args.to,
                                         args.nft, testnet, args.node),
        "rotate":   lambda: cmd_rotate(args.wallet, args.passphrase, args.account, args.force, testnet, args.node),
    }
    cmds[args.command]()


if __name__ == "__main__":
    main()
