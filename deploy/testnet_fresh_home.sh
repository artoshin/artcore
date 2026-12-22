#!/usr/bin/env bash
# testnet_fresh_home.sh -- reinstall the testnet nodes of a home Ubuntu machine from scratch (code + empty chains),
# keeping only the wallets. Every node then runs the ONE copy of the code in ~/artcoin (no copies under run/).
#
#   CONFIRM=WIPE bash testnet_fresh_home.sh <artcore source zip>
#
# Keeps:    ~/artcoin/wallets (moved aside first, put back after)
# Removes:  everything else in ~/artcoin (old code, run/nodeN chains and code copies, logs, venv), the tmux sessions art-*
# Creates:  ~/artcoin (code + venv), run/node1..3 (empty), logs/, run/start-node.sh N, run/start-val.sh N
#           node N: REST 500N, P2P 600N, mines to wallets/minerN.json, node 1 peers with the seed, 2 and 3 with node 1 too
set -euo pipefail
ZIP="${1:?usage: CONFIRM=WIPE bash testnet_fresh_home.sh <artcore zip>}"
A="$HOME/artcoin"
SEED="${SEED:-seed1.artcoin.network:5001}"
[ "${CONFIRM:-}" = WIPE ] || { echo "this DELETES ~/artcoin except the wallets. Run: CONFIRM=WIPE bash $0 $*" >&2; exit 1; }
[ -f "$ZIP" ] || { echo "zip not found: $ZIP" >&2; exit 1; }
unzip -l "$ZIP" | grep '/cli.py$' >/dev/null || { echo "$ZIP is not an ArtCoin source zip" >&2; exit 1; }

echo "== 1/5 stop the nodes and validators"
for s in $(tmux ls -F '#S' 2>/dev/null | grep '^art-' || true); do tmux kill-session -t "$s"; done
sleep 3

echo "== 2/5 wallets aside, old install out"
KEEP="$HOME/artcoin_wallets_keep"
if [ -d "$A/wallets" ]; then
    rm -rf "$KEEP"; cp -a "$A/wallets" "$KEEP"
    n=$(find "$KEEP" -name '*.json' | wc -l); echo "  kept $n wallet file(s) in $KEEP"
fi
rm -rf "$A"

echo "== 3/5 code + venv"
T="$(mktemp -d)"; unzip -q "$ZIP" -d "$T"
SRC="$(dirname "$(find "$T" -maxdepth 2 -name cli.py | head -n 1)")"
mkdir -p "$A"; cp -a "$SRC"/. "$A"/; rm -rf "$T"
python3 -m venv "$A/venv"
"$A/venv/bin/pip" install -q --upgrade pip
if [ -f "$A/requirements.lock" ]; then "$A/venv/bin/pip" install -q --require-hashes -r "$A/requirements.lock"
else "$A/venv/bin/pip" install -q -r "$A/requirements.txt"; fi
[ -d "$KEEP" ] && { cp -a "$KEEP" "$A/wallets"; chmod 700 "$A/wallets"; }

echo "== 4/5 run scripts"
mkdir -p "$A/run/node1" "$A/run/node2" "$A/run/node3" "$A/logs"
cat > "$A/run/start-node.sh" <<SH
#!/bin/bash
# start-node.sh N : node N, REST port 500N, P2P 600N, mines to wallets/minerN.json; chain in run/nodeN/testnet_data
N="\$1"; A="\$HOME/artcoin"
ADDR=\$("\$A/venv/bin/python" -c "import json,sys;print(json.load(open(sys.argv[1]))['address'])" "\$A/wallets/miner\$N.json") || exit 1
PEERS="--peer $SEED"; [ "\$N" != 1 ] && PEERS="\$PEERS --peer localhost:5001"
cd "\$A/run/node\$N" && "\$A/venv/bin/python" -u "\$A/cli.py" node --testnet --port "500\$N" \$PEERS --payout "\$ADDR" 2>&1 | tee -a "\$A/logs/node\$N.log"
SH
cat > "$A/run/start-val.sh" <<'SH'
#!/bin/bash
# start-val.sh N : attest with wallets/minerN.json against node N (never run the same wallet on two machines)
N="$1"; A="$HOME/artcoin"
cd "$A" && "$A/venv/bin/python" -u -m artcoin.validator.standalone attest --wallet "$A/wallets/miner$N.json" \
    --node "http://localhost:500$N" 2>&1 | tee -a "$A/logs/val$N.log"
SH
chmod +x "$A/run/start-node.sh" "$A/run/start-val.sh"

echo "== 5/5 check"
grep -E '^RULES_VERSION' "$A/artcoin/core/constants.py"
ls "$A/wallets" 2>/dev/null || echo "  (no wallets yet: create them with python $A/artcoin/miner/standalone.py --new --wallet $A/wallets/minerN.json; a miner alone can use --address ART1... instead)"
echo
echo "Start node N:      cd $A/run && tmux new -d -s art-nodeN \"./start-node.sh N\""
echo "Start validator N: cd $A/run && tmux new -d -s art-valN \"./start-val.sh N\"   (after it is registered)"
