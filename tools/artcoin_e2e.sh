#!/usr/bin/env bash
# artcoin_e2e.sh -- end-to-end checks of a RUNNING testnet node (rules v10): network, mining, validators,
# activation gates, ArtNames (prices, fee split, primary, resolve, sale), ArtNFT sale, tokens, collections,
# public and allowlist mints, marketplace, order book, AMM, vaults (vesting, HTLC, multisig), REST and a
# second node (the seed) for consistency.
#
#   cd ~/artcoin && bash tools/artcoin_e2e.sh [section ...]
#
# Sections: net mining validators gates multisend names artnft tokens nft launch allowlist market amm
#           vesting htlc msig rest consensus          (default: all of them; each waits for its activation height)
# Needs:    wallets/miner1.json, miner2.json, miner3.json and a synced node on :5001.
# Env:      ARTCOIN_NODE (http://localhost:5001)  SEED (https://seed1.artcoin.network)  WALLETS (~/artcoin/wallets)
# Cost:     moves ART between your three wallets, ~15 ART of name fees, small test pools. Testnet only.
# Exit:     0 = no FAIL.

ART_DIR="${ART_DIR:-$HOME/artcoin}"
PY="${PY:-$ART_DIR/venv/bin/python}"
WALLETS="${WALLETS:-$ART_DIR/wallets}"
export ARTCOIN_NODE="${ARTCOIN_NODE:-http://localhost:5001}"
SEED="${SEED:-https://seed1.artcoin.network}"
WORK="${WORK:-/tmp/artcoin_e2e.$$}"
TAG="$(date +%H%M%S)"

PASS=0; FAIL=0; SKIP=0; LAST=""

# ---------------------------------------------------------------- helpers

aa() { ( cd "$ART_DIR" && "$PY" -m artcoin.assets_cli "$@" ); }
by() { local w="$1"; shift; ARTCOIN_WALLET="$WALLETS/$w.json" aa "$@"; }
# The node stops dry-running an address's actions for a minute after ACTION_FAIL_LIMIT refusals (anti-spam):
# the negative tests trigger that, so wait the minute out and send again.
run() {
  LAST="$("$@" 2>&1)"
  if grep -q 'Too many rejected actions' <<<"$LAST"; then
    note "anti-spam pause for this wallet (too many refusals in a minute): waiting 61 s"
    sleep 61; LAST="$("$@" 2>&1)"
  fi
}

sect() { printf '\n== %s ==\n' "$1"; }
ok()   { PASS=$((PASS+1)); printf '  \033[32mPASS\033[0m  %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m  %s\n' "$1"; [ -n "${2:-}" ] && printf '        %s\n' "$2"; return 0; }
skip() { SKIP=$((SKIP+1)); printf '  SKIP  %s\n' "$1"; }
note() { printf '  ....  %s\n' "$1"; }

expect_ok() {
  local d="$1"; shift; run "$@"
  if grep -q 'confirmed in block' <<<"$LAST"; then ok "$d"; return 0; fi
  bad "$d" "$(tail -n 2 <<<"$LAST" | tr '\n' ' ' | cut -c1-200)"; return 1
}
expect_refused() {
  local d="$1"; shift; run "$@"
  if grep -q 'confirmed in block' <<<"$LAST"; then bad "$d (expected a refusal, but it confirmed)"; return 1; fi
  if grep -q 'usage:' <<<"$LAST"; then bad "$d (argument error in the test itself)" "$(tail -n 1 <<<"$LAST")"; return 1; fi
  if grep -qE 'Traceback|KeyError|Expecting value|API error' <<<"$LAST"; then
    bad "$d (the tool or a REST read crashed; not a chain refusal)" "$(grep -E 'Error|error' <<<"$LAST" | head -n2 | tr '\n' ' ' | cut -c1-200)"; return 1
  fi
  if grep -qiE 'REFUSED|error:|invalid|reserved|has no public mint' <<<"$LAST"; then
    ok "$d  <- $(grep -iE 'REFUSED|error:|invalid|reserved|has no public mint' <<<"$LAST" | head -n1 | cut -c1-80)"; return 0
  fi
  bad "$d (no refusal text)" "$(tail -n 2 <<<"$LAST" | tr '\n' ' ' | cut -c1-200)"; return 1
}
# refused with a specific text
expect_refused_with() {
  local d="$1" pat="$2"; shift 2; run "$@"
  if grep -qE -- "$pat" <<<"$LAST"; then ok "$d  <- $(grep -oE -- "$pat" <<<"$LAST" | head -n1)"; return 0; fi
  bad "$d (wanted /$pat/)" "$(tail -n 2 <<<"$LAST" | tr '\n' ' ' | cut -c1-200)"; return 1
}

tid() { awk '/^tx: /{print substr($2,1,16); exit}' <<<"$LAST"; }
conf_block() { grep -o 'confirmed in block [0-9]*' <<<"$LAST" | grep -o '[0-9]*$' | head -n1; }

jkey() {   # jkey URL key  -> first value of "key" anywhere in the JSON
  curl -s "$1" | python3 -c '
import json, sys
def find(o, k):
    if isinstance(o, dict):
        if k in o: return o[k]
        for v in o.values():
            r = find(v, k)
            if r is not None: return r
    elif isinstance(o, list):
        for v in o:
            r = find(v, k)
            if r is not None: return r
    return None
try: d = json.load(sys.stdin)
except Exception: sys.exit(0)
v = find(d, sys.argv[1]); print("" if v is None else v)' "$2"
}
code() { curl -s -o /dev/null -w '%{http_code}' "$1"; }
isjson() { curl -s "$1" | python3 -c 'import json,sys;json.load(sys.stdin)' >/dev/null 2>&1; }
h() { curl -s "${1:-$ARTCOIN_NODE}/stats" | python3 -c 'import json,sys;print(json.load(sys.stdin)["height"])' 2>/dev/null; }
addr() { "$PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["address"])' "$WALLETS/$1.json" 2>/dev/null; }
bal() { jkey "$ARTCOIN_NODE/address/$1" balance; }
wait_h() { local t="$1" n=0 cur; while :; do cur=$(h); [ -n "$cur" ] && [ "$cur" -ge "$t" ] && return 0; n=$((n+1)); [ "$n" -gt 600 ] && return 1; sleep 3; done; }
expect_has() { local body; body="$(curl -s "$2")"; if grep -qE -- "$3" <<<"$body"; then ok "$1"; else bad "$1" "GET $2 lacks /$3/ -> $(tr -d '\n' <<<"$body" | cut -c1-140)"; fi; }
expect_eq() { if [ "$2" = "$3" ]; then ok "$1 ($2)"; else bad "$1" "got '$2', expected '$3'"; fi; }
rname() { printf '%s%s' "$1" "$(tr -dc 'a-z0-9' </dev/urandom | head -c "$2")"; }

# is the section active at the next block? (else SKIP with the height)
active() {   # active NAME HEIGHT
  local cur; cur=$(h)
  if [ $((cur + 1)) -ge "$2" ]; then return 0; fi
  skip "$1: active from block $2 (now $cur)"; return 1
}

# ---------------------------------------------------------------- sections

t_preflight() {
  sect "preflight"
  mkdir -p "$WORK"
  if ! curl -sf "$ARTCOIN_NODE/stats" >/dev/null; then echo "  node $ARTCOIN_NODE is not reachable"; exit 2; fi
  A1=$(addr miner1); A2=$(addr miner2); A3=$(addr miner3)
  if [ -z "$A1" ] || [ -z "$A2" ] || [ -z "$A3" ]; then echo "  cannot read the three wallet addresses in $WALLETS"; exit 2; fi
  H_ASSETS=$(jkey "$ARTCOIN_NODE/assets/params" ASSETS_ACTIVATION_HEIGHT); H_ASSETS=${H_ASSETS:-1100}
  H_NAMES=$(jkey "$ARTCOIN_NODE/assets/params" ARTNAMES_ACTIVATION_HEIGHT); H_NAMES=${H_NAMES:-330}
  H_NFT=$(jkey "$ARTCOIN_NODE/assets/params" ARTNFT_TRANSFER_HEIGHT); H_NFT=${H_NFT:-660}
  GRANTS=$(jkey "$ARTCOIN_NODE/assets/params" GRANTS_ADDRESS)
  note "height $(h); ArtNames from $H_NAMES, ArtNFT sale from $H_NFT, tokens/NFT/vaults from $H_ASSETS"
  [ -n "$GRANTS" ] && note "grants address ${GRANTS:0:20}... ($( [ "$GRANTS" = "$A3" ] && echo miner3 || echo 'not one of your wallets'))"
  local b; b=$(bal "$A1")
  if [ -n "$b" ] && [ "$b" -ge 5000000000 ] 2>/dev/null; then ok "miner1 has $((b/100000000)) ART"
  else bad "miner1 needs at least 50 ART (has ${b:-?} artoshi)"; exit 2; fi
}

t_net() {
  sect "network: this node vs the seed ($SEED)"
  if ! curl -sf "$SEED/stats" >/dev/null; then skip "seed not reachable"; return; fi
  local a b x y
  for _ in 1 2 3 4 5; do
    a=$(h); b=$(h "$SEED")
    [ -n "$a" ] && [ -n "$b" ] && [ "${a#-}" -ge 0 ] && break; sleep 2
  done
  local d=$((a > b ? a - b : b - a))
  if [ "$d" -le 2 ]; then ok "heights close (node $a, seed $b)"; else bad "heights differ by $d (node $a, seed $b)"; fi
  local m=$((a < b ? a : b))
  x=$(jkey "$ARTCOIN_NODE/block/$m" hash); y=$(jkey "$SEED/block/$m" hash)
  expect_eq "same block hash at height $m" "${x:0:16}" "${y:0:16}"
  x=$(jkey "$ARTCOIN_NODE/block/1" hash); y=$(jkey "$SEED/block/1" hash)
  expect_eq "same block 1 (same chain since genesis)" "${x:0:16}" "${y:0:16}"
  if [ -f "$ART_DIR/tools/testnet_check.py" ]; then
    run "$PY" "$ART_DIR/tools/testnet_check.py" --p2p "$(sed -E 's#^https?://##; s#[:/].*##' <<<"$SEED"):6001" --rest "$ARTCOIN_NODE"
    if [ $? -eq 0 ]; then ok "testnet_check.py: P2P handshake, chain id and params hash agree"
    else bad "testnet_check.py reports a problem" "$(tail -n 3 <<<"$LAST" | tr '\n' ' ' | cut -c1-200)"; fi
  fi
}

t_mining() {
  sect "mining (last 100 blocks)"
  local top; top=$(h)
  "$PY" - "$ARTCOIN_NODE" "$top" "$A1" <<'PYEOF'
import json, sys, urllib.request
base, top, a1 = sys.argv[1], int(sys.argv[2]), sys.argv[3]
get = lambda p: json.load(urllib.request.urlopen(base + p, timeout=10))
lo = max(1, top - 99)
bl = [get(f"/block/{n}") for n in range(lo, top + 1)]
from collections import Counter
c = Counter(b["miner"] for b in bl)
for m, n in c.most_common():
    print(f"  ....  {n:3d} blocks  {m[:22]}...{'  (miner1)' if m == a1 else ''}")
ts = [b["timestamp"] for b in bl]
if len(ts) > 1:
    print(f"  ....  average block time {(ts[-1] - ts[0]) / (len(ts) - 1):.1f} s over {len(ts)} blocks")
sys.exit(0 if c else 1)
PYEOF
  [ $? -eq 0 ] && ok "blocks readable, miners counted" || bad "could not read recent blocks"
}

t_validators() {
  sect "validators"
  local n; n=$(jkey "$ARTCOIN_NODE/stats" active_validators)
  note "active validators: ${n:-?}, phase: $(jkey "$ARTCOIN_NODE/stats" validator_phase)"
  if [ "$(code "$ARTCOIN_NODE/validators")" = 200 ]; then ok "GET /validators"; else bad "GET /validators"; fi
  local w
  for w in miner1 miner2 miner3; do
    run "$PY" -m artcoin.validator.standalone status --wallet "$WALLETS/$w.json" --node "$ARTCOIN_NODE"
    note "$w: $(grep -iE 'registered|stake|NFT|balance|status' <<<"$LAST" | head -n2 | tr -s ' ' | tr '\n' ' ' | cut -c1-110)"
  done
}

t_gates() {
  sect "activation gates (only before each height)"
  local cur; cur=$(h); local any=0
  if [ $((cur + 1)) -lt "$H_NAMES" ]; then any=1
    expect_refused_with "ArtName before block $H_NAMES refused" "not active before block|before block" by miner2 --wait name-register "$(rname g 9)" 1
  fi
  if [ $((cur + 1)) -lt "$H_NFT" ]; then any=1
    local nft; nft=$(jkey "$ARTCOIN_NODE/nfts?owner=$A1" nft_id); [ -z "$nft" ] && nft=$(jkey "$ARTCOIN_NODE/nfts?owner=$A1" id)
    if [ -n "$nft" ]; then expect_refused_with "ArtNFT listing before block $H_NFT refused" "before block" by miner1 --wait list-nft "$nft" 5
    else skip "no ArtNFT of miner1 found"; fi
  fi
  if [ $((cur + 1)) -lt "$H_ASSETS" ]; then any=1
    expect_refused_with "token before block $H_ASSETS refused" "not active before block|before block" by miner1 --wait token-create "Early" EARLY --supply 1
    expect_refused_with "vault before block $H_ASSETS refused" "not active before block|before block" by miner1 --wait lock-create "$A2" 1 --start $((cur+5)) --end $((cur+10))
  fi
  [ "$any" = 1 ] || note "every phase is already active; nothing to gate"
}

t_multisend() {
  sect "art_multisend (active from block 1)"
  local b w
  for w in "miner2:$A2" "miner3:$A3"; do
    b=$(bal "${w#*:}")
    if [ -n "$b" ] && [ "$b" -ge 4000000000 ] 2>/dev/null; then ok "${w%%:*} has $((b/100000000)) ART"
    else
      printf '%s 50\n' "${w#*:}" > "$WORK/fund.txt"
      expect_ok "fund ${w%%:*} with 50 ART" by miner1 --wait multisend-art "$WORK/fund.txt"
    fi
  done
  local b2 b3; b2=$(bal "$A2"); b3=$(bal "$A3")
  printf '%s 0.1\n%s 0.2\n' "$A2" "$A3" > "$WORK/ms.txt"
  expect_ok "one transaction pays two addresses" by miner1 --wait multisend-art "$WORK/ms.txt"
  expect_eq "miner2 received exactly 0.1" "$(( $(bal "$A2") - b2 ))" "10000000"
  expect_eq "miner3 received exactly 0.2" "$(( $(bal "$A3") - b3 ))" "20000000"
  printf '%s 0\n' "$A2" > "$WORK/ms0.txt"
  expect_refused "zero amount refused" by miner1 --wait multisend-art "$WORK/ms0.txt"
}

t_names() {
  sect "ArtNames"
  active "ArtNames" "$H_NAMES" || return
  local n3 n4 n5 n6
  n3=$(rname q 2); n4=$(rname q 3); n5=$(rname q 4); n6=$(rname q 9)
  expect_eq "price of a 3-character name" "$(jkey "$ARTCOIN_NODE/name/$n3" yearly_price)" "1000000000"
  expect_eq "price of a 4-character name" "$(jkey "$ARTCOIN_NODE/name/$n4" yearly_price)" "700000000"
  expect_eq "price of a 5-character name" "$(jkey "$ARTCOIN_NODE/name/$n5" yearly_price)" "500000000"
  expect_eq "price of a 10-character name" "$(jkey "$ARTCOIN_NODE/name/$n6" yearly_price)" "300000000"
  expect_refused "2-character name refused" by miner2 --wait name-register ab 1
  expect_refused "name ending in a dash refused" by miner2 --wait name-register bad- 1
  expect_refused "11 years refused (max 10)" by miner2 --wait name-register "$n6" 11

  NM=$(rname t"$TAG" 3)
  local g0; [ -n "$GRANTS" ] && g0=$(bal "$GRANTS")
  expect_ok "miner2 registers $NM.art for 1 year (3 ART)" by miner2 --wait name-register "$NM" 1 || return
  if [ -n "$GRANTS" ] && [ "$GRANTS" = "$A3" ]; then
    expect_eq "12% of the fee went to the grants address (miner3)" "$(( $(bal "$GRANTS") - g0 ))" "36000000"
  else skip "grants share check (the grants address is not one of your idle wallets)"; fi
  expect_has "owner is miner2, status active" "$ARTCOIN_NODE/name/$NM" "\"owner\": *\"$A2\""
  expect_refused "registering a taken name refused" by miner3 --wait name-register "$NM" 1
  expect_refused "non-owner cannot set it as primary" by miner1 --wait name-primary "$NM"
  expect_refused "non-owner cannot transfer it" by miner1 --wait name-transfer "$NM" "$A1"
  expect_ok "miner2 sets $NM.art as primary" by miner2 --wait name-primary "$NM"
  expect_has "primary of miner2 is $NM.art" "$ARTCOIN_NODE/name/primary/$A2" "\"primary\": *\"$NM"
  expect_has "/address shows the primary name" "$ARTCOIN_NODE/address/$A2" "$NM"
  expect_has "$NM.art resolves to miner2" "$ARTCOIN_NODE/name/resolve/$NM.art" "$A2"
  local b2; b2=$(bal "$A2")
  printf '%s.art 0.5\n' "$NM" > "$WORK/toname.txt"
  expect_ok "pay 0.5 ART to $NM.art" by miner1 --wait multisend-art "$WORK/toname.txt"
  expect_eq "miner2 received the payment sent to the name" "$(( $(bal "$A2") - b2 ))" "50000000"
  local e0; e0=$(jkey "$ARTCOIN_NODE/name/$NM" expires)
  expect_ok "anybody may renew (miner1 renews 1 year)" by miner1 --wait name-renew "$NM" 1
  expect_eq "expiry moved by one year (52,560 blocks)" "$(( $(jkey "$ARTCOIN_NODE/name/$NM" expires) - e0 ))" "52560"
  expect_ok "list $NM.art for 1 ART" by miner2 --wait list-name "$NM" 1 --expires $(( $(h) + 2000 )) && local L=$(tid)
  expect_has "listed name is for_sale" "$ARTCOIN_NODE/name/$NM" 'for_sale'
  [ "$(code "$ARTCOIN_NODE/name/resolve/$NM.art")" = 404 ] && ok "a name for sale does not resolve" || bad "a name for sale still resolves"
  if [ -n "${L:-}" ]; then
    expect_ok "miner3 buys the name" by miner3 --wait buy "$L"
    expect_has "miner3 owns $NM.art" "$ARTCOIN_NODE/name/$NM" "\"owner\": *\"$A3\""
    expect_ok "miner3 sets it as primary" by miner3 --wait name-primary "$NM"
    expect_has "primary of miner3 is $NM.art" "$ARTCOIN_NODE/name/primary/$A3" "$NM"
    expect_ok "miner3 transfers it back to miner2" by miner3 --wait name-transfer "$NM" "$A2"
    expect_has "the old owner's primary is cleared" "$ARTCOIN_NODE/name/primary/$A3" '"primary": *null'
  fi
  expect_has "/names?owner=miner2 lists $NM" "$ARTCOIN_NODE/names?owner=$A2" "$NM"
  note "see it on the explorer: address $A2"
}

t_artnft() {
  sect "ArtNFT sale"
  active "ArtNFT sale" "$H_NFT" || return
  local nft; nft=$(jkey "$ARTCOIN_NODE/nfts?owner=$A1" nft_id); [ -z "$nft" ] && nft=$(jkey "$ARTCOIN_NODE/nfts?owner=$A1" id)
  [ -n "$nft" ] || { skip "no ArtNFT of miner1 found"; return; }
  run by miner1 --wait list-nft "$nft" 12
  if grep -q 'confirmed in block' <<<"$LAST"; then
    ok "ArtNFT listed for 12 ART"; local LN; LN=$(tid)
    expect_refused "listed ArtNFT cannot be listed twice" by miner1 --wait list-nft "$nft" 12
    expect_ok "cancel the ArtNFT listing" by miner1 --wait listing-cancel "$LN"
  else note "list-nft refused (an ArtNFT locked by a validator stake cannot be sold): $(tail -n 1 <<<"$LAST" | cut -c1-90)"; fi
  run by miner1 --wait auction-nft "$nft" 5 20
  if grep -q 'confirmed in block' <<<"$LAST"; then
    ok "ArtNFT auction created"; local AU; AU=$(tid)
    expect_ok "auction without bids cancelled" by miner1 --wait auction-cancel "$AU"
  else note "auction-nft refused: $(tail -n 1 <<<"$LAST" | cut -c1-90)"; fi
}

t_tokens() {
  sect "fungible tokens"
  active "tokens" "$H_ASSETS" || return
  expect_ok "create fixed-supply token (1,000,000, 8 decimals)" by miner1 --wait token-create "Test Gold" "TG$TAG" --decimals 8 --supply 1000000 && TOK=$(tid)
  [ -n "${TOK:-}" ] || { skip "token not created, skipping the rest"; return; }
  expect_has "supply recorded in smallest units" "$ARTCOIN_NODE/token/$TOK" "100000000000000"
  expect_refused "lowercase symbol rejected" by miner1 --wait token-create "Bad Sym" gold --supply 10
  expect_refused "reserved symbol BTC rejected" by miner1 --wait token-create "Fake Bitcoin" BTC --supply 10
  expect_refused "fixed token with max_supply != supply rejected" by miner1 --wait token-create "Odd" ODD --supply 10 --max-supply 20
  expect_ok "transfer 2500.5 to miner2" by miner1 --wait token-transfer "$TOK" "$A2" 2500.5
  expect_refused "sending more than the balance is refused" by miner2 --wait token-transfer "$TOK" "$A3" 999999
  printf '%s 100\n%s 250.5\n' "$A2" "$A3" > "$WORK/air.txt"
  expect_ok "multisend to two addresses" by miner1 --wait multisend "$TOK" "$WORK/air.txt"
  expect_has "miner3 holds the token" "$ARTCOIN_NODE/assets/address/$A3" "$TOK"
  [ -n "${NM:-}" ] && expect_ok "send tokens to a name ($NM.art)" by miner1 --wait token-transfer "$TOK" "$NM.art" 1
  expect_ok "burn 100 tokens" by miner1 --wait token-burn "$TOK" 100
  expect_has "supply fell by exactly 100" "$ARTCOIN_NODE/token/$TOK" "$(python3 -c 'print(999900*10**8)')"
  expect_ok "create mintable token (supply 0, max 1000, 0 decimals)" by miner1 --wait token-create "Mint Test" "MT$TAG" --decimals 0 --supply 0 --mintable --max-supply 1000 && MT=$(tid)
  if [ -n "${MT:-}" ]; then
    expect_ok "creator mints 600" by miner1 --wait token-mint "$MT" "$A2" 600
    expect_refused "non-creator mint refused" by miner2 --wait token-mint "$MT" "$A2" 1
    expect_refused "mint past max_supply refused" by miner1 --wait token-mint "$MT" "$A2" 500
    expect_ok "mint exactly up to the ceiling (400)" by miner1 --wait token-mint "$MT" "$A2" 400
    expect_refused "ceiling reached, one more refused" by miner1 --wait token-mint "$MT" "$A2" 1
  fi
  expect_refused "minting a fixed-supply token refused" by miner1 --wait token-mint "$TOK" "$A2" 1
}

t_nft() {
  sect "NFT collections and items"
  active "collections" "$H_ASSETS" || return
  expect_ok "create collection (max 5, royalty 5%)" by miner1 --wait collection-create "Test Cats" TCAT --max-supply 5 --royalty-bps 500 --base-uri ipfs://bafytest/ && COL=$(tid)
  [ -n "${COL:-}" ] || { skip "collection not created, skipping the rest"; return; }
  expect_refused "royalty above 10% refused" by miner1 --wait collection-create "Greedy" GRDY --royalty-bps 1500
  expect_ok "creator mints item 1 to miner1" by miner1 --wait item-mint "$COL" "$A1" ipfs://bafytest/1.json
  expect_refused "non-creator mint refused" by miner2 --wait item-mint "$COL" "$A2" ipfs://bafytest/x.json
  printf '%s ipfs://bafytest/2.json\n%s ipfs://bafytest/3.json\n' "$A2" "$A3" > "$WORK/batch.txt"
  expect_ok "batch mint items 2-3 (to miner2, miner3)" by miner1 --wait mint-batch "$COL" "$WORK/batch.txt"
  expect_ok "mint item 4 to miner1" by miner1 --wait item-mint "$COL" "$A1" ipfs://bafytest/4.json
  expect_ok "mint item 5 to miner1 (collection full)" by miner1 --wait item-mint "$COL" "$A1" ipfs://bafytest/5.json
  expect_refused "mint past max_supply refused" by miner1 --wait item-mint "$COL" "$A1" ipfs://bafytest/6.json
  expect_has "5 items minted" "$ARTCOIN_NODE/collection/$COL" '"minted": *5'
  expect_ok "transfer item 1 to miner2" by miner1 --wait item-transfer "$COL" 1 "$A2"
  expect_refused "previous owner cannot move item 1 again" by miner1 --wait item-transfer "$COL" 1 "$A3"
  [ -n "${NM:-}" ] && expect_ok "transfer item 4 to a name ($NM.art)" by miner1 --wait item-transfer "$COL" 4 "$NM.art"
  printf '%s 5 %s\n%s 3 %s\n' "$COL" "$A2" "$COL" "$A2" > "$WORK/move_bad.txt"
  expect_refused "transfer-batch with one foreign item fails as a whole" by miner1 --wait transfer-batch "$WORK/move_bad.txt"
  expect_has "item 5 is still with miner1 (nothing moved)" "$ARTCOIN_NODE/item/$COL/5" "$A1"
  expect_refused "non-owner cannot burn item 2" by miner1 --wait item-burn "$COL" 2
  expect_ok "owner burns item 2" by miner2 --wait item-burn "$COL" 2
  expect_refused "burned item cannot be transferred" by miner2 --wait item-transfer "$COL" 2 "$A1"
}

t_launch() {
  sect "public mint (launch)"
  active "public mint" "$H_ASSETS" || return
  expect_ok "create collection (max 6)" by miner1 --wait collection-create "Public Pals" PALS --max-supply 6 --royalty-bps 500 --base-uri ipfs://bafypals/ && PC=$(tid)
  [ -n "${PC:-}" ] || { skip "collection not created"; return; }
  expect_refused "public mint before any sale is open refused" by miner2 --wait public-mint "$PC" 1
  expect_refused "non-creator cannot open a sale" by miner2 --wait sale-open "$PC" 1
  expect_ok "open sale: 1 ART, 3 per address, 2 per tx" by miner1 --wait sale-open "$PC" 1 --per-address 3 --per-tx 2
  expect_ok "miner2 mints 2 (pays 2 ART)" by miner2 --wait public-mint "$PC" 2
  expect_refused "per-tx limit: 3 > 2" by miner3 --wait public-mint "$PC" 3
  expect_refused "per-address limit: 2 + 2 > 3" by miner2 --wait public-mint "$PC" 2
  expect_eq "per-address counter" "$(jkey "$ARTCOIN_NODE/collection/$PC/minted/$A2" minted)" "2"
  expect_has "item 1 got uri base_uri + 1.json" "$ARTCOIN_NODE/item/$PC/1" 'bafypals/1\.json'
  expect_ok "close the sale" by miner1 --wait sale-close "$PC"
  expect_refused "mint on a closed sale refused" by miner3 --wait public-mint "$PC" 1
}

t_allowlist() {
  sect "allowlist (whitelist) mint"
  active "allowlist mint" "$H_ASSETS" || return
  expect_ok "create collection (max 4)" by miner1 --wait collection-create "Allow Club" ALWC --max-supply 4 --base-uri ipfs://bafyallow/ && AC=$(tid)
  [ -n "${AC:-}" ] || { skip "collection not created"; return; }
  printf '%s\n%s\n' "$A2" "$A1" > "$WORK/allow.txt"
  run aa allowlist "$WORK/allow.txt" --out "$WORK/proofs.json"
  local ROOT; ROOT=$(grep -oE 'root: [0-9a-f]{64}' <<<"$LAST" | cut -d' ' -f2)
  [ -n "$ROOT" ] && ok "allowlist root built ($ROOT)" || { bad "allowlist failed" "$LAST"; return; }
  expect_ok "open an allowlist sale (0.5 ART, 1 per tx)" by miner1 --wait sale-open "$AC" 0.5 --per-tx 1 --allowlist "$ROOT"
  expect_has "the sale shows its allowlist root" "$ARTCOIN_NODE/collection/$AC" "$ROOT"
  expect_ok "miner2 (on the list) mints with its proof" by miner2 --wait public-mint "$AC" 1 --proofs "$WORK/proofs.json"
  expect_refused "miner3 (not on the list) cannot mint" by miner3 --wait public-mint "$AC" 1 --proofs "$WORK/proofs.json"
  printf '{"root":"%s","proofs":{"%s":[]}}' "$ROOT" "$A3" > "$WORK/fake.json"
  expect_refused_with "a forged empty proof is refused by the chain" "allowlist|REFUSED" by miner3 --wait public-mint "$AC" 1 --proofs "$WORK/fake.json"
  expect_ok "public phase: reopen without an allowlist" by miner1 --wait sale-open "$AC" 0.5 --per-tx 1
  expect_ok "miner3 mints in the public phase" by miner3 --wait public-mint "$AC" 1
}

t_market() {
  sect "marketplace: listings and auctions"
  active "marketplace" "$H_ASSETS" || return
  expect_ok "create collection for sale tests (royalty 5%)" by miner1 --wait collection-create "Market Cats" MCAT --max-supply 10 --royalty-bps 500 --base-uri ipfs://bafymkt/ && MC=$(tid)
  [ -n "${MC:-}" ] || { skip "collection not created"; return; }
  printf '%s ipfs://bafymkt/1.json\n%s ipfs://bafymkt/2.json\n%s ipfs://bafymkt/3.json\n%s ipfs://bafymkt/4.json\n' "$A1" "$A1" "$A1" "$A1" > "$WORK/mk.txt"
  expect_ok "mint 4 items to miner1" by miner1 --wait mint-batch "$MC" "$WORK/mk.txt"
  expect_ok "list item 1 for 5 ART" by miner1 --wait list-item "$MC" 1 5 && L1=$(tid)
  expect_has "listed item is in custody" "$ARTCOIN_NODE/item/$MC/1" 'custody:'
  expect_refused "listed item cannot be transferred" by miner1 --wait item-transfer "$MC" 1 "$A2"
  if [ -n "${L1:-}" ]; then
    expect_ok "miner2 buys the listing" by miner2 --wait buy "$L1"
    expect_has "item 1 now belongs to miner2" "$ARTCOIN_NODE/item/$MC/1" "$A2"
    expect_refused "the listing cannot be bought twice" by miner3 --wait buy "$L1"
  fi
  expect_ok "auction item 3: reserve 5 ART, 12 blocks" by miner1 --wait auction-create "$MC" 3 5 12 --increment-bps 500 && AU=$(tid)
  if [ -n "${AU:-}" ]; then
    expect_refused "seller cannot bid on own auction" by miner1 --wait bid "$AU" 6
    expect_ok "miner2 bids 5" by miner2 --wait bid "$AU" 5
    expect_refused "bid under the +5% increment refused" by miner3 --wait bid "$AU" 5.1
    expect_ok "miner3 outbids with 6" by miner3 --wait bid "$AU" 6
    expect_refused "settle before the end refused" by miner1 --wait settle "$AU"
    local END; END=$(jkey "$ARTCOIN_NODE/market/auction/$AU" end)
    if [ -n "$END" ]; then
      note "waiting for block $END"; wait_h "$END"; sleep 2
      local END2; END2=$(jkey "$ARTCOIN_NODE/market/auction/$AU" end); [ -n "$END2" ] && [ "$END2" -gt "$END" ] && wait_h "$END2"
      expect_ok "anyone settles after the end" by miner1 --wait settle "$AU"
      expect_has "item 3 belongs to the highest bidder (miner3)" "$ARTCOIN_NODE/item/$MC/3" "$A3"
    fi
  fi
  sect "order book"
  expect_ok "create trade token" by miner1 --wait token-create "Trade Tok" "TR$TAG" --decimals 8 --supply 100000 && TK=$(tid)
  [ -n "${TK:-}" ] || return
  expect_ok "give miner2 1000 tokens" by miner1 --wait token-transfer "$TK" "$A2" 1000
  expect_ok "miner1 rests a sell order: 100 @ 0.05" by miner1 --wait order "$TK" sell 0.05 100 --tif post_only && O1=$(tid)
  expect_refused "post_only buy that would trade is refused" by miner2 --wait order "$TK" buy 0.06 10 --tif post_only
  expect_ok "miner2 buys 40 @ 0.05 (ioc)" by miner2 --wait order "$TK" buy 0.05 40 --tif ioc
  expect_has "60 tokens remain on the ask" "$ARTCOIN_NODE/market/orders?owner=$A1&asset=$TK" '6000000000'
  [ -n "${O1:-}" ] && expect_ok "owner cancels the order" by miner1 --wait order-cancel "$O1"
}

t_amm() {
  sect "AMM pool"
  active "AMM" "$H_ASSETS" || return
  [ -n "${TK:-}" ] || { expect_ok "create trade token" by miner1 --wait token-create "Pool Tok" "PL$TAG" --decimals 8 --supply 100000 && TK=$(tid); }
  [ -n "${TK:-}" ] || return
  [ "$(jkey "$ARTCOIN_NODE/assets/address/$A2" tokens | grep -c "$TK")" -gt 0 ] || expect_ok "give miner2 1000 tokens" by miner1 --wait token-transfer "$TK" "$A2" 1000
  expect_ok "create pool: 5000 tokens + 10 ART" by miner1 --wait pool-create "$TK" 5000 10
  expect_refused "second pool for the same token refused" by miner1 --wait pool-create "$TK" 100 1
  local Q; Q=$(jkey "$ARTCOIN_NODE/amm/quote?asset=$TK&dir=buy&amount_in=100000000" amount_out)
  if [ -n "$Q" ] && [ "$Q" -gt 0 ] 2>/dev/null; then
    expect_ok "swap 1 ART for tokens (min-out 98% of quote)" by miner2 --wait swap "$TK" buy 1 --min-out "$(python3 -c "print(round(int('$Q')/1e8*0.98, 8))")"
  else skip "no quote"; fi
  expect_refused "swap with an impossible min-out refused" by miner2 --wait swap "$TK" buy 1 --min-out 999999
  expect_ok "swap 100 tokens for ART" by miner2 --wait swap "$TK" sell 100 --min-out 0.001
  expect_refused "an address without LP cannot remove" by miner3 --wait pool-remove "$TK" 1000 --min-token 0 --min-art 0
}

t_vesting() {
  sect "vault: vesting lock"
  active "vaults" "$H_ASSETS" || return
  local B S C E V N CL AMT=500000000
  B=$(h); S=$((B+6)); C=$((B+10)); E=$((B+30))
  expect_ok "lock 5 ART for miner2 (start +6, cliff +10, end +30)" by miner1 --wait lock-create "$A2" 5 --start "$S" --end "$E" --cliff "$C" && V=$(tid)
  [ -n "$V" ] || return
  expect_refused "invalid schedule (end in the past) refused" by miner1 --wait lock-create "$A2" 1 --start 1 --end 2
  note "waits about $(( (E - B) * 10 / 60 + 1 )) minutes"
  expect_refused "claim before the cliff refused" by miner2 --wait lock-claim "$V"
  wait_h $((C+5))
  expect_ok "partial claim after the cliff" by miner2 --wait lock-claim "$V" && N=$(conf_block)
  CL=$(jkey "$ARTCOIN_NODE/vault/$V" claimed)
  if [ -n "$CL" ] && [ -n "$N" ] && python3 -c '
import sys
cl, n, s, e, amt = map(int, sys.argv[1:6])
sys.exit(0 if any(cl == amt * (hh - s) // (e - s) for hh in (n - 1, n, n + 1)) else 1)' "$CL" "$N" "$S" "$E" "$AMT"; then
    ok "claimed $CL follows amount*(h-start)/(end-start)"
  else bad "claimed ${CL:-?} does not follow the linear formula at block ${N:-?}"; fi
  wait_h $((E+1))
  expect_ok "claim the rest" by miner2 --wait lock-claim "$V"
  expect_refused "vault is gone after the last claim" by miner2 --wait lock-claim "$V"
}

t_htlc() {
  sect "vault: HTLC (atomic swap)"
  active "vaults" "$H_ASSETS" || return
  run aa htlc-secret
  local SEC HASH HT HT2
  SEC=$(grep -oE 'claim\): [0-9a-f]{64}' <<<"$LAST" | grep -oE '[0-9a-f]{64}'); HASH=$(grep -oE 'side\): +[0-9a-f]{64}' <<<"$LAST" | grep -oE '[0-9a-f]{64}')
  [ -n "$SEC" ] && [ -n "$HASH" ] || { bad "htlc-secret output not understood" "$LAST"; return; }
  expect_ok "miner1 locks 1 ART for miner2 under the hash" by miner1 --wait htlc-create "$A2" 1 --hash "$HASH" --timeout $(( $(h) + 200 )) && HT=$(tid)
  [ -n "$HT" ] || return
  expect_refused "refund before the timeout refused" by miner1 --wait htlc-refund "$HT"
  expect_refused "wrong secret refused" by miner2 --wait htlc-claim "$HT" "$(printf '%064d' 0)"
  local b; b=$(bal "$A2")
  expect_ok "miner2 claims with the secret" by miner2 --wait htlc-claim "$HT" "$SEC"
  [ "$(( $(bal "$A2") - b ))" -gt 99000000 ] && ok "miner2 received the 1 ART" || bad "miner2 balance did not grow by ~1 ART"
  expect_ok "second HTLC with a short timeout (+4)" by miner1 --wait htlc-create "$A2" 1 --hash "$HASH" --timeout $(( $(h) + 4 )) && HT2=$(tid)
  if [ -n "$HT2" ]; then
    wait_h $(( $(jkey "$ARTCOIN_NODE/vault/$HT2" timeout) ))
    expect_refused "claim after the timeout refused" by miner2 --wait htlc-claim "$HT2" "$SEC"
    expect_ok "creator refunds after the timeout" by miner1 --wait htlc-refund "$HT2"
  fi
}

t_msig() {
  sect "vault: 2-of-3 multisig"
  active "vaults" "$H_ASSETS" || return
  local M P P2
  expect_ok "create a 2-of-3 multisig (miner1, miner2, miner3)" by miner1 --wait msig-create "$A1" "$A2" "$A3" --threshold 2 && M=$(tid)
  [ -n "$M" ] || return
  expect_refused "threshold 4 of 3 refused" by miner1 --wait msig-create "$A1" "$A2" "$A3" --threshold 4
  expect_ok "deposit 2 ART" by miner1 --wait msig-deposit "$M" 2
  expect_ok "miner1 proposes 1 ART to miner3" by miner1 --wait msig-propose "$M" "$A3" 1 && P=$(tid)
  expect_refused "the proposer cannot approve twice" by miner1 --wait msig-approve "$P"
  local b; b=$(bal "$A3")
  expect_ok "miner2 approves: the payment executes" by miner2 --wait msig-approve "$P"
  expect_eq "miner3 received 1 ART from the multisig" "$(( $(bal "$A3") - b ))" "100000000"
  expect_ok "miner2 proposes 5 ART (more than the vault holds)" by miner2 --wait msig-propose "$M" "$A2" 5 && P2=$(tid)
  expect_refused "approving it fails: balance too low" by miner3 --wait msig-approve "$P2"
  expect_refused "only the proposer can cancel" by miner3 --wait msig-cancel "$P2"
  expect_ok "the proposer cancels" by miner2 --wait msig-cancel "$P2"
}

t_rest() {
  sect "REST smoke (HTTP 200 and valid JSON)"
  local p
  for p in /stats /assets/stats /assets/params /tokens /collections /market/listings /market/auctions /amm/pools /names \
           "/market/listings?kind=name" "/fee?size=250" /validators /governance /chainlock /mempool \
           "/address/$A1" "/assets/address/$A1" "/vaults?address=$A1" "/names?owner=$A1" "/name/primary/$A1"; do
    if [ "$(code "$ARTCOIN_NODE$p")" = 200 ] && isjson "$ARTCOIN_NODE$p"; then ok "GET $p"; else bad "GET $p -> HTTP $(code "$ARTCOIN_NODE$p")"; fi
  done
  local u t; u=$(jkey "$ARTCOIN_NODE/stats" user_tx); t=$(jkey "$ARTCOIN_NODE/stats" total_tx)
  if [ -n "$u" ] && [ -n "$t" ] && [ "$u" -le "$t" ]; then ok "/stats user_tx ($u) <= total_tx ($t)"; else bad "/stats user_tx/total_tx missing or inconsistent ($u / $t)"; fi
  [ "$(code "$ARTCOIN_NODE/name/x")" = 400 ] && ok "invalid name -> 400" || bad "invalid name is not a 400"
}

t_consensus() {
  sect "consistency with the seed"
  if ! curl -sf "$SEED/stats" >/dev/null; then skip "seed not reachable"; return; fi
  local i same=0 h1 h2 h1b
  for i in $(seq 1 10); do
    h1=$(h); h2=$(h "$SEED"); h1b=$(h)
    if [ "$h1" = "$h2" ] && [ "$h1" = "$h1b" ]; then same=1; break; fi
    sleep 3
  done
  [ "$same" = 1 ] || { bad "never at the same height (node $h1, seed $h2)"; return; }
  local p
  for p in /assets/stats /tokens /collections /names /market/listings /market/auctions /amm/pools "/vaults?address=$A1" "/name/primary/$A2"; do
    if [ "$(curl -s "$ARTCOIN_NODE$p" | md5sum)" = "$(curl -s "$SEED$p" | md5sum)" ]; then ok "$p identical (height $h1)"
    else sleep 4
      if [ "$(h)" = "$(h "$SEED")" ] && [ "$(curl -s "$ARTCOIN_NODE$p" | md5sum)" = "$(curl -s "$SEED$p" | md5sum)" ]; then ok "$p identical"
      else bad "$p differs between the node and the seed"; fi
    fi
  done
}

# ---------------------------------------------------------------- main

ALL=(net mining validators gates multisend names artnft tokens nft launch allowlist market amm vesting htlc msig rest consensus)

main() {
  local s list=("$@")
  [ ${#list[@]} -eq 0 ] && list=("${ALL[@]}")
  t_preflight
  for s in "${list[@]}"; do
    if [[ " ${ALL[*]} " == *" $s "* ]]; then "t_$s"; else echo "unknown section: $s (use: ${ALL[*]})"; fi
  done
  printf '\n== result: %d passed, %d failed, %d skipped ==\n' "$PASS" "$FAIL" "$SKIP"
  rm -rf "$WORK"
  [ "$FAIL" -eq 0 ]
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
